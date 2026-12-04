from datetime import UTC, date, datetime

import pytest

from hedge_scanner import storage
from hedge_scanner.models import Quote
from hedge_scanner.scheduler import build_scheduler, tournaments_in_window


@pytest.fixture
def con():
    return storage.connect(":memory:")


def test_upserts_are_idempotent(con):
    t1 = storage.upsert_tournament(con, {"name": "CFP 2026", "sport": "american_football",
                                         "format": "knockout", "pm_slug": "a"})
    t2 = storage.upsert_tournament(con, {"name": "CFP 2026", "pm_slug": "b", "starts_at": "2026-12-19"})
    assert t1 == t2
    row = con.execute("SELECT pm_slug, sport, starts_at FROM tournaments WHERE id=?", (t1,)).fetchone()
    assert row == ("b", "american_football", "2026-12-19")  # update keeps fields not given

    p1 = storage.upsert_participant(con, t1, "Georgia", ["UGA"])
    p2 = storage.upsert_participant(con, t1, "Georgia", ["UGA", "Georgia Bulldogs"])
    assert p1 == p2
    aliases = con.execute("SELECT aliases FROM participants WHERE id=?", (p1,)).fetchone()[0]
    assert aliases == '["UGA", "Georgia Bulldogs"]'

    m1 = storage.upsert_market(con, "polymarket", "123", "outright", p1, "https://x")
    m2 = storage.upsert_market(con, "polymarket", "123", "outright", None, None)
    assert m1 == m2
    row = con.execute("SELECT participant_id, url FROM markets WHERE id=?", (m1,)).fetchone()
    assert row == (p1, "https://x")


def test_save_snapshot(con):
    ts = datetime(2026, 12, 3, 12, 0, tzinfo=UTC)
    pk = storage.save_snapshot(con, "kalshi", "KXNCAAF-26-UGA", "outright", None,
                               Quote(bid=0.15, ask=0.17, last=0.16, liquidity_usd=5000), ts)
    # same market + ts again overwrites, no duplicate
    pk2 = storage.save_snapshot(con, "kalshi", "KXNCAAF-26-UGA", "outright", None,
                                Quote(bid=0.155, ask=0.17), ts)
    assert pk == pk2
    rows = con.execute("SELECT market_pk, ts, bid, ask, last, liquidity FROM price_snapshots").fetchall()
    assert rows == [(pk, ts.isoformat(), 0.155, 0.17, None, None)]
    with pytest.raises(ValueError):
        storage.save_snapshot(con, "kalshi", "X", "spread", None, Quote(0.1, 0.2), ts)


NOW = datetime(2026, 12, 3, 9, 0, tzinfo=UTC)
CFG = [
    {"name": "soon", "starts_at": "2026-12-08", "ends_at": "2027-01-20"},       # 5 days ahead
    {"name": "far", "starts_at": "2026-12-20"},                                 # 17 days ahead
    {"name": "running", "starts_at": "2026-11-01", "ends_at": "2026-12-10"},
    {"name": "over", "starts_at": "2026-10-01", "ends_at": "2026-12-02"},
    {"name": "nodates"},
    {"name": "disabled", "starts_at": "2026-12-04", "enabled": False},
    {"name": "yaml_date", "starts_at": date(2026, 12, 10)},                     # exactly 7 days
    {"name": "end_only", "ends_at": "2026-12-05T18:00:00+00:00"},
]


def test_tournaments_in_window():
    got = [t["name"] for t in tournaments_in_window(CFG, NOW)]
    assert got == ["soon", "running", "yaml_date", "end_only"]


def test_tournaments_in_window_open_positions_and_days():
    got = [t["name"] for t in tournaments_in_window(CFG, NOW, days=3,
                                                     open_position_tournaments={"nodates", "over"})]
    assert got == ["running", "over", "nodates", "end_only"]


def test_build_scheduler_registers_jobs():
    calls = []
    sched = build_scheduler(lambda: calls.append("scan"), lambda: calls.append("snap"),
                            scan_hour=5, scan_minute=30, snapshot_minutes=15)
    jobs = {j.id: j for j in sched.get_jobs()}
    assert set(jobs) == {"daily_scan", "snapshots"}
    assert "hour='5'" in str(jobs["daily_scan"].trigger)
    assert "minute='30'" in str(jobs["daily_scan"].trigger)
    assert jobs["snapshots"].trigger.interval.total_seconds() == 900
    jobs["daily_scan"].func()
    jobs["snapshots"].func()
    assert calls == ["scan", "snap"]


def test_scheduler_job_swallows_errors(caplog):
    def boom():
        raise RuntimeError("network down")

    sched = build_scheduler(boom, boom)
    {j.id: j for j in sched.get_jobs()}["snapshots"].func()  # must not raise
    assert "network down" in caplog.text


def test_signal_extra_columns_migrate_and_save(tmp_path):
    import sqlite3  # noqa: PLC0415

    from hedge_scanner.models import Signal  # noqa: PLC0415

    db = tmp_path / "old.db"
    old = sqlite3.connect(db)  # first-version signals table without the added columns
    old.execute("CREATE TABLE signals (id INTEGER PRIMARY KEY, ts TEXT NOT NULL, tournament TEXT, "
                "participant TEXT, matches_left INTEGER, yes_pm_bid REAL, p_title REAL, p_source TEXT, "
                "overvaluation REAL, required REAL, roi_if_wins REAL, ev REAL, verdict TEXT, notes TEXT)")
    old.execute("INSERT INTO signals (ts, tournament, participant, verdict) VALUES ('t', 'A', 'B', '🔴')")
    old.commit()
    old.close()
    con = storage.connect(db)
    s = Signal("CFP 2026", "Georgia", 3, 0.199, 0.155, "kalshi_outright", 1.28, 1.08, 0.189, 0.029,
               "🟢 Кандидат", ["x"], max_budget=850.0, days_locked=40.0, ev_per_day=0.0007, url="https://u")
    storage.save_signal(con, s)
    rows = con.execute("SELECT participant, max_budget, days_locked, ev_per_day, url FROM signals "
                       "ORDER BY id").fetchall()
    assert rows == [("B", None, None, None, None), ("Georgia", 850.0, 40.0, 0.0007, "https://u")]
