"""Synthetic tests with known answers for backtest.simulate (offline)."""

import copy

import pytest

from hedge_scanner.backtest.simulate import (
    Params,
    matches_left,
    max_drawdown,
    run,
    sensitivity_grid,
    signals,
    summary,
    view_at,
    win_pnl,
)
from hedge_scanner.pricing import plan_position, price_with_fee

H = 3600
P0 = Params(pm_half_spread=0.0)   # synthetic YES is already the bid


def make_ds(key="t1", winner="A", *, a_yes=None, a_mid=None, b_yes=None, b_mid=None, asks=(0.6, 0.7, 0.8)):
    """4 grid points; 3 winner matches starting after ts[3]; field sum = 1 (mids are already p)."""
    ts = [0, H, 2 * H, 3 * H]
    return {
        "key": key, "format": "knockout", "expected_matches": 3,
        "winner": {"kalshi": winner, "pm": winner},
        "ts": ts, "field_sum": [1.0] * 4,
        "participants": {
            "A": {"pm_yes": a_yes or [0.30] * 4, "k_mid": a_mid or [0.30] * 4},
            "B": {"pm_yes": b_yes or [0.30] * 4, "k_mid": b_mid or [0.30] * 4},
        },
        "winner_matches": [{"start_ts": 100 * H + i * 10 * H, "bid": a - 0.01, "ask": a, "won": True}
                           for i, a in enumerate(asks)],
    }


def test_win_pnl_matches_plan_position_calculator():
    # control numbers from CLAUDE.md: B 1000, NO .43, 7 prices -> +252.49
    prices = [0.98, 0.97, 0.95, 0.92, 0.88, 0.82, 0.72]
    got = win_pnl(0.57, [price_with_fee(p) for p in prices], 1000)
    assert got == pytest.approx(plan_position(1000, 0.43, prices).pnl_if_wins)
    assert got == pytest.approx(252.49, abs=0.01)
    assert win_pnl(0.57, [price_with_fee(p) for p in prices], 1000, pm_fee=0.02) == pytest.approx(
        plan_position(1000, 0.43, prices, pm_entry_fee=0.02).pnl_if_wins)


def test_signal_and_known_pnl():
    # A: YES .40 vs p .25 -> ROI_win = .40/(.25*1.026^3) - 1 = 48.6% > 5% -> signal at ts 0
    ds = make_ds(a_yes=[0.40] * 4, a_mid=[0.25] * 4, b_yes=[0.30] * 4, b_mid=[0.35] * 4)
    trades = run([ds], P0)
    assert [t.participant for t in trades] == ["A"]
    t = trades[0]
    assert t.entry_ts == 0 and t.n == 3
    assert t.roi_pred == pytest.approx(0.40 / (0.25 * 1.026 ** 3) - 1)
    expected = 1000 * (0.40 / prod_cost([0.6, 0.7, 0.8]) - 1)
    assert t.pnl == pytest.approx(expected)
    assert not t.flags


def prod_cost(asks):
    out = 1.0
    for a in asks:
        out *= price_with_fee(a)
    return out


def test_loser_pnl_is_zero():
    ds = make_ds(winner="A", b_yes=[0.40] * 4, b_mid=[0.25] * 4)
    (t,) = run([ds], P0)
    assert t.participant == "B" and not t.won and t.pnl == 0.0


def test_no_look_ahead_signal_waits_for_data():
    # the edge appears only at ts[2]; a look-ahead bug would enter earlier
    ds = make_ds(a_yes=[0.25, 0.25, 0.40, 0.40], a_mid=[0.25] * 4)
    (t,) = signals(ds, P0)
    assert t.entry_ts == 2 * H


def test_no_look_ahead_future_changes_do_not_change_decision():
    ds = make_ds(a_yes=[0.40, 0.25, 0.25, 0.25], a_mid=[0.25] * 4)
    base = signals(ds, P0)
    future = copy.deepcopy(ds)
    future["participants"]["A"]["pm_yes"][1:] = [0.01, 0.99, 0.5]
    future["participants"]["A"]["k_mid"][1:] = [0.9, 0.9, 0.9]
    future["winner"]["kalshi"] = "B"
    got = signals(future, P0)
    assert [(t.participant, t.entry_ts, t.yes, t.p) for t in got] == \
           [(t.participant, t.entry_ts, t.yes, t.p) for t in base]


