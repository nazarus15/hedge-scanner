import sqlite3
from datetime import UTC, datetime, timedelta

import pytest

from hedge_scanner import positions as P
from hedge_scanner import storage
from hedge_scanner.models import MatchMarket, Quote, Venue
from hedge_scanner.notify import DISCLAIMER
from hedge_scanner.pricing import price_with_fee

T0 = datetime(2026, 12, 3, 9, 0, tzinfo=UTC)
CALC_PRICES = [0.98, 0.97, 0.95, 0.92, 0.88, 0.82, 0.72]


@pytest.fixture
def con():
    return storage.connect(":memory:")


def _bought(con, shares=1000.0, q=0.43):
    pid = P.open_position(con, "CFP 2026", "Georgia", shares, now=T0)
    P.record_no_buy(con, pid, q, shares, now=T0 + timedelta(minutes=5))
    return pid


def test_full_roll_matches_calculator_control_number(con):
    """Calculator sheet: B 1000, NO .43, all-in rolls at .98…/.72 -> P&L +$252.49."""
    pid = _bought(con)
    assert P.current_bank(con, pid) == pytest.approx(570.0)
    for k, price in enumerate(CALC_PRICES, start=1):
        P.record_bet(con, pid, k, f"KX-R{k}", price, P.current_bank(con, pid), now=T0 + timedelta(days=k))
        assert P.get_position(con, pid).state == "rolling"
        assert P.get_position(con, pid).round_no == k
        P.record_result(con, pid, "won", now=T0 + timedelta(days=k, hours=3), final=k == len(CALC_PRICES))
    pos = P.get_position(con, pid)
    assert pos.state == "won"
    assert pos.pnl == pytest.approx(252.49, abs=0.01)
    assert pos.closed_at is not None


def test_favourite_eliminated_gives_zero_pnl_when_all_in(con):
    pid = _bought(con)
    P.record_bet(con, pid, 1, "KX-R1", 0.98, P.current_bank(con, pid), now=T0)
    P.record_result(con, pid, "won", now=T0)
    P.record_bet(con, pid, 2, "KX-R2", 0.97, P.current_bank(con, pid), now=T0)
    P.record_result(con, pid, "lost", now=T0)
    pos = P.get_position(con, pid)
    assert pos.state == "lost"
    assert pos.pnl == pytest.approx(0.0, abs=1e-9)


def test_close_early_formula(con):
    pid = _bought(con)
    P.record_bet(con, pid, 1, "KX-R1", 0.98, 570.0, now=T0)
    P.record_result(con, pid, "won", now=T0)
    bank = 570.0 / price_with_fee(0.98)
    assert P.current_bank(con, pid) == pytest.approx(bank)
    # close now = bank + B × NO bid − B
    assert P.pnl_close_now(con, pid, 0.55) == pytest.approx(bank + 1000 * 0.55 - 1000)
    P.close_early(con, pid, 0.55, now=T0 + timedelta(days=1))
    pos = P.get_position(con, pid)
    assert pos.state == "closed_early"
    assert pos.pnl == pytest.approx(bank + 550 - 1000)


def test_every_transition_is_stored_with_timestamp(con):
    pid = _bought(con)
    P.record_bet(con, pid, 1, "KX-R1", 0.9, 100.0, now=T0 + timedelta(hours=1))
    P.record_result(con, pid, "lost", now=T0 + timedelta(hours=4))
    ev = con.execute("SELECT action, from_state, to_state, round_no, ts FROM position_events "
                     "WHERE position_id=? ORDER BY id", (pid,)).fetchall()
    assert [(a, f, t) for a, f, t, _, _ in ev] == [
        ("open", None, "planned"), ("no_buy", "planned", "no_bought"),
        ("bet", "no_bought", "rolling"), ("result", "rolling", "lost"),
    ]
    assert ev[2][3] == 1
    assert all(e[4] for e in ev)
    # partial stake: bank left after a lost bet, plus NO payout B, minus B
    assert P.get_position(con, pid).pnl == pytest.approx(570.0 - 100.0)


