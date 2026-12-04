"""Maker execution mode, outright arbitrage PM vs Kalshi, group-format flag (ROADMAP 5.x)."""

from datetime import UTC, datetime

import pytest

from hedge_scanner.arbitrage import outright_arbs
from hedge_scanner.jobs import ALERT_VERDICTS
from hedge_scanner.models import OutrightMarket, Quote, Venue
from hedge_scanner.notify import format_signal
from hedge_scanner.pricing import bet_cost, check_execution, match_overhead_for, quote_overhead
from hedge_scanner.scan import MAKER_NOTE, TournamentData, evaluate_tournament, execution_for
from hedge_scanner.strategy import DEFAULT_V, DEFAULT_V_MAKER, Candidate, default_v, evaluate, green_roi

NOW = datetime(2026, 12, 4, tzinfo=UTC)


def test_bet_cost_taker_vs_maker():
    # taker: ask .72 + 0.07·.72·.28 = .734112 ; maker: bid .70 + 0.0175·.70·.30 = .703675
    assert bet_cost(0.70, 0.72) == pytest.approx(0.734112)
    assert bet_cost(0.70, 0.72, "maker") == pytest.approx(0.703675)
    assert bet_cost(None, 0.72, "maker") == pytest.approx(0.734112)   # no bid -> taker cost
    with pytest.raises(ValueError):
        check_execution("market")


def test_maker_overheads_are_much_lower():
    assert match_overhead_for(0.70, "maker") == pytest.approx(0.0175 * 0.30)   # 0.525 %
    assert match_overhead_for(0.70) == pytest.approx(0.0279, abs=1e-4)          # taker 2.8 % (CLAUDE.md)
    # quoted match .70/.72 with fair .71: maker floored at 0 (a fill below fair is not planned on)
    assert quote_overhead(0.70, 0.72, 0.71, "maker") == 0.0
    assert quote_overhead(0.70, 0.72, 0.71) == pytest.approx(0.734112 / 0.71 - 1)
    assert default_v("maker") == DEFAULT_V_MAKER < default_v() == DEFAULT_V


def test_outright_arb_legs():
    # NO PM .75 + YES Kalshi .21 + fee .011613 = .971613 -> +2.92 %
    [a] = outright_arbs("Alpha", 0.25, 0.26, 0.19, 0.21)
    assert a.leg == "NO PM + YES Kalshi"
    assert a.cost == pytest.approx(0.971613)
    assert a.roi == pytest.approx(1 / 0.971613 - 1)
    # mirror: YES PM .20 + NO Kalshi (1 − .26 = .74) + fee .013468 = .953468 -> +4.9 %
    [b] = outright_arbs("Beta", 0.19, 0.20, 0.26, 0.28)
    assert b.leg == "YES PM + NO Kalshi" and b.cost == pytest.approx(0.20 + 0.74 + 0.07 * 0.74 * 0.26)
    assert outright_arbs("Same", 0.25, 0.26, 0.25, 0.26) == []                  # no edge
    assert outright_arbs("Fee", 0.25, 0.26, 0.19, 0.21, pm_fee=0.05) == []      # PM taker fee eats it
    assert outright_arbs("Nil", None, None, 0.19, 0.21) == []


def _data():
    pm = [OutrightMarket(Venue.POLYMARKET, "T", "Alpha", Quote(0.25, 0.26), "pm-a"),
          OutrightMarket(Venue.POLYMARKET, "T", "Beta", Quote(0.70, 0.71), "pm-b")]
    ko = [OutrightMarket(Venue.KALSHI, "T", "Alpha", Quote(0.19, 0.21), "k-a"),
          OutrightMarket(Venue.KALSHI, "T", "Beta", Quote(0.79, 0.81), "k-b")]
    return TournamentData(pm, ko, [])


T = {"name": "T", "format": "knockout", "matches_left": 3}