def test_view_hides_future_values():
    ds = make_ds(a_yes=[0.1, 0.2, 0.3, 0.4])
    v = view_at(ds, 1)
    assert v["participants"]["A"]["pm_yes"] == [0.1, 0.2]
    assert "winner" not in v


def test_rules_reject_low_p_and_large_n():
    ds = make_ds(a_yes=[0.20] * 4, a_mid=[0.10] * 4)        # p 10% < 15%
    assert signals(ds, P0) == []
    ds = make_ds(a_yes=[0.40] * 4, a_mid=[0.25] * 4)
    assert signals(ds, Params(max_n=2, pm_half_spread=0.0)) == []                # n = 3 > 2
    assert signals(ds, Params(threshold=0.60, pm_half_spread=0.0)) == []         # ROI 48.6% < 60%


def test_missing_match_ask_uses_flagged_fallback():
    ds = make_ds(a_yes=[0.40] * 4, a_mid=[0.25] * 4)
    ds["winner_matches"] = ds["winner_matches"][:2]          # final quote missing
    (t,) = run([ds], P0)
    assert t.flags and "fallback" in t.flags[0]
    mids = [(0.59 + 0.6) / 2, (0.69 + 0.7) / 2]
    fair = 0.25 / (mids[0] * mids[1])
    expected = 1000 * (0.40 / (prod_cost([0.6, 0.7]) * fair * 1.026) - 1)
    assert t.pnl == pytest.approx(expected)


def test_summary_and_drawdown():
    assert max_drawdown([100, -50, -80, 200, -10]) == pytest.approx(130)
    ds1 = make_ds("t1", winner="A", a_yes=[0.40] * 4, a_mid=[0.25] * 4)
    ds2 = make_ds("t2", winner="B", a_yes=[0.40] * 4, a_mid=[0.25] * 4)
    trades = run([ds1, ds2], P0)
    s = summary(trades)
    assert s["signals"] == 2 and s["hits"] == 1 and s["hit_rate"] == 0.5
    assert s["expected_hits"] == pytest.approx(0.5)
    assert s["total_pnl"] == pytest.approx(trades[0].pnl + trades[1].pnl)


def test_opening_round_adds_a_match_before_it_ends():
    ds = make_ds()
    ds["opening_round"] = {"names": ["B"], "until": 2 * H}
    assert matches_left(view_at(ds, 1), "B") == 4
    assert matches_left(view_at(ds, 1), "A") == 3
    assert matches_left(view_at(ds, 2), "B") == 3


def test_field_key_selects_devig_denominator():
    ds = make_ds(a_yes=[0.40] * 4, a_mid=[0.25] * 4)
    ds["field_sum_all_mids"] = [1.25] * 4                 # p = .25/1.25 = .20 instead of .25
    got = {t.participant: t for t in signals(ds, Params(field_key="field_sum_all_mids", pm_half_spread=0.0))}
    assert got["A"].p == pytest.approx(0.20)
    assert "B" in got                                       # p .24 < YES .30 only after the bigger devig


def test_no_entry_around_scheduled_match_and_bid_haircut():
    ds = make_ds(a_yes=[0.40] * 4, a_mid=[0.25] * 4)
    ds["winner_matches"][0]["start_ts"] = 5 * H          # ts 0..3H fall in [start-6h, start+8h)
    assert signals(ds, P0) == []
    ds = make_ds(a_yes=[0.40] * 4, a_mid=[0.25] * 4)
    (t,) = signals(ds, Params())                           # default half spread 0.5c off the YES price
    assert t.yes == pytest.approx(0.395)


def test_sensitivity_grid_shape():
    ds = make_ds(a_yes=[0.40] * 4, a_mid=[0.25] * 4)
    rows = sensitivity_grid([ds], thresholds=(0.0, 0.6), vs=(0.026,), max_ns=(2, 3), base=P0)
    assert len(rows) == 4
    got = {(r["threshold"], r["max_n"]): r["signals"] for r in rows}
    assert got == {(0.0, 2): 0, (0.0, 3): 1, (0.6, 2): 0, (0.6, 3): 0}
