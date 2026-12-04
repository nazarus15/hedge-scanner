import pytest

from hedge_scanner import pricing as P


def test_overhead_from_quote_formula():
    # bid .69 / ask .71: mid .70, cost .71 + .07*.71*.29
    v = P.match_overhead_from_quote(0.69, 0.71)
    assert v == pytest.approx((0.71 + 0.07 * 0.71 * 0.29) / 0.70 - 1)
    assert v == pytest.approx(0.0349, abs=1e-4)


def test_overhead_from_quote_matches_model_for_same_spread():
    # 1¢ wide quote around .95 == match_overhead(.95, half_spread=.005)
    assert P.match_overhead_from_quote(0.945, 0.955) == pytest.approx(P.match_overhead(0.95, 0.005))


def test_wider_spread_costs_more():
    assert P.match_overhead_from_quote(0.60, 0.70) > P.match_overhead_from_quote(0.64, 0.66)


def test_overhead_from_quote_validation():
    with pytest.raises(ValueError):
        P.match_overhead_from_quote(0.7, 0.6)
    with pytest.raises(ValueError):
        P.match_overhead_from_quote(0.0, 0.6)


def test_path_overheads_mixes_quotes_and_model():
    fair = [0.80, 0.70, 0.55]
    v = P.path_overheads(fair, [(0.79, 0.81), None])
    assert v[0] == pytest.approx(P.match_overhead_from_quote(0.79, 0.81))
    assert v[1] == pytest.approx(P.match_overhead(0.70, 0.005))
    assert v[2] == pytest.approx(P.match_overhead(0.55, 0.005))
    assert P.path_overheads(fair, [], default_half_spread=0.01)[0] == pytest.approx(
        P.match_overhead(0.80, 0.01))


def test_path_overheads_plug_into_roi():
    v = P.path_overheads([0.9, 0.7, 0.5], [])
    roi = P.roi_if_favourite_wins(0.199, 0.155, v)
    assert roi == pytest.approx(0.199 / (0.155 * P.required_overvaluation(v)) - 1)
