"""End-to-end evaluation on real fixtures (2026-12-03), no network."""

import json
from datetime import UTC, datetime
from pathlib import Path

import pytest

from hedge_scanner.collectors.kalshi import group_matches, parse_outrights
from hedge_scanner.collectors.polymarket import parse_event_outrights
from hedge_scanner.models import OutrightMarket, Quote, Venue
from hedge_scanner.pricing import match_overhead, price_with_fee
from hedge_scanner.scan import TournamentData, _kalshi_fair, evaluate_tournament

FX = Path(__file__).parent / "fixtures"
NOW = datetime(2026, 12, 3, 15, 30, tzinfo=UTC)


def load(name):
    return json.loads((FX / name).read_text(encoding="utf-8"))


def cfp_data():
    return TournamentData(
        parse_event_outrights(load("real_pm_cfp.json")[0]),
        parse_outrights(load("real_kalshi_ncaaf.json")["markets"], "CFP"),
        group_matches(load("real_kalshi_ncaafgame.json")["markets"]),
    )


def nba_data():
    return TournamentData(
        parse_event_outrights(load("real_pm_nbacup.json")[0]),
        parse_outrights(load("real_kalshi_nbacup.json")["markets"], "NBA Cup"),
        group_matches(load("real_kalshi_nbagame.json")["markets"]),
    )


CFP = {"name": "CFP 2026", "format": "knockout", "matches_left": 4, "kalshi_match_series": "KXNCAAFGAME",
       "aliases": {"Miami Hurricanes": ["Miami (FL)"]},
       "participants": {"Georgia Bulldogs": {"matches_left": 3}}}


def test_p_never_from_polymarket_and_values_from_kalshi():
    sigs = evaluate_tournament(CFP, cfp_data(), now=NOW)
    g = next(s for s in sigs if s.participant == "Georgia Bulldogs")
    assert g.p_source == "kalshi_outright"
    assert g.yes_pm_bid == pytest.approx(0.399)
    # Kalshi UGA mid 0.405, de-vigged over the field -> not equal to the PM price
    assert 0.35 < g.p_title < 0.45 and g.p_title != pytest.approx(g.yes_pm_bid)
    assert g.matches_left == 3
    assert all("polymarket" not in s.p_source for s in sigs)


def test_conference_final_is_not_taken_as_tournament_match():
    sigs = evaluate_tournament(CFP, cfp_data(), now=NOW)
    g = next(s for s in sigs if s.participant == "Georgia Bulldogs")
    assert not any("Texas" in n for n in g.notes)  # SEC Championship Georgia vs Texas, Dec 5
    assert any("немає відкритого матчу" in n for n in g.notes)


def test_match_accepted_after_start_date():
    t = dict(CFP, starts_at="2026-12-05")
    g = next(s for s in evaluate_tournament(t, cfp_data(), now=NOW) if s.participant == "Georgia Bulldogs")
    assert any("Georgia vs Texas" in n for n in g.notes)


def test_longshots_skipped_and_fee_note():
    sigs = evaluate_tournament(CFP, cfp_data(), now=NOW)
    assert all(s.p_title is None or s.p_title >= 0.15 for s in sigs)
    assert all(any("лімітним" in n for n in s.notes) for s in sigs)


def test_bracket_model_path_and_ev_per_day():
    names = ["San Antonio", "Portland", "Philadelphia", "Boston", "Detroit", "Dallas", "Atlanta", "Memphis"]
    t = {"name": "NBA Cup 2026", "format": "knockout", "matches_left": 3, "bracket": names}
    sigs = evaluate_tournament(t, nba_data(), now=NOW)
    sas = next(s for s in sigs if s.participant == "San Antonio Spurs")
    assert sas.p_source == "bt_model"
    assert sas.matches_left == 3
    # fitted to the Kalshi outright -> p close to the de-vigged Kalshi price
    assert sas.p_title == pytest.approx(0.325, abs=0.02)
    assert sas.days_locked and sas.days_locked > 20
    assert sas.ev_per_day == pytest.approx(sas.ev / sas.days_locked)