def test_scan_maker_mode_and_arbitrage_signal():
    taker = evaluate_tournament(T, _data(), now=NOW)
    maker = evaluate_tournament(T, _data(), now=NOW, execution="maker")
    st = {s.participant: s for s in taker if s.p_source != "arbitrage"}
    sm = {s.participant: s for s in maker if s.p_source != "arbitrage"}
    # p .2, YES .25, 3 matches: taker ROI = .25/(.2·1.026³) − 1, maker = .25/(.2·1.005³) − 1
    assert st["Alpha"].roi_if_wins == pytest.approx(0.25 / (0.2 * 1.026 ** 3) - 1)
    assert sm["Alpha"].roi_if_wins == pytest.approx(0.25 / (0.2 * 1.005 ** 3) - 1)
    assert MAKER_NOTE in sm["Alpha"].notes and MAKER_NOTE not in st["Alpha"].notes
    assert sm["Alpha"].verdict == "🟢 Кандидат"                     # +23.1 % > 10 %
    arbs = {s.participant: s for s in taker if s.p_source == "arbitrage"}
    assert {s.verdict for s in arbs.values()} == {"💰 Арбітраж"}
    assert arbs["Alpha"].roi_if_wins == pytest.approx(1 / 0.971613 - 1)
    # Beta: YES PM ask .71 + NO Kalshi (1 − .79 = .21) + fee .011613 = .931613 -> +7.3 %
    assert arbs["Beta"].roi_if_wins == pytest.approx(1 / 0.931613 - 1)
    assert any("Рішення і виконання — вручну" in n for n in arbs["Alpha"].notes)
    assert "💰" in ALERT_VERDICTS
    assert "Арбітраж" in format_signal(arbs["Alpha"])
    with pytest.raises(ValueError):
        evaluate_tournament(T, _data(), now=NOW, execution="fast")


def test_maker_needs_ten_percent_for_green():
    # YES .23, p .2, 3 matches: maker ROI = .23/(.2·1.005³) − 1 = +13.3 %, at YES .22 = +8.4 %
    c = Candidate("T", "A", "knockout", 3, 0.23, p_kalshi=0.2)
    assert evaluate(c, DEFAULT_V_MAKER, green_roi("maker")).verdict == "🟢 Кандидат"
    c.yes_pm_bid = 0.22
    s = evaluate(c, DEFAULT_V_MAKER, green_roi("maker"))
    assert s.roi_if_wins == pytest.approx(0.22 / (0.2 * 1.005 ** 3) - 1)
    assert s.verdict == "🟡 На межі"                                  # 🟢 under the taker 5 % rule
    assert evaluate(c, DEFAULT_V_MAKER).verdict == "🟢 Кандидат"
    assert green_roi() == 0.05 and green_roi("maker") == 0.10


def test_execution_from_config():
    assert execution_for({}, {}) == "taker"
    assert execution_for({}, {"execution": "maker"}) == "maker"
    assert execution_for({"execution": "taker"}, {"execution": "maker"}) == "taker"


def test_group_format_explains_the_risk():
    c = Candidate("ATP Finals", "Sinner", "round_robin", 5, 0.45, p_kalshi=0.40)
    s = evaluate(c)
    assert s.verdict == "⛔ Не підходить"
    assert any("груповий етап" in n and "весь бюджет" in n for n in s.notes)
    c.format = "swiss"
    assert "груповий етап" in evaluate(c).notes[0]
    c.format = "league_season"
    assert evaluate(c).notes[0] == "format 'league_season' is not knockout"


def test_arbitrage_alerts_do_not_fight_the_strategy_verdict(tmp_path):
    from hedge_scanner import storage  # noqa: PLC0415
    from hedge_scanner.notify import record_alert, should_alert  # noqa: PLC0415

    con = storage.connect(tmp_path / "a.db")
    sig = {(s.participant, s.p_source == "arbitrage"): s for s in evaluate_tournament(T, _data(), now=NOW)}
    green, arb = sig[("Alpha", False)], sig[("Alpha", True)]
    for s in (green, arb):
        assert should_alert(con, s, NOW)
        record_alert(con, s, NOW)
    later = datetime(2026, 12, 10, tzinfo=UTC)          # past the dedup window: still no repeat
    assert not should_alert(con, green, later) and not should_alert(con, arb, later)
