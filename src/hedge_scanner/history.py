"""Odds history for watched tournaments (docs/HISTORY.md) and market settlement.

`collect_tournament_history` stores, at one timestamp, every quote we can see for a watched
tournament: PM outrights, Kalshi outrights and EVERY Kalshi match market that involves a field
participant (not only the next one), with full market metadata so the post-factum analysis
(`analysis.py`) can rebuild p, m and v at any snapshot.

`settle_markets` writes `market_results` for stored markets that are settled on their venue.
Network goes only through the collectors' clients (read-only GETs). Nothing here places orders.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterable
from datetime import UTC, datetime

from . import storage
from .collectors.kalshi import parse_settlement
from .collectors.polymarket import parse_event_settlements, parse_market_settlement
from .matching import match_all
from .models import Venue


def _participant_ids(con: sqlite3.Connection, t: dict, tid: int, data) -> dict[str, int]:
    """Participant id per name as it appears on either venue (PM name is canonical when matched)."""
    k_names = [k.participant for k in data.kalshi_outrights]
    names = match_all([r.participant for r in data.pm], k_names, t.get("aliases"))
    pids: dict[str, int] = {}
    for r in data.pm:
        pids[r.participant] = storage.upsert_participant(con, tid, r.participant)
        if r.participant in names:
            pids[names[r.participant]] = pids[r.participant]
    for k in k_names:
        if k not in pids:
            pids[k] = storage.upsert_participant(con, tid, k)
    return pids


def _match_side_ids(t: dict, data, pids: dict[str, int]) -> dict[str, int]:
    """Kalshi match-side name -> participant id: exact names first, then fuzzy against one name per id
    (several venue names of one participant would otherwise tie and be dropped as ambiguous)."""
    sides = list(dict.fromkeys(m.participant for pair in data.kalshi_matches for m in pair))
    out = {s: pids[s] for s in sides if s in pids}
    one_name: dict[int, str] = {}
    for name, pid in pids.items():
        one_name.setdefault(pid, name)   # PM name first (inserted first), else the Kalshi name
    by_name = {name: pid for pid, name in one_name.items()}
    rest = [s for s in sides if s not in out]
    aliases = t.get("aliases") or {}
    for s, n in match_all(rest, list(by_name), aliases).items():
        # a participant with configured aliases is reached only through them: fuzzy matching would
        # map "Miami (OH)" (another school's bowl game) onto "Miami Hurricanes" = "Miami (FL)"
        if n in aliases and s != n and s not in aliases[n]:
            continue
        out[s] = by_name[n]
    return out


def collect_tournament_history(con: sqlite3.Connection, t: dict, data, ts: datetime | str) -> int:
    """Store all quotes of a watched tournament at `ts` (UTC). Returns snapshot rows written."""
    tid = storage.upsert_tournament(con, t)
    pids = _participant_ids(con, t, tid, data)
    n = 0
    for venue, rows in ((Venue.POLYMARKET, data.pm), (Venue.KALSHI, data.kalshi_outrights)):
        for r in rows:
            pid = pids.get(r.participant)
            storage.save_snapshot(con, venue.value, r.market_id, "outright", pid, r.quote, ts,
                                  tournament_id=tid, side=r.participant, title=r.tournament,
                                  closes_at=r.closes_at)
            n += 1
    # every match of a field participant: map match-side names onto the field once
    side_pid = _match_side_ids(t, data, pids)
    for pair in data.kalshi_matches:
        if not any(m.participant in side_pid for m in pair):
            continue  # unrelated game in the same series
        for m in pair:
            pid = side_pid.get(m.participant)
            storage.save_snapshot(con, Venue.KALSHI.value, m.market_id, "match", pid, m.quote, ts,
                                  tournament_id=tid, event_id=m.event_id, side=m.participant,
                                  opponent=m.opponent, title=m.title, starts_at=m.starts_at)
            n += 1
    return n


def snapshot_plan(config: list[dict], window: Iterable[dict],
                  watched: Iterable[str]) -> list[tuple[dict, bool]]:
    """(tournament, is_watched) to snapshot: the 7-day window plus every watched tournament."""
    watched = set(watched)
    out = [(t, t["name"] in watched) for t in window]
    have = {t["name"] for t, _ in out}
    out += [(t, True) for t in config if t["name"] in watched and t["name"] not in have]
    return out


# ---------------------------------------------------------------- settlements

def _unsettled(con: sqlite3.Connection, venue: str) -> list[tuple]:
    return con.execute(
        "SELECT m.id, m.market_id, m.kind, m.starts_at, t.pm_slug FROM markets m "
        "LEFT JOIN tournaments t ON t.id = m.tournament_id "
        "LEFT JOIN market_results r ON r.market_pk = m.id "
        "WHERE r.market_pk IS NULL AND m.venue = ? ORDER BY m.id", (venue,)).fetchall()


def _save_result(con: sqlite3.Connection, pk: int, result: str, settled_at: str | None, source: str) -> None:
    con.execute("INSERT OR REPLACE INTO market_results (market_pk, result, settled_at, source) "
                "VALUES (?,?,?,?)", (pk, result, settled_at, source))


def settle_markets(con: sqlite3.Connection, pm, ks, now: datetime | None = None) -> dict[str, int]:
    """Fill market_results for stored markets that are settled. Returns counts.

    Kalshi: ks.market(ticker) = GET /markets/{ticker}, falling back to /historical/markets/{ticker}
    (markets settled before Kalshi's archive cutoff). Matches that have not started are skipped.
    Polymarket: one Gamma event per tournament slug (closed markets, outcomePrices 1/0);
    markets without a known slug are fetched one by one (pm.market(id)).
    """
    now = now or datetime.now(UTC)
    counts = {"kalshi": 0, "polymarket": 0, "checked": 0, "errors": 0}
    for pk, ticker, kind, starts_at, _slug in _unsettled(con, Venue.KALSHI.value):
        if kind == "match" and starts_at and starts_at > now.isoformat():
            continue
        counts["checked"] += 1
        try:
            res = parse_settlement(ks.market(ticker))
        except Exception:  # noqa: BLE001 - one bad ticker must not stop the job
            counts["errors"] += 1
            continue
        if res:
            _save_result(con, pk, res[0], res[1], "kalshi")
            counts["kalshi"] += 1
    by_slug: dict[str | None, list[tuple[int, str]]] = {}
    for pk, mid, _kind, _starts, slug in _unsettled(con, Venue.POLYMARKET.value):
        by_slug.setdefault(slug, []).append((pk, mid))
    for slug, rows in by_slug.items():
        counts["checked"] += len(rows)
        try:
            if slug:
                ev = pm.event_by_slug(slug)
                results = parse_event_settlements(ev) if ev else {}
            else:
                results = {mid: r for _, mid in rows if (r := parse_market_settlement(pm.market(mid)))}
        except Exception:  # noqa: BLE001
            counts["errors"] += 1
            continue
        for pk, mid in rows:
            if mid in results:
                _save_result(con, pk, *results[mid], "polymarket")
                counts["polymarket"] += 1
    con.commit()
    return counts


__all__ = ["collect_tournament_history", "settle_markets", "snapshot_plan"]
