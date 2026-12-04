"""Parser tests on real API responses captured 2026-12-03 (scripts/capture_fixtures.py).

Values below are what the venues returned at capture time; re-capturing means updating them.
"""

import json
from datetime import UTC, datetime
from pathlib import Path

import pytest

from hedge_scanner.collectors.kalshi import (
    group_matches,
    parse_candles,
    parse_orderbook,
    parse_outrights,
    yes_ask_depth,
)
from hedge_scanner.collectors.polymarket import (
    fillable_shares,
    max_no_budget,
    no_asks_from_yes_bids,
    parse_book,
    parse_event_outrights,
    parse_price_history,
)
from hedge_scanner.models import Venue

FX = Path(__file__).parent / "fixtures"
GEORGIA_YES = "33000335422798948167749980063080771407852117890256835198045532636621446136132"


def load(name):
    return json.loads((FX / name).read_text(encoding="utf-8"))


def by_name(rows):
    return {r.participant: r for r in rows}


# ---------------------------------------------------------------- Polymarket Gamma

def test_pm_cfp_outrights():
    ev = load("real_pm_cfp.json")[0]
    rows = by_name(parse_event_outrights(ev))
    assert len(rows) == 12
    g = rows["Georgia Bulldogs"]
    assert g.venue is Venue.POLYMARKET
    assert (g.quote.bid, g.quote.ask, g.quote.last) == pytest.approx((0.399, 0.40, 0.40))
    assert g.token_yes == GEORGIA_YES
    assert g.token_no.startswith("6541798995913988")
    assert g.taker_fee_rate == pytest.approx(0.05)
    assert g.url == "https://polymarket.com/event/ncaa-football-2026-national-champion"
    assert {"Texas Longhorns", "Miami Hurricanes", "Notre Dame Fighting Irish"} <= set(rows)


def test_pm_missing_best_bid_is_none():
    ohio = by_name(parse_event_outrights(load("real_pm_cfp.json")[0]))["Ohio State Buckeyes"]
    assert ohio.quote.bid is None
    assert ohio.quote.ask == pytest.approx(0.001)
    assert ohio.token_yes and ohio.token_no


def test_pm_nbacup_skips_closed_markets():
    ev = load("real_pm_nbacup.json")[0]
    rows = by_name(parse_event_outrights(ev))
    assert len(ev["markets"]) == 30 and len(rows) == 8
    spurs = rows["San Antonio Spurs"]
    assert (spurs.quote.bid, spurs.quote.ask) == pytest.approx((0.31, 0.32))
    assert spurs.taker_fee_rate == pytest.approx(0.05)


def test_pm_aomen_outrights():
    rows = by_name(parse_event_outrights(load("real_pm_aomen.json")[0]))
    assert len(rows) == 10
    assert rows["Carlos Alcaraz"].quote.bid == pytest.approx(0.57)
    assert all(r.taker_fee_rate == pytest.approx(0.05) for r in rows.values())


# ---------------------------------------------------------------- Polymarket CLOB

def test_clob_book_sorted_best_first():
    book = load("real_clob_book.json")
    assert book["asset_id"] == GEORGIA_YES
    bids, asks = parse_book(book)
    assert len(bids) == 102 and len(asks) == 65
    assert bids[0] == pytest.approx((0.399, 1233.0))
    assert asks[0] == pytest.approx((0.40, 1002.98))
    assert [p for p, _ in bids] == sorted((p for p, _ in bids), reverse=True)
    assert [p for p, _ in asks] == sorted(p for p, _ in asks)


def test_clob_depth_from_real_book():
    bids, asks = parse_book(load("real_clob_book.json"))
    shares, avg = fillable_shares(asks, 0.01)
    assert shares == pytest.approx(2522.98)
    assert avg == pytest.approx(0.40178, abs=1e-5)
    no_asks = no_asks_from_yes_bids(bids)
    assert no_asks[0] == pytest.approx((0.601, 1233.0))
    shares, avg = fillable_shares(no_asks, 0.01)
    assert shares == pytest.approx(2083.0)
    assert avg == pytest.approx(0.60239, abs=1e-5)


def test_clob_price_history():
    hist = parse_price_history(load("real_clob_history.json"))
    assert len(hist) == 30
    assert hist[0] == (1793664024, pytest.approx(0.2265))
    assert [t for t, _ in hist] == sorted(t for t, _ in hist)


