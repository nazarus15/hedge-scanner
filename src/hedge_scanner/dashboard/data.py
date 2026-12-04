"""Read-only queries behind the dashboard. Every function takes a connection and returns JSON-ready data.

The dashboard never writes: `open_ro` opens SQLite with `mode=ro`, so even a bug cannot change the DB.
Kalshi title p is de-vigged per snapshot with the scanner's own rule (`scan._kalshi_fair`: two-sided
quotes, spread ≤ MAX_SPREAD, field sum within FIELD_SUM_BAND) — the math is not duplicated here.
"""

from __future__ import annotations

import json
import sqlite3
from collections import defaultdict
from pathlib import Path

from .. import positions as P
from ..models import OutrightMarket, Quote, Venue
from ..scan import _kalshi_fair, two_sided_mid

UNAVAILABLE = "Аналіз ще недоступний"


def open_ro(db_path: str | Path) -> sqlite3.Connection:
    path = Path(db_path).resolve()
    if not path.exists():
        raise FileNotFoundError(f"база даних не знайдена: {path}")
    return sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, check_same_thread=False)


def _cols(con: sqlite3.Connection, table: str) -> set[str]:
    return {r[1] for r in con.execute(f"PRAGMA table_info({table})")}


def _select(con: sqlite3.Connection, table: str, wanted: tuple[str, ...]) -> str:
    """Column list where columns missing in an old DB read as NULL (the dashboard cannot migrate)."""
    have = _cols(con, table)
    return ", ".join(c if c in have else f"NULL AS {c}" for c in wanted)


def _dicts(cur: sqlite3.Cursor) -> list[dict]:
    names = [d[0] for d in cur.description]
    return [dict(zip(names, r, strict=True)) for r in cur.fetchall()]


def _tid(con: sqlite3.Connection, tournament: str) -> int | None:
    row = con.execute("SELECT id FROM tournaments WHERE name=?", (tournament,)).fetchone()
    return row[0] if row else None


def _event_key(market_id: str, event_id: str | None) -> str:
    """Kalshi tickers are '<event>-<side>'; old rows have no event_id column value."""
    return event_id or market_id.rsplit("-", 1)[0]


# ---------------------------------------------------------------- F1 scanner

SIGNAL_COLS = ("id", "ts", "tournament", "participant", "matches_left", "yes_pm_bid", "p_title", "p_source",
               "overvaluation", "required", "roi_if_wins", "ev", "verdict", "notes", "max_budget",
               "days_locked", "ev_per_day", "url")


def scanner(con: sqlite3.Connection) -> dict:
    """Latest signal per (tournament, participant) + time of the last scan."""
    rows = _dicts(con.execute(
        f"SELECT {_select(con, 'signals', SIGNAL_COLS)} FROM signals WHERE id IN "
        "(SELECT MAX(id) FROM signals GROUP BY tournament, participant) ORDER BY tournament, participant"))
    for r in rows:
        try:
            r["notes"] = json.loads(r["notes"] or "[]")
        except ValueError:
            r["notes"] = [r["notes"]]
    last = con.execute("SELECT MAX(ts) FROM signals").fetchone()[0]
    return {"last_scan": last, "rows": rows}


def tournaments(con: sqlite3.Connection) -> list[str]:
    """Tournament names; those with stored price history first (watched first), then the rest A-Z.

    The UI preselects the first one, so it must be a tournament that actually has data.
    """
    names = {r[0] for r in con.execute("SELECT name FROM tournaments")}
    names |= {r[0] for r in con.execute(
        "SELECT DISTINCT tournament FROM signals WHERE tournament IS NOT NULL")}
    with_data = {r[0] for r in con.execute(
        "SELECT DISTINCT t.name FROM tournaments t JOIN participants p ON p.tournament_id = t.id "
        "JOIN markets m ON m.participant_id = p.id JOIN price_snapshots s ON s.market_pk = m.id")}
    watched = set()
    if "watchlist" in {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}:
        watched = {r[0] for r in con.execute("SELECT tournament FROM watchlist WHERE active=1")}
    return sorted(names, key=lambda n: (n not in watched, n not in with_data, n))


def participants(con: sqlite3.Connection, tournament: str) -> list[str]:
    names = {r[0] for r in con.execute(
        "SELECT p.canonical_name FROM participants p JOIN tournaments t ON t.id = p.tournament_id "
        "WHERE t.name=?", (tournament,))}
    names |= {r[0] for r in con.execute("SELECT DISTINCT participant FROM signals WHERE tournament=?",
                                        (tournament,))}
    return sorted(names)


