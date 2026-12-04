"""Glue for CLI and scheduler: scan, snapshots, roll-over reminders, sheet sync.

Everything here only reads public market data and the local journal. Nothing places orders.
"""

from __future__ import annotations

import json
import sqlite3
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

from . import calibration, storage
from . import positions as P
from .history import collect_tournament_history, snapshot_plan
from .matching import find_next_match, match_all
from .models import MatchMarket, Signal, Venue
from .notify import DISCLAIMER, format_signal, record_alert, send_telegram, should_alert
from .scan import (
    active_tournaments,
    evaluate_tournament,
    execution_for,
    fetch_tournament,
    load_config,
    load_settings,
    wants_calibration,
)
from .scheduler import tournaments_in_window

REMINDER_LEAD = timedelta(hours=6)   # remind when the next match starts within this window
ALERT_VERDICTS = ("🟢", "🟡", "💰")


def _clients():
    from .collectors.kalshi import KalshiClient  # noqa: PLC0415
    from .collectors.polymarket import PolymarketClient  # noqa: PLC0415

    return PolymarketClient(), KalshiClient()


# ---------------------------------------------------------------- scan

def alerts_to_send(con: sqlite3.Connection, signals: list[Signal], now: datetime) -> list[Signal]:
    """Green/yellow signals whose verdict changed (no repeats within 24 h). Records them."""
    out = []
    for s in signals:
        if s.verdict.startswith(ALERT_VERDICTS) and should_alert(con, s, now):
            out.append(s)
    return out


def scan_job(config_path: str, db_path: str, *, notify: bool = False, sheets: bool = False,
             only: str | None = None, quiet: bool = False) -> list[Signal]:
    pm, ks = _clients()
    con = storage.connect(db_path)
    now = datetime.now(UTC)
    signals: list[Signal] = []
    settings = load_settings(config_path)
    cal = None
    for t in active_tournaments(load_config(config_path), only):
        try:
            data = fetch_tournament(t, pm, ks)
        except Exception as e:  # noqa: BLE001 - one broken venue must not stop the scan
            print(f"⚠️ {t['name']}: збір даних не вдався: {e}")
            continue
        if wants_calibration(t, settings) and cal is None:
            cal = calibration.load(con, min_n_v=settings.get("calibration_min_n_v", calibration.MIN_N_V))
        signals += evaluate_tournament(t, data, now=now, depth_fn=pm.no_depth,
                                       calibration=cal if wants_calibration(t, settings) else None,
                                       execution=execution_for(t, settings))
    from .model.ranking import rank_key  # noqa: PLC0415

    signals.sort(key=rank_key)
    for s in signals:
        storage.save_signal(con, s)
        if not quiet:
            print(format_signal(s), end="\n\n")
    if notify:
        for s in alerts_to_send(con, signals, now):
            if send_telegram(format_signal(s)):
                record_alert(con, s, now)
    if sheets:
        from .sheets import open_spreadsheet, sync_scanner  # noqa: PLC0415

        sync_scanner(open_spreadsheet(), signals)
    return signals


# ---------------------------------------------------------------- snapshots + reminders

def snapshot_tournament(con: sqlite3.Connection, t: dict, data, ts: datetime) -> int:
    """Store PM + Kalshi outright quotes and Kalshi match quotes. Returns rows written."""
    tid = storage.upsert_tournament(con, t)
    names = match_all([r.participant for r in data.pm], [k.participant for k in data.kalshi_outrights],
                      t.get("aliases"))
    pids: dict[str, int] = {}
    for r in data.pm:
        pids[r.participant] = storage.upsert_participant(con, tid, r.participant)
        if r.participant in names:
            pids[names[r.participant]] = pids[r.participant]
    n = 0
    for r in data.pm:
        storage.save_snapshot(con, Venue.POLYMARKET.value, r.market_id, "outright", pids.get(r.participant),
                              r.quote, ts)
        n += 1
    for k in data.kalshi_outrights:
        storage.save_snapshot(con, Venue.KALSHI.value, k.market_id, "outright", pids.get(k.participant),
                              k.quote, ts)
        n += 1
    field = set(pids)
    for pair in data.kalshi_matches:
        if not any(m.participant in field for m in pair):
            continue  # unrelated game in the same series
        for m in pair:
            storage.save_snapshot(con, Venue.KALSHI.value, m.market_id, "match", pids.get(m.participant),
                                  m.quote, ts)
            n += 1
    return n


