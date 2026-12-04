"""Coordinator glue: snapshots, reminders, sheet export, CLI journal. Offline."""

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

from hedge_scanner import positions as P
from hedge_scanner import storage
from hedge_scanner.cli import main
from hedge_scanner.collectors.kalshi import group_matches, parse_outrights
from hedge_scanner.collectors.polymarket import parse_event_outrights
from hedge_scanner.jobs import alerts_to_send, due_reminders, pending_position_rows, snapshot_tournament
from hedge_scanner.models import MatchMarket, Quote, Signal, Venue
from hedge_scanner.scan import TournamentData

FX = Path(__file__).parent / "fixtures"
NOW = datetime(2026, 12, 3, 15, 30, tzinfo=UTC)


def load(name):
    return json.loads((FX / name).read_text(encoding="utf-8"))


def test_snapshot_writes_outrights_and_only_related_matches(tmp_path):
    con = storage.connect(tmp_path / "s.db")
    data = TournamentData(
        parse_event_outrights(load("real_pm_nbacup.json")[0]),
        parse_outrights(load("real_kalshi_nbacup.json")["markets"], "NBA Cup"),
        group_matches(load("real_kalshi_nbagame.json")["markets"]),
    )
    t = {"name": "NBA Cup 2026", "format": "knockout"}
    n = snapshot_tournament(con, t, data, NOW)
    kinds = dict(con.execute("SELECT kind, COUNT(*) FROM markets GROUP BY kind").fetchall())
    assert kinds["outright"] == len(data.pm) + len(data.kalshi_outrights)
    assert n == con.execute("SELECT COUNT(*) FROM price_snapshots").fetchone()[0]
    # PM "San Antonio Spurs" and Kalshi "San Antonio" share one participant id
    pid = con.execute("SELECT id FROM participants WHERE canonical_name='San Antonio Spurs'").fetchone()[0]
    venues = {v for (v,) in con.execute(
        "SELECT venue FROM markets WHERE participant_id=? AND kind='outright'", (pid,))}
    assert venues == {"polymarket", "kalshi"}


def _match(team, opp, start):
    return [MatchMarket(Venue.KALSHI, "EV1", "T-A", team, opp, Quote(0.6, 0.62), start),
            MatchMarket(Venue.KALSHI, "EV1", "T-B", opp, team, Quote(0.37, 0.39), start)]


def test_due_reminders_window_and_pending(tmp_path):
    con = storage.connect(tmp_path / "s.db")
    pid = P.open_position(con, "NBA Cup 2026", "San Antonio", 1000, now=NOW)
    soon = {"NBA Cup 2026": [_match("San Antonio", "Boston", NOW + timedelta(hours=3))]}
    later = {"NBA Cup 2026": [_match("San Antonio", "Boston", NOW + timedelta(days=2))]}
    assert due_reminders(con, soon, {}, NOW) == []          # planned: NO not bought yet
    P.record_no_buy(con, pid, 0.69, now=NOW)
    due = due_reminders(con, soon, {}, NOW)
    assert [(p.id, m.opponent) for p, m in due] == [(pid, "Boston")]
    assert due_reminders(con, later, {}, NOW) == []
    P.record_bet(con, pid, 1, "T-A", 0.62, 310.0, now=NOW)
    assert due_reminders(con, soon, {}, NOW) == []          # bet already pending


def test_sheet_export_is_incremental(tmp_path):
    con = storage.connect(tmp_path / "s.db")
    pid = P.open_position(con, "CFP", "Georgia", 1000, now=NOW)
    P.record_no_buy(con, pid, 0.60, now=NOW)
    ids, rows = pending_position_rows(con)
    assert len(rows) == 2 and rows[1][3] == "no_buy" and rows[1][7] == 0.60
    con.executemany("INSERT INTO sheet_exports (event_id, ts) VALUES (?, 'x')", [(i,) for i in ids])
    P.record_bet(con, pid, 1, "KX-1", 0.75, 400.0, now=NOW)
    ids2, rows2 = pending_position_rows(con)
    assert len(rows2) == 1 and rows2[0][6] == "KX-1"


def test_alerts_only_green_yellow_and_changes(tmp_path):
    from hedge_scanner.notify import record_alert  # noqa: PLC0415

    con = storage.connect(tmp_path / "s.db")
    g = Signal("CFP", "Georgia", 3, 0.2, 0.15, "x", 1.3, 1.08, 0.2, 0.03, "🟢 Кандидат")
    r = Signal("CFP", "Texas", 3, 0.2, 0.25, "x", 0.8, 1.08, -0.2, -0.05, "🔴 Ні")
    assert alerts_to_send(con, [g, r], NOW) == [g]
    record_alert(con, g, NOW)
    assert alerts_to_send(con, [g], NOW + timedelta(hours=1)) == []


def test_cli_position_flow(tmp_path, capsys):
    db = str(tmp_path / "j.db")
    assert main(["--db", db, "position", "open", "CFP", "Georgia", "--budget", "1000"]) == 0
    assert main(["--db", db, "position", "no", "1", "--price", "0.43"]) == 0
    assert main(["--db", db, "position", "bet", "1", "--round", "1", "--ticker", "KX", "--price", "0.98",
                 "--stake", "570"]) == 0
    assert main(["--db", db, "position", "result", "1", "won"]) == 0
    assert main(["--db", db, "position", "bet", "1", "--round", "1", "--ticker", "KX", "--price", "0.9",
                 "--stake", "1"]) == 2  # illegal: round already settled -> clean error, no traceback
    out = capsys.readouterr()
    assert "#1 rolling" in out.out and "Помилка" in out.err


def test_close_now_refused_while_bet_pending(tmp_path):
    # review finding 5: pending stake was counted as lost (-$600 on the example)
    import pytest  # noqa: PLC0415

    con = storage.connect(tmp_path / "s.db")
    pid = P.open_position(con, "CFP", "Georgia", 1000, now=NOW)
    P.record_no_buy(con, pid, 0.43, now=NOW)
    P.record_bet(con, pid, 1, "KX", 0.90, 570.0, now=NOW)
    with pytest.raises(ValueError):
        P.pnl_close_now(con, pid, 0.40)
    P.record_result(con, pid, "won", now=NOW)
    assert P.pnl_close_now(con, pid, 0.43) > 0
