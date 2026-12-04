import json
import math
from pathlib import Path

import pytest

from hedge_scanner.model.bracket import Bracket
from hedge_scanner.model.estimate import SOURCE_MATCHES, SOURCE_MODEL, estimate_p
from hedge_scanner.model.ratings import (
    bt_pairwise,
    fit_from_matches,
    fit_to_title_targets,
    monte_carlo_title,
    title_probabilities,
)

FIX = Path(__file__).parent / "fixtures"
CFP = ["S1", "BYE", "S8", "S9", "S4", "BYE", "S5", "S12",
       "S3", "BYE", "S6", "S11", "S2", "BYE", "S7", "S10"]
EIGHT = list("ABCDEFGH")
S8 = {"A": 6.0, "B": 1.0, "C": 2.5, "D": 1.5, "E": 4.0, "F": 0.7, "G": 3.0, "H": 2.0}


def test_equal_strengths_give_one_over_n():
    b = Bracket.from_slots([f"P{i}" for i in range(16)])
    tp = title_probabilities(b, {f"P{i}": 1.0 for i in range(16)})
    assert all(v == pytest.approx(1 / 16) for v in tp.values())


def test_title_probs_sum_to_one_with_byes_and_eliminations():
    strengths = {f"S{i}": 13.0 - i for i in range(1, 13)}
    b = Bracket.from_slots(CFP, eliminated={"S9", "S12"})
    tp = title_probabilities(b, strengths)
    assert set(tp) == set(b.alive)
    assert sum(tp.values()) == pytest.approx(1.0)


@pytest.mark.parametrize("use_numpy", [False, True])
def test_dp_matches_monte_carlo_within_3_sigma(use_numpy):
    if use_numpy:
        pytest.importorskip("numpy")
    strengths = {f"S{i}": 13.0 - i for i in range(1, 13)}
    b = Bracket.from_slots(CFP)
    sims = 20_000 if not use_numpy else 200_000
    exact = title_probabilities(b, strengths)
    mc = monte_carlo_title(b, strengths, sims=sims, seed=7, use_numpy=use_numpy)
    for k, p in exact.items():
        sigma = math.sqrt(p * (1 - p) / sims)
        assert abs(mc[k] - p) <= 3 * sigma + 1e-12, k


def test_fit_from_matches_recovers_strengths():
    true = {"A": 4.0, "B": 2.0, "C": 1.0, "D": 0.5}
    pw = bt_pairwise(true)
    pairs = [("A", "B", pw("A", "B")), ("B", "C", pw("B", "C")),
             ("C", "D", pw("C", "D")), ("A", "D", pw("A", "D"))]
    fit = fit_from_matches(pairs)
    fpw = bt_pairwise(fit)
    for a in true:
        for b in true:
            if a != b:
                assert fpw(a, b) == pytest.approx(pw(a, b), abs=1e-9)


def test_fit_to_title_targets_synthetic_eight():
    b = Bracket.from_slots(EIGHT)
    targets = title_probabilities(b, S8)
    fit = fit_to_title_targets(b, targets)
    got = title_probabilities(b, fit)
    for k, v in targets.items():
        assert got[k] == pytest.approx(v, abs=0.02)
    # BT title probs pin strengths up to scale -> pairwise must come back too
    assert bt_pairwise(fit)("A", "E") == pytest.approx(bt_pairwise(S8)("A", "E"), abs=0.01)


def _kalshi_nbacup_targets():
    data = json.loads((FIX / "real_kalshi_nbacup.json").read_text())
    mids = {m["yes_sub_title"]: (float(m["yes_bid_dollars"]) + float(m["yes_ask_dollars"])) / 2
            for m in data["markets"]}
    total = sum(mids.values())
    return [m["yes_sub_title"] for m in data["markets"]], {k: v / total for k, v in mids.items()}


def test_fit_to_kalshi_nbacup_outright():
    order, targets = _kalshi_nbacup_targets()   # assumed bracket order = listing order
    b = Bracket.from_slots(order)
    fit = fit_to_title_targets(b, targets)
    got = title_probabilities(b, fit)
    for k, v in targets.items():
        assert got[k] == pytest.approx(v, abs=0.02), k
    est = estimate_p(b, "San Antonio", strengths=fit)
    assert est.p == pytest.approx(targets["San Antonio"], abs=0.02)
    assert est.source == SOURCE_MODEL
    assert len(est.path_probs) == 3


def test_estimate_p_equals_dp_without_prices():
    b = Bracket.from_slots(EIGHT, eliminated={"B"})
    tp = title_probabilities(b, S8)
    for t in b.alive:
        assert estimate_p(b, t, strengths=S8).p == pytest.approx(tp[t])
    assert estimate_p(b, "B", strengths=S8).p == 0.0


def test_estimate_p_uses_scheduled_match_price():
    b = Bracket.from_slots(EIGHT)
    est = estimate_p(b, "A", strengths=S8, scheduled_match_prices={"A": 0.78, "B": 0.26})
    assert est.source == SOURCE_MATCHES
    assert est.path_probs[0] == pytest.approx(0.78 / (0.78 + 0.26))
    base = estimate_p(b, "A", strengths=S8)
    assert est.path_probs[1:] == pytest.approx(base.path_probs[1:])
    assert est.p == pytest.approx(math.prod(est.path_probs))


def test_scheduled_price_of_opponent_match_feeds_later_round():
    b = Bracket.from_slots(EIGHT)
    base = estimate_p(b, "A", strengths=S8)
    # C is a heavy favourite vs D on Kalshi -> A's semi opponent is stronger
    est = estimate_p(b, "A", strengths=S8, scheduled_match_prices={"C": 0.95, "D": 0.05})
    assert est.source == SOURCE_MODEL           # A's own next match not priced
    assert est.path_probs[0] == pytest.approx(base.path_probs[0])
    assert est.path_probs[1] < base.path_probs[1]


def test_price_ignored_when_next_opponent_unknown():
    b = Bracket.from_slots(CFP)
    est = estimate_p(b, "S1", strengths={f"S{i}": 1.0 for i in range(1, 13)},
                     scheduled_match_prices={"S1": 0.9})
    assert est.source == SOURCE_MODEL
    assert len(est.path_probs) == 3