def overview(con: sqlite3.Connection) -> dict:
    return {
        "last_scan": con.execute("SELECT MAX(ts) FROM signals").fetchone()[0],
        "last_snapshot": con.execute("SELECT MAX(ts) FROM price_snapshots").fetchone()[0],
        "tournaments": tournaments(con),
    }


# ---------------------------------------------------------------- F2 history

def _snapshots(con: sqlite3.Connection, pk: int) -> list[tuple]:
    return con.execute("SELECT ts, bid, ask, last FROM price_snapshots WHERE market_pk=? ORDER BY ts",
                       (pk,)).fetchall()


def _kalshi_p_series(con: sqlite3.Connection, pk: int, market_id: str, tid: int | None) -> dict[str, float]:
    """ts -> de-vigged Kalshi p of market `pk`, over the whole outright field of its event at that ts."""
    prefix = market_id.rsplit("-", 1)[0] + "-"
    where, args = "substr(m.market_id, 1, ?) = ?", [len(prefix), prefix]
    if tid is not None:  # rows matched to the tournament (by participant or, on new rows, tournament_id)
        where += " OR p.tournament_id = ?"
        args.append(tid)
        if "tournament_id" in _cols(con, "markets"):
            where += " OR m.tournament_id = ?"
            args.append(tid)
    field = con.execute(
        "SELECT m.id, s.ts, s.bid, s.ask, s.last FROM markets m JOIN price_snapshots s ON s.market_pk = m.id "
        "LEFT JOIN participants p ON p.id = m.participant_id "
        f"WHERE m.venue = ? AND m.kind = 'outright' AND ({where})", (Venue.KALSHI.value, *args)).fetchall()
    by_ts: dict[str, list[OutrightMarket]] = defaultdict(list)
    for mid, ts, bid, ask, last in field:
        by_ts[ts].append(OutrightMarket(Venue.KALSHI, "", str(mid), Quote(bid, ask, last), str(mid)))
    out = {}
    for ts, rows in by_ts.items():
        fair = _kalshi_fair(rows)
        if str(pk) in fair:
            out[ts] = fair[str(pk)]
    return out


def history(con: sqlite3.Connection, tournament: str, participant: str) -> dict:
    """PM YES (bid/ask band) vs de-vigged Kalshi p over time, m = YES_bid / p, verdict changes."""
    tid = _tid(con, tournament)
    pid = None
    if tid is not None:
        row = con.execute("SELECT id FROM participants WHERE tournament_id=? AND canonical_name=?",
                          (tid, participant)).fetchone()
        pid = row[0] if row else None
    markets = [] if pid is None else con.execute(
        "SELECT id, venue, market_id, url FROM markets WHERE participant_id=? AND kind='outright' "
        "ORDER BY id",
        (pid,)).fetchall()
    pm = next((m for m in markets if m[1] == Venue.POLYMARKET.value), None)
    ks = next((m for m in markets if m[1] == Venue.KALSHI.value), None)

    pm_rows = [{"ts": ts, "bid": bid, "ask": ask, "last": last} for ts, bid, ask, last in
               (_snapshots(con, pm[0]) if pm else [])]
    kp = _kalshi_p_series(con, ks[0], ks[2], tid) if ks else {}
    k_rows = [{"ts": ts, "bid": bid, "ask": ask, "mid": two_sided_mid(Quote(bid, ask)), "p": kp.get(ts)}
              for ts, bid, ask, _ in (_snapshots(con, ks[0]) if ks else [])]

    sigs = _dicts(con.execute(
        "SELECT ts, verdict, yes_pm_bid, p_title, p_source, overvaluation, required, roi_if_wins, "
        "matches_left FROM signals WHERE tournament=? AND participant=? ORDER BY ts, id",
        (tournament, participant)))
    changes = [s for i, s in enumerate(sigs) if i == 0 or s["verdict"] != sigs[i - 1]["verdict"]]

    pm_by_ts = {r["ts"]: r for r in pm_rows}
    m_rows = []
    for ts, p in sorted(kp.items()):
        yes = pm_by_ts.get(ts, {}).get("bid")
        if yes is not None and p:
            m_rows.append({"ts": ts, "m": yes / p})
    return {
        "tournament": tournament, "participant": participant,
        "pm_market": pm and {"market_id": pm[2], "url": pm[3]},
        "kalshi_market": ks and {"market_id": ks[2], "url": ks[3]},
        "pm": pm_rows, "kalshi": k_rows, "m": m_rows,
        "required": [{"ts": s["ts"], "required": s["required"], "n": s["matches_left"]}
                     for s in sigs if s["required"] is not None],
        "signals": sigs, "verdict_changes": changes,
    }