def due_reminders(con: sqlite3.Connection, matches_by_tournament: dict[str, list[list[MatchMarket]]],
                  aliases_by_tournament: dict[str, dict], now: datetime,
                  lead: timedelta = REMINDER_LEAD) -> list[tuple[P.Position, MatchMarket]]:
    """Open positions without a pending bet whose next Kalshi match starts within `lead`."""
    out = []
    for pos in P.list_positions(con, open_only=True):
        if pos.state not in ("no_bought", "rolling") or pos.pending_bet:
            continue
        m = find_next_match(matches_by_tournament.get(pos.tournament, []), pos.participant,
                            aliases_by_tournament.get(pos.tournament))
        if m and m.starts_at and now <= m.starts_at <= now + lead:
            out.append((pos, m))
    return out


def _reminder_key(pos: P.Position, m: MatchMarket) -> SimpleNamespace:
    # separate key space from verdict alerts so reminders never mask a verdict change
    return SimpleNamespace(tournament=pos.tournament, participant=f"reminder:#{pos.id}",
                           verdict=f"match:{m.event_id}")


def snapshot_job(config_path: str, db_path: str, *, notify: bool = False) -> int:
    pm, ks = _clients()
    con = storage.connect(db_path)
    now = datetime.now(UTC)
    config = load_config(config_path)
    window = tournaments_in_window(config, now, open_position_tournaments=P.open_tournaments(con))
    # watched tournaments (docs/HISTORY.md) are always collected, with full match history
    plan = snapshot_plan(config, window, [w["tournament"] for w in storage.watch_list(con)])
    rows = 0
    matches: dict[str, list] = {}
    for t, watched in plan:
        if not t.get("pm_slug"):
            continue
        try:
            data = fetch_tournament(t, pm, ks)
        except Exception as e:  # noqa: BLE001
            print(f"⚠️ {t['name']}: знімок не вдався: {e}")
            continue
        collect = collect_tournament_history if watched else snapshot_tournament
        rows += collect(con, t, data, now)
        matches[t["name"]] = data.kalshi_matches
    if notify:
        aliases = {t["name"]: t.get("aliases") for t in config}
        for pos, m in due_reminders(con, matches, aliases, now):
            key = _reminder_key(pos, m)
            if should_alert(con, key, now) and send_telegram(P.reminder_text(pos, m)):
                record_alert(con, key, now)
    print(f"snapshot {now:%Y-%m-%d %H:%M} UTC: {len(plan)} турнірів, {rows} котирувань")
    return rows


# ---------------------------------------------------------------- «Позиції» sheet

EXPORT_SCHEMA = "CREATE TABLE IF NOT EXISTS sheet_exports (event_id INTEGER PRIMARY KEY, ts TEXT NOT NULL)"


def pending_position_rows(con: sqlite3.Connection) -> tuple[list[int], list[list]]:
    """position_events not yet exported -> rows in sheets.POSITIONS_HEADER order."""
    con.execute(EXPORT_SCHEMA)
    rows = con.execute(
        "SELECT e.id, e.ts, p.tournament, p.participant, e.action, e.to_state, e.round_no, e.details, "
        "e.bank, p.no_shares, p.no_price, e.pnl "
        "FROM position_events e JOIN positions p ON p.id = e.position_id "
        "WHERE e.id NOT IN (SELECT event_id FROM sheet_exports) ORDER BY e.id").fetchall()
    ids, out = [], []
    for eid, ts, tour, part, action, state, rnd, details, bank, shares, no_price, pnl in rows:
        d = json.loads(details or "{}")
        ids.append(eid)
        out.append([ts, tour, part, action, state, rnd, d.get("ticker"), d.get("price") or d.get("no_price"),
                    d.get("stake"), bank, shares, no_price, pnl, d.get("result") or d.get("note")])
    return ids, out


def sync_positions_job(db_path: str) -> int:
    from .sheets import append_positions, open_spreadsheet  # noqa: PLC0415

    con = storage.connect(db_path)
    ids, rows = pending_position_rows(con)
    if rows:
        append_positions(open_spreadsheet(), rows)
        now = datetime.now(UTC).isoformat()
        con.executemany("INSERT INTO sheet_exports (event_id, ts) VALUES (?, ?)", [(i, now) for i in ids])
        con.commit()
    return len(rows)


__all__ = ["DISCLAIMER", "alerts_to_send", "due_reminders", "pending_position_rows", "scan_job",
           "snapshot_job", "snapshot_tournament", "sync_positions_job"]
