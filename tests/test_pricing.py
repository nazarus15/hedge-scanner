"""Golden numbers from the Google Sheet 'Сканер турнірів: Polymarket vs Kalshi' (Dec 2026)."""

import pytest

from hedge_scanner import pricing as P
from hedge_scanner.strategy import Candidate, evaluate

V = 0.026


@pytest.mark.parametrize(
    "name, yes, p, n, roi",
    [
        ("Georgia (CFP)", 0.199, 0.155, 3, 0.189),
        ("San Antonio (NBA Cup)", 0.31, 0.33, 3, -0.130),
        ("Littler (PDC WC)", 0.45, 0.43, 7, -0.126),
    ],
)
def test_roi_matches_sheet(name, yes, p, n, roi):
    assert P.roi_if_favourite_wins(yes, p, [V] * n) == pytest.approx(roi, abs=0.0015), name


def test_georgia_with_four_matches_still_positive():
    # no bye in the bracket -> n=4
    assert P.roi_if_favourite_wins(0.199, 0.155, [V] * 4) == pytest.approx(0.158, abs=0.0015)


def test_ev_is_p_times_roi():
    roi = P.roi_if_favourite_wins(0.199, 0.155, [V] * 3)
    assert P.expected_value(0.199, 0.155, [V] * 3) == pytest.approx(0.155 * roi)


def test_calculator_example_matches_sheet():
    plan = P.plan_position(1000, 0.43, [0.98, 0.97, 0.95, 0.92, 0.88, 0.82, 0.72])
    assert plan.stake_no == pytest.approx(430.0)
    assert plan.first_bet == pytest.approx(570.0)
    assert plan.pnl_if_wins == pytest.approx(252.49, abs=0.01)
    assert plan.pnl_if_loses == 0


def test_breakeven_product():
    plan = P.plan_position(1000, 0.43, [0.9])
    assert plan.breakeven_odds_product == pytest.approx(1000 / 570)


def test_close_early():
    plan = P.plan_position(1000, 0.43, [0.98, 0.97])
    # nothing won yet, NO still at 0.43 -> back to zero
    assert plan.pnl_close_now(0, 0.43) == pytest.approx(0.0)


def test_kalshi_fee_formula():
    assert P.kalshi_fee(0.5) == pytest.approx(0.0175)
    assert P.price_with_fee(0.9) == pytest.approx(0.9 + 0.07 * 0.9 * 0.1)


@pytest.mark.parametrize("fair, expected", [(0.95, 0.009), (0.70, 0.028), (0.50, 0.045)])
def test_match_overhead_rule_of_thumb(fair, expected):
    assert P.match_overhead(fair, half_spread=0.005) == pytest.approx(expected, abs=0.003)


def test_devig_sums_to_one():
    fair = P.devig({"A": 0.5, "B": 0.4, "C": 0.2})
    assert sum(fair.values()) == pytest.approx(1.0)


def test_invalid_price_rejected():
    with pytest.raises(ValueError):
        P.kalshi_fee(1.2)


def test_verdicts():
    green = evaluate(Candidate("CFP", "Georgia", "knockout", 3, 0.199, p_kalshi=0.155))
    red = evaluate(Candidate("NBA Cup", "San Antonio", "knockout", 3, 0.31, p_kalshi=0.33))
    wait = evaluate(Candidate("AO", "Alcaraz", "knockout", 7, 0.57))
    swiss = evaluate(Candidate("Major", "X", "swiss", 3, 0.4, p_manual=0.3))
    longshot = evaluate(Candidate("AO", "Y", "knockout", 7, 0.15, p_manual=0.10))
    assert green.verdict.startswith("🟢")
    assert red.verdict.startswith("🔴")
    assert wait.verdict.startswith("⏳")
    assert swiss.verdict.startswith("⛔")
    assert longshot.verdict.startswith("⛔")
