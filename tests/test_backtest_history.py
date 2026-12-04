"""Offline tests for backtest.history helpers (no network)."""

from datetime import UTC, datetime
from pathlib import Path

import pytest

from hedge_scanner.backtest.history import (
    SPECS,
    ask_before,
    asof,
    asof_series,
    candidate_match_events,
    candle_mid,
    date_code,
    field_sums,
    grid,
    load_all,
    parse_candles_any,
    two_sided_mid,
)

DATA = Path(__file__).resolve().parent.parent / "data" / "history"


def test_asof_never_uses_future_points():
    pts = [(10, 0.1), (20, 0.2), (30, 0.3)]
    assert asof(pts, 9) is None
    assert asof(pts, 10) == 0.1
    assert asof(pts, 29) == 0.2
    assert asof_series(pts, [5, 20, 25, 40]) == [None, 0.2, 0.2, 0.3]


def test_asof_series_after_market_close():
    pts = [(10, 0.4)]
    assert asof_series(pts, [10, 50], valid_until=30, after=0.0) == [0.4, 0.0]


def test_parse_candles_both_formats():
    live = {"candlesticks": [{"end_period_ts": 100, "yes_bid": {"close_dollars": "0.20"},
                              "yes_ask": {"close_dollars": "0.22"}, "price": {"close_dollars": "0.21"}}]}
    hist = {"candlesticks": [{"end_period_ts": 100, "yes_bid": {"close": "0.2000"},
                              "yes_ask": {"close": "0.2200"}, "price": {"close": None}}]}
    a, b = parse_candles_any(live)[0], parse_candles_any(hist)[0]
    assert (a["bid"], a["ask"]) == (b["bid"], b["ask"]) == (0.2, 0.22)
    assert candle_mid(a) == pytest.approx(0.21)
    assert candle_mid({"bid": None, "ask": 0.02, "price": None}) == pytest.approx(0.01)


def test_two_sided_mid_ignores_bare_asks():
    assert two_sided_mid({"bid": 0.0, "ask": 0.01}) == 0.0
    assert two_sided_mid({"bid": None, "ask": 0.02}) == 0.0
    assert two_sided_mid({"bid": 0.2, "ask": 0.22}) == pytest.approx(0.21)
    assert two_sided_mid({"bid": None, "ask": None}) is None


def test_ask_before_match_start():
    cs = [{"ts": 100, "bid": 0.6, "ask": 0.62}, {"ts": 200, "bid": 0.7, "ask": 0.72},
          {"ts": 300, "bid": 0.98, "ask": 0.99}]
    assert ask_before(cs, 250) == (0.7, 0.72)
    assert ask_before(cs, 50) == (None, None)


def test_date_code_and_event_filter():
    assert date_code("KXATPMATCH-26JAN25ALCDJO") == datetime(2026, 1, 25, tzinfo=UTC)
    evs = [{"t": "KXATPMATCH-26JAN25ALCDJO", "title": "Alcaraz vs Djokovic"},
           {"t": "KXATPMATCH-26MAR25ALCDJO", "title": "Alcaraz vs Djokovic"},
           {"t": "KXATPMATCH-26JAN25SINSHE", "title": "Sinner vs Shelton"}]
    got = candidate_match_events(evs, "Carlos Alcaraz", datetime(2026, 1, 15, tzinfo=UTC),
                                 datetime(2026, 2, 1, tzinfo=UTC))
    assert [e["t"] for e in got] == ["KXATPMATCH-26JAN25ALCDJO"]
    only = candidate_match_events(evs, "Carlos Alcaraz", datetime(2026, 1, 1, tzinfo=UTC),
                                  datetime(2026, 4, 1, tzinfo=UTC), match_days=("26MAR25",))
    assert [e["t"] for e in only] == ["KXATPMATCH-26MAR25ALCDJO"]


def test_field_sums_and_grid():
    assert grid(0, 10, 5) == [0, 5, 10]
    assert field_sums({"a": [0.5, None], "b": [0.6, None]}, 2) == [pytest.approx(1.1), None]


def test_specs_unique_keys():
    keys = [s.key for s in SPECS]
    assert len(keys) == len(set(keys))


def test_committed_datasets_are_consistent():
    for ds in load_all(DATA):
        n = len(ds["ts"])
        assert len(ds["field_sum"]) == n
        assert all(ds["ts"][i] < ds["ts"][i + 1] for i in range(n - 1))
        for p in ds["participants"].values():
            assert len(p["pm_yes"]) == len(p["k_mid"]) == n
        assert ds["winner"]["kalshi"]