def test_depth_only_for_candidates(monkeypatch):
    calls = []

    def depth(row):
        calls.append(row.participant)
        return 500.0

    t = dict(CFP, participants={"Georgia Bulldogs": {"matches_left": 3, "p_manual": 0.30}})
    sigs = evaluate_tournament(t, cfp_data(), now=NOW, depth_fn=depth)
    g = next(s for s in sigs if s.participant == "Georgia Bulldogs")
    assert g.verdict.startswith("🟢") and g.max_budget == 500.0
    assert any("глибина" in n for n in g.notes)
    assert calls == ["Georgia Bulldogs"]
    assert sigs[0].participant == "Georgia Bulldogs"  # ranked first by EV/day


def om(name, bid, ask, last=None):
    return OutrightMarket(Venue.KALSHI, "T", name, Quote(bid, ask, last), name)


def test_kalshi_devig_ignores_one_sided_longshots():
    field = [om("Georgia", 0.40, 0.41, 0.41), om("Notre Dame", 0.18, 0.19, 0.19), om("Texas", 0.11, 0.12),
             om("Miami", 0.07, 0.08), om("Indiana", 0.05, 0.06), om("Utah", 0.04, 0.05),
             om("Oregon", 0.03, 0.04), om("Ole Miss", 0.02, 0.03)]
    field += [om(f"Team {i}", None, 0.01, 0.01) for i in range(50)]
    fair = _kalshi_fair(field)
    assert "Team 1" not in fair and len(fair) == 8
    assert fair["Georgia"] == pytest.approx(0.405 / 0.94)


def test_kalshi_devig_drops_wide_quotes_and_bad_field_sum():
    # review finding: a .01/.99 market added .50 to the field and produced a false green
    field = [om("A", 0.28, 0.32), om("B", 0.30, 0.34), om("C", 0.20, 0.24), om("C2", 0.09, 0.11),
             om("D", 0.01, 0.99)]
    fair = _kalshi_fair(field)
    assert "D" not in fair and fair["A"] == pytest.approx(0.30 / 0.94)
    # only part of the field quoted two-sided -> sum far below 1 -> no Kalshi p at all
    assert _kalshi_fair([om("A", 0.28, 0.32), om("B", 0.08, 0.12)]) == {}


def _bracket_case(next_quote, pm_yes=0.50):
    t = {"name": "T", "format": "knockout", "matches_left": 2, "bracket": ["A", "B", "C", "D"],
         "kalshi_match_series": "X"}
    from hedge_scanner.models import MatchMarket  # noqa: PLC0415

    pm = [OutrightMarket(Venue.POLYMARKET, "T", "A", Quote(pm_yes, pm_yes + 0.01), "pa")]
    k = [om("A", 0.44, 0.46), om("B", 0.14, 0.16), om("C", 0.24, 0.26), om("D", 0.14, 0.16)]
    when = datetime(2026, 12, 10, tzinfo=UTC)
    matches = [[MatchMarket(Venue.KALSHI, "E1", "E1-A", "A", "B", next_quote, when),
                MatchMarket(Venue.KALSHI, "E1", "E1-B", "B", "A", Quote(0.38, 0.40), when)]]
    return evaluate_tournament(t, TournamentData(pm, k, matches), now=NOW)[0]


def test_stale_one_sided_match_quote_is_ignored():
    # review finding 1: bid None / ask .70 / last .30 used to give p=0.197 and a fake +130% ROI
    s = _bracket_case(Quote(None, 0.70, 0.30))
    # A's own side is unusable; the semifinal comes from B's two-sided quote: P(A) = 1 - .39
    stale = _bracket_case(Quote(None, 0.70, 0.30))
    fresh_b_only = s.p_title / 0.61
    assert 0 < fresh_b_only < 1 and stale.p_title > 0.3   # was 0.197 with the stale .30
    assert s.roi_if_wins < 0.5


def test_quoted_match_overhead_includes_overround():
    # review finding 4: mids .65 + .39 = 1.04. p uses the devigged .625; v1 must be measured
    # against the same .625 so that p·(1+v1)·… equals the real cost (.66 + fee) of the bet.
    s = _bracket_case(Quote(0.64, 0.66))
    assert s.p_source == "matches+model"
    p1 = 0.65 / 1.04
    p2 = s.p_title / p1                      # model probability of the final
    expected = (price_with_fee(0.66) / p1) * (1 + match_overhead(p2))
    assert s.required == pytest.approx(expected)


def test_match_overhead_never_negative_for_heavy_favourites():
    # review finding 6: ask was capped at 0.99 -> v<0 for fair > 0.985
    assert match_overhead(0.995) >= 0
    assert match_overhead(0.95) == pytest.approx(0.009, abs=0.003)  # rule of thumb unchanged