# ---------------------------------------------------------------- F3 matches

def matches(con: sqlite3.Connection, tournament: str) -> list[dict]:
    """Kalshi match markets of a tournament, grouped by event: last quote, mid series, settlement."""
    tid = _tid(con, tournament)
    if tid is None:
        return []
    cols = _select(con, "markets", ("id", "market_id", "participant_id", "tournament_id", "event_id", "side",
                                    "opponent", "title", "starts_at", "url"))
    all_match = _dicts(con.execute(f"SELECT {cols} FROM markets WHERE kind='match' ORDER BY id"))
    pids = {r[0]: r[1] for r in con.execute(
        "SELECT id, canonical_name FROM participants WHERE tournament_id=?", (tid,))}
    keys = {_event_key(m["market_id"], m["event_id"]) for m in all_match
            if m["tournament_id"] == tid or m["participant_id"] in pids}
    results = {r[0]: r[1:] for r in con.execute("SELECT market_pk, result, settled_at FROM market_results")}
    events: dict[str, dict] = {}
    for m in all_match:
        key = _event_key(m["market_id"], m["event_id"])
        if key not in keys:
            continue
        snaps = _snapshots(con, m["id"])
        last = snaps[-1] if snaps else None
        res = results.get(m["id"])
        ev = events.setdefault(key, {"event_id": key, "title": m["title"], "starts_at": m["starts_at"],
                                     "sides": []})
        ev["title"] = ev["title"] or m["title"]
        ev["starts_at"] = ev["starts_at"] or m["starts_at"]
        ev["sides"].append({
            "market_id": m["market_id"], "url": m["url"],
            "side": m["side"] or pids.get(m["participant_id"]) or m["market_id"].rsplit("-", 1)[-1],
            "opponent": m["opponent"], "in_field": m["participant_id"] in pids,
            "last": last and {"ts": last[0], "bid": last[1], "ask": last[2], "last": last[3]},
            "series": [{"ts": ts, "mid": two_sided_mid(Quote(b, a)) or lst} for ts, b, a, lst in snaps],
            "result": res and res[0], "settled_at": res and res[1],
        })
    return sorted(events.values(), key=lambda e: (e["starts_at"] or "9999", e["event_id"]))


# ---------------------------------------------------------------- F4 positions

def positions(con: sqlite3.Connection) -> list[dict]:
    out = []
    for p in P.list_positions(con, open_only=False):
        events = _dicts(con.execute(
            "SELECT ts, action, from_state, to_state, round_no, bank, pnl, details FROM position_events "
            "WHERE position_id=? ORDER BY ts, id", (p.id,)))
        for e in events:
            e["details"] = json.loads(e["details"] or "{}")
        bets = _dicts(con.execute("SELECT round_no, kalshi_ticker, price, stake, result, ts FROM bets "
                                  "WHERE position_id=? ORDER BY id", (p.id,)))
        out.append({**p.__dict__, "open": p.state in P.OPEN_STATES, "events": events, "bets": bets})
    return out


# ---------------------------------------------------------------- F5 analysis

def _backtest_dir(con: sqlite3.Connection) -> str | None:
    """The backtest directory the stored calibration was built with, so the dashboard shows the same
    buckets as `analyze --calibration` and the stored params."""
    try:
        row = con.execute("SELECT details FROM calibration WHERE details IS NOT NULL LIMIT 1").fetchone()
        return json.loads(row[0]).get("backtest_dir") if row else None
    except (sqlite3.Error, ValueError, AttributeError):
        return None


def analysis(con: sqlite3.Connection, tournament: str | None) -> dict:
    """analysis.tournament_report / calibration_report (docs/HISTORY.md), imported lazily."""
    try:
        from .. import analysis as A  # noqa: N812, PLC0415

        tr, cr = A.tournament_report, A.calibration_report
    except (ImportError, AttributeError):
        return {"available": False, "message": UNAVAILABLE}
    try:
        return {"available": True, "tournament": tr(con, tournament) if tournament else None,
                "calibration": cr(con, _backtest_dir(con))}
    except Exception as e:  # noqa: BLE001 - a half-written module must not take the dashboard down
        return {"available": False, "message": f"{UNAVAILABLE}: {e}"}
