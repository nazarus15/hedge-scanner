"""Opt-in calibration in the scan (calibration.py). Offline; defaults must stay unchanged."""

from datetime import UTC, datetime

import pytest

from hedge_scanner import calibration, storage
from hedge_scanner.models import OutrightMarket, Quote, Venue
from hedge_scanner.scan import TournamentData, evaluate_tournament, wants_calibration
from hedge_scanner.strategy import DEFAULT_V

NOW = datetime(2026, 12, 4, tzinfo=UTC)


def _store(con, rows):
    con.executemany("INSERT INTO calibration (key, value, n, updated_at) VALUES (?,?,?,'x')", rows)
    con.commit()


def test_load_and_lookups(tmp_path):
    con = storage.connect(tmp_path / "c.db")
    _store(con, [("v:0.50-0.60", 0.045, 6), ("v:0.70-0.80", 0.023, 12), ("v:0.90-1.00", 0.009, 21),
                 ("pbias:kalshi_outright:0.10-0.20", 0.05, 56), ("pbias:kalshi_outright:0.40-0.50", 0.0, 11),
                 ("brier:kalshi_outright", 0.15, 900), ("weird", 1.0, 1)])
    cal = calibration.load(con)
    assert cal.v_for(0.75) == (0.023, 12)
    # review H2: an underdog's cost is ~4 pp higher than the favourite bucket -> keep the model value
    assert cal.v_for(0.25) is None and cal.v_for(0.3) is None
    assert cal.v_for(1.0) == (0.009, 21)
    assert cal.v_for(0.55) is None                   # n 6 < 10
    assert cal.v_for(None) is None                   # review M1: no pooled fallback -> DEFAULT_V
    assert cal.p_bias("kalshi_outright", 0.15) == (0.05, 56)
    assert cal.p_bias("kalshi_outright", 0.45) is None
    p, note = cal.adjust_p("kalshi_outright", 0.15)
    assert p == pytest.approx(0.20) and "+5.0 пп з 56" in note
    assert cal.adjust_p("bt_model", 0.15) == (0.15, None)


def _data():
    pm = [OutrightMarket(Venue.POLYMARKET, "T", "Alpha", Quote(0.25, 0.26), "pm-a"),
          OutrightMarket(Venue.POLYMARKET, "T", "Beta", Quote(0.70, 0.71), "pm-b")]
    ko = [OutrightMarket(Venue.KALSHI, "T", "Alpha", Quote(0.19, 0.21), "k-a"),
          OutrightMarket(Venue.KALSHI, "T", "Beta", Quote(0.79, 0.81), "k-b")]
    return TournamentData(pm, ko, [])


T = {"name": "T", "format": "knockout", "matches_left": 3}


def _strategy(signals):
    """Strategy verdicts only: Alpha PM .25 vs Kalshi ask .21 is also an outright arbitrage signal."""
    return [s for s in signals if s.p_source != "arbitrage"]


def test_scan_unchanged_without_calibration_and_calibrated_with_it(tmp_path):
    base = {s.participant: s for s in _strategy(evaluate_tournament(T, _data(), now=NOW))}
    a = base["Alpha"]
    assert a.p_title == pytest.approx(0.2)
    assert a.roi_if_wins == pytest.approx(0.25 / (0.2 * (1 + DEFAULT_V) ** 3) - 1)
    assert not any("калібровано" in n for n in a.notes)

    con = storage.connect(tmp_path / "c.db")
    _store(con, [("v:0.70-0.80", 0.02, 40)])
    cal = calibration.load(con)
    empty = {s.participant: s for s in _strategy(evaluate_tournament(T, _data(), now=NOW,
                                                           calibration=calibration.load(storage.connect(
                                                               tmp_path / "e.db"))))}
    assert empty["Alpha"].roi_if_wins == pytest.approx(a.roi_if_wins)   # empty table == defaults
    got = {s.participant: s for s in _strategy(evaluate_tournament(T, _data(), now=NOW, calibration=cal))}
    g = got["Alpha"]
    # no bracket -> the future matches' prices are unknown -> v stays DEFAULT_V (review M1)
    assert g.roi_if_wins == pytest.approx(a.roi_if_wins)
    assert not any("калібровано" in n for n in g.notes)
    assert g.p_title == pytest.approx(0.2)                               # no pbias rows -> p unchanged


def test_calibrated_v_for_known_favourite_price(tmp_path):
    # bracket A-B / C-D: A's semi is quoted (real v), the final's model price is ~.72 -> bucket .7-.8
    from hedge_scanner.models import MatchMarket  # noqa: PLC0415

    t = {"name": "T", "format": "knockout", "matches_left": 2, "bracket": ["A", "B", "C", "D"],
         "kalshi_match_series": "X"}
    pm = [OutrightMarket(Venue.POLYMARKET, "T", "A", Quote(0.50, 0.51), "pa")]
    k = [OutrightMarket(Venue.KALSHI, "T", n, Quote(b, b + 0.02), n)
         for n, b in (("A", .44), ("B", .14), ("C", .24), ("D", .14))]
    when = datetime(2026, 12, 10, tzinfo=UTC)
    ms = [[MatchMarket(Venue.KALSHI, "E1", "E1-A", "A", "B", Quote(.64, .66), when),
           MatchMarket(Venue.KALSHI, "E1", "E1-B", "B", "A", Quote(.38, .40), when)]]
    data = TournamentData(pm, k, ms)
    base = evaluate_tournament(t, data, now=NOW)[0]
    con = storage.connect(tmp_path / "c.db")
    _store(con, [(f"v:{lo:.2f}-{lo + .1:.2f}", 0.001, 40) for lo in (.5, .6, .7, .8, .9)])
    got = evaluate_tournament(t, data, now=NOW, calibration=calibration.load(con))[0]
    assert "калібровано: v з 40 матчів" in got.notes
    assert got.required < base.required                     # final's v replaced by 0.1 %


def _cal(con):
    return calibration.load(con)


def test_pbias_applied_only_with_enough_observations(tmp_path):
    con = storage.connect(tmp_path / "c.db")
    _store(con, [("pbias:kalshi_outright:0.20-0.30", 0.03, 29)])
    s = {x.participant: x for x in _strategy(evaluate_tournament(T, _data(), now=NOW, calibration=_cal(con)))}
    assert s["Alpha"].p_title == pytest.approx(0.2)
    _store(con, [("pbias:kalshi_outright:0.10-0.20", 0.03, 30)])   # 0.2 is in [0.2, 0.3): still 29
    con.execute("UPDATE calibration SET n=30 WHERE key='pbias:kalshi_outright:0.20-0.30'")
    s = {x.participant: x for x in _strategy(evaluate_tournament(T, _data(), now=NOW, calibration=_cal(con)))}
    assert s["Alpha"].p_title == pytest.approx(0.23)
    assert any(n.startswith("калібровано: p kalshi_outright +3.0 пп") for n in s["Alpha"].notes)


def test_wants_calibration_config_levels():
    assert wants_calibration({}, {}) is False
    assert wants_calibration({}, {"use_calibration": True}) is True
    assert wants_calibration({"use_calibration": False}, {"use_calibration": True}) is False
    assert wants_calibration({"use_calibration": True}, {}) is True