@pytest.mark.parametrize("action", [
    lambda con, pid: P.record_bet(con, pid, 1, "KX", 0.9, 10.0),          # bet before NO bought
    lambda con, pid: P.record_result(con, pid, "won"),                    # result before anything
    lambda con, pid: P.close_early(con, pid, 0.5) or P.close_early(con, pid, 0.5),  # terminal state
])
def test_illegal_transitions_raise(con, action):
    pid = P.open_position(con, "CFP 2026", "Georgia", 1000.0, now=T0)
    with pytest.raises(P.IllegalTransition):
        action(con, pid)


def test_bet_rules(con):
    pid = _bought(con)
    with pytest.raises(ValueError):
        P.record_bet(con, pid, 1, "KX", 0.9, 600.0)      # more than the bank
    with pytest.raises(P.IllegalTransition):
        P.record_result(con, pid, "won")                   # no pending bet, not final
    P.record_bet(con, pid, 1, "KX", 0.9, 570.0)
    with pytest.raises(P.IllegalTransition):
        P.record_bet(con, pid, 2, "KX2", 0.9, 1.0)        # previous bet still pending
    with pytest.raises(P.IllegalTransition):
        P.close_early(con, pid, 0.5)                       # stake at risk: record result first
    P.record_result(con, pid, "won")
    with pytest.raises(ValueError):
        P.record_bet(con, pid, 1, "KX", 0.9, 1.0)          # round must increase
    with pytest.raises(P.IllegalTransition):
        P.record_no_buy(con, pid, 0.4, 10)                 # rolling -> no_bought not allowed


def test_open_tournaments_and_listing(con):
    a = _bought(con)
    b = P.open_position(con, "NBA Cup 2026", "Thunder", 500.0, now=T0)
    P.close_early(con, b, 0.0, now=T0)                     # cancelling a plan: P&L 0
    assert P.get_position(con, b).pnl == 0.0
    assert P.open_tournaments(con) == {"CFP 2026"}
    assert [p.id for p in P.list_positions(con)] == [a]
    assert [p.id for p in P.list_positions(con, open_only=False)] == [a, b]


def test_migration_adds_columns_to_old_db(tmp_path):
    path = tmp_path / "old.db"
    old = sqlite3.connect(path)
    old.execute("CREATE TABLE positions (id INTEGER PRIMARY KEY, signal_id INTEGER, state TEXT, budget REAL, "
                "no_price REAL, opened_at TEXT, closed_at TEXT, pnl REAL)")
    old.commit()
    old.close()
    con = storage.connect(path)
    cols = {r[1] for r in con.execute("PRAGMA table_info(positions)")}
    assert {"tournament", "participant", "no_shares"} <= cols
    storage.connect(path)  # idempotent


def test_reminder_text_kyiv_time(con):
    pid = _bought(con)
    pos = P.get_position(con, pid)
    winter = MatchMarket(Venue.KALSHI, "E", "KX-1", "Georgia", "Ohio State", Quote(0.6, 0.62),
                         starts_at=datetime(2027, 1, 1, 18, 30, tzinfo=UTC))
    txt = P.reminder_text(pos, winter)
    assert "Перекатати банк $570.00 на матч Georgia — Ohio State о 20:30 (Київ)" in txt
    assert txt.endswith(DISCLAIMER)
    summer = {"opponent": "Texas", "starts_at": datetime(2027, 7, 1, 18, 30, tzinfo=UTC)}
    assert "о 21:30 (Київ)" in P.reminder_text(pos, summer)
    assert "час уточнюється" in P.reminder_text(pos, {"opponent": "TBD"})


def test_kyiv_fallback_offset_matches_eu_dst():
    assert P._kyiv_offset_fallback(datetime(2027, 3, 28, 0, 59, tzinfo=UTC)) == timedelta(hours=2)
    assert P._kyiv_offset_fallback(datetime(2027, 3, 28, 1, 0, tzinfo=UTC)) == timedelta(hours=3)
    assert P._kyiv_offset_fallback(datetime(2027, 10, 31, 0, 59, tzinfo=UTC)) == timedelta(hours=3)
    assert P._kyiv_offset_fallback(datetime(2027, 10, 31, 1, 0, tzinfo=UTC)) == timedelta(hours=2)