# ---------------------------------------------------------------- Kalshi

def test_kalshi_ncaaf_outrights_dollar_prices():
    rows = by_name(parse_outrights(load("real_kalshi_ncaaf.json")["markets"], "CFP"))
    assert len(rows) == 15
    g = rows["Georgia"]
    assert g.venue is Venue.KALSHI
    assert (g.quote.bid, g.quote.ask) == pytest.approx((0.40, 0.41))
    assert g.market_id == "KXNCAAF-27-UGA"
    assert g.url == "https://kalshi.com/markets/kxncaaf"
    assert {"Miami (FL)", "Texas", "Texas Tech"} <= set(rows)


def test_kalshi_nbacup_outrights():
    rows = by_name(parse_outrights(load("real_kalshi_nbacup.json")["markets"], "NBA Cup"))
    assert len(rows) == 8
    assert rows["San Antonio"].quote.bid == pytest.approx(0.32)


def test_kalshi_group_matches_ncaafgame():
    groups = group_matches(load("real_kalshi_ncaafgame.json")["markets"])
    assert len(groups) == 20
    for a, b in groups:
        assert a.event_id == b.event_id
        assert a.opponent == b.participant and b.opponent == a.participant
    first = groups[0]
    assert first[0].participant == "New Mexico" and first[0].opponent == "North Dakota St."
    assert first[0].starts_at == datetime(2026, 12, 5, 5, 0, tzinfo=UTC)
    assert first[0].quote.bid == pytest.approx(0.71)


def test_kalshi_group_matches_nbagame():
    groups = group_matches(load("real_kalshi_nbagame.json")["markets"])
    assert len(groups) == 4
    lac = next(m for pair in groups for m in pair if m.participant == "Los Angeles C")
    assert lac.opponent == "Minnesota" and lac.market_id == "KXNBAGAME-26DEC06LACMIN-LAC"


def test_kalshi_orderbook_fp():
    yes_bids, yes_asks = parse_orderbook(load("real_kalshi_orderbook.json"))
    assert yes_bids[0] == pytest.approx((0.40, 222820.94))
    assert yes_asks[0] == pytest.approx((0.41, 200410.09))
    assert [p for p, _ in yes_bids] == sorted((p for p, _ in yes_bids), reverse=True)
    assert [p for p, _ in yes_asks] == sorted(p for p, _ in yes_asks)


def test_kalshi_orderbook_legacy_cents():
    yes_bids, yes_asks = parse_orderbook({"orderbook": {"yes": [[38, 10], [40, 5]], "no": [[58, 7]]}})
    assert yes_bids == [(0.40, 5.0), (0.38, 10.0)]
    assert yes_asks == [(0.42, 7.0)]


def test_kalshi_candles():
    candles = parse_candles(load("real_kalshi_candles.json"))
    assert len(candles) == 10
    assert candles[-1] == {"ts": 1796274000, "bid": pytest.approx(0.40), "ask": pytest.approx(0.41),
                           "price": pytest.approx(0.4096)}
    assert [c["ts"] for c in candles] == sorted(c["ts"] for c in candles)


# ---------------------------------------------------------------- depth (ROADMAP 1.5)

def test_max_no_budget_from_real_book():
    bids, _ = parse_book(load("real_clob_book.json"))
    no_asks = no_asks_from_yes_bids(bids)  # Georgia NO, derived from the YES book
    shares, avg = max_no_budget(no_asks)
    assert shares == pytest.approx(2083.0)  # NO asks 0.601..0.611
    assert avg == pytest.approx(0.60239, abs=1e-5)
    tight, _ = max_no_budget(no_asks, slippage=0.0)
    assert tight == pytest.approx(1233.0)  # best level only
    assert max_no_budget([]) == (0.0, 0.0)


def test_kalshi_yes_ask_depth_real_orderbook():
    _, yes_asks = parse_orderbook(load("real_kalshi_orderbook.json"))
    shares, avg = yes_ask_depth(yes_asks)  # asks 0.41 and 0.42 within 1c
    assert shares == pytest.approx(200410.09 + 326561.87)
    assert 0.41 < avg < 0.42
    assert yes_ask_depth(yes_asks, slippage=0.0)[0] == pytest.approx(200410.09)
