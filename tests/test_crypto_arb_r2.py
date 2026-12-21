"""R2: Kalshi "above X at T" digital vs an option vertical spread with the same expiry (display only)."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from crypto_arb import channel, r2, storage
from crypto_arb.alerts import format_opportunity
from crypto_arb.collectors import kalshi
from crypto_arb.export import render
from crypto_arb.models import SRC_CF_TRIMMED, TOUCH_UP, Contract, Level, OptionQuote

NOW = datetime(2026, 12, 15, 7, 10, tzinfo=UTC)
T = datetime(2026, 12, 15, 8, 0, tzinfo=UTC)


def digital(x=100000.0, yes_bid=0.97, yes_ask=0.98, close=T):
    return Contract(venue="kalshi", coin="BTC", kind=TOUCH_UP, level=x, window_start=NOW, window_end=close,
                    source=SRC_CF_TRIMMED, market_id="KXBTCD-26DEC1503-T99999.99", title="BTC above",
                    url="https://kalshi.com/markets/kxbtcd",
                    yes_bid=yes_bid, yes_ask=yes_ask, family="digital")


def opt(strike, ask, bid, kind="call", *, expiry=T, venue="deribit"):
    return OptionQuote(venue=venue, coin="BTC", instrument=f"BTC-15DEC26-{strike:g}-{kind[0].upper()}",
                       opt_type=kind, strike=strike, expiry=expiry, bid=bid, ask=ask, bid_size=None,
                       ask_size=None, mark_iv=0.5, index=100000.0, min_qty=0.1, qty_step=0.1,
                       settlement="linear", fee_rate=0.0003, fee_cap=0.125)


LO, HI = opt(90000, 10100, 10000), opt(98000, 2700, 2600)


def test_pairs_only_same_expiry_and_strikes_inside_the_buffer():
    near = opt(99500, 900, 850)                       # above X·(1 - 1 %) = 99,000: basis risk, excluded
    late = opt(95000, 5100, 5000, expiry=T + timedelta(days=1))
    ps = r2.pairs(digital(), [LO, HI, near, late], buffer=0.01)
    assert [(p.side, p.long.strike, p.short.strike) for p in ps] == [("NO", 90000, 98000)]
    # edge per $1 of payout: 1 - NO .03 - (10100 - 2600) / 8000 = 0.0325
    assert ps[0].edge == pytest.approx(0.0325)


def test_put_spread_side_with_yes():
    k1, k2 = opt(102000, 2100, 2000, "put"), opt(110000, 10100, 10000, "put")
    ps = r2.pairs(digital(yes_bid=None, yes_ask=0.03), [k1, k2], buffer=0.01)
    assert [(p.side, p.long.strike, p.short.strike) for p in ps] == [("YES", 110000, 102000)]
    assert ps[0].edge == pytest.approx(1 - 0.03 - (10100 - 2000) / 8000)


def test_price_hand_calc():
    """q = min(long ask 2, short bid 1.5, bet depth 15000 / 8000) = 1.5 coins; n = 1.5·8000 = 12000 NO.
    NO: 5000 x .03 + 7000 x .04 = $430, Kalshi fee ceil(.07·12000·.035833·.964167) = $29.03.
    Spread 1.5 x (10100 - 2600) = $11,250, fees 1.5 x min(.0003·100000, ...) x 2 legs = $90.
    Guaranteed = 12000 - 430 - 29.03 - 11250 - 90 = $200.97 whether BTC ends above or below X."""
    p = r2.pairs(digital(), [LO, HI], 0.01)[0]
    o = r2.price(digital(), p, [Level(0.03, 5000), Level(0.04, 10000)], [Level(10100, 2)], [Level(2600, 1.5)],
                 NOW)
    assert o.option_qty == pytest.approx(1.5) and o.n_contracts == 12000
    assert o.cost_bet == pytest.approx(430) and o.fee_bet == pytest.approx(29.03)
    assert o.cost_option == pytest.approx(11250) and o.fee_option == pytest.approx(90)
    assert o.min_profit == pytest.approx(200.97)
    assert o.profit_touched == o.profit_not_touched
    assert [lg.side for lg in o.legs] == ["buy", "buy", "sell"] and o.short_option is HI
    assert o.strategy == "digital_spread" and "/" in o.key
    # payoff check at settlement: above X the spread pays q·(K2 - K1) = 12000 = n
    assert o.option_qty * (HI.strike - LO.strike) >= o.n_contracts


def test_price_needs_the_minimum_lot_and_both_books():
    p = r2.pairs(digital(), [LO, HI], 0.01)[0]
    assert r2.price(digital(), p, [Level(0.03, 500)], [Level(10100, 2)], [Level(2600, 1.5)], NOW) is None
    assert r2.price(digital(), p, [Level(0.03, 5000)], [Level(10100, 2)], [], NOW) is None


class V:
    def __init__(self):
        self.calls = 0

    def book(self, c):
        return [Level(0.03, 5000), Level(0.04, 10000)], [Level(0.98, 100)]

    def opt_book(self, o):
        self.calls += 1
        return {90000: ([Level(10100, 2)], []), 98000: ([], [Level(2600, 1.5)])}[o.strike]


def test_scan_coin_uses_real_books():
    v = V()
    out = r2.scan_coin([digital()], [LO, HI], v, 0.01, NOW)
    assert len(out) == 1 and out[0].min_profit == pytest.approx(200.97) and v.calls == 2


class Http:
    def __init__(self, doc):
        self.doc, self.params = doc, None

    def get(self, url, params=None):
        self.params = params
        return self.doc


def test_kalshi_discover_digital_keeps_exact_close_only():
    m = {"ticker": "KXBTCD-26DEC1503-T99999.99", "strike_type": "greater", "floor_strike": 99999.99,
         "close_time": "2026-12-15T08:00:00Z", "open_time": "2026-12-15T07:00:00Z", "status": "active",
         "yes_bid_dollars": "0.9700", "yes_ask_dollars": "0.9800", "title": "BTC above"}
    other = dict(m, ticker="X2", close_time="2026-12-15T09:00:00Z")
    h = Http({"markets": [m, other]})
    cs = kalshi.discover_digital(h, "BTC", T)
    assert [c.market_id for c in cs] == [m["ticker"]] and cs[0].family == "digital"
    assert cs[0].level == pytest.approx(99999.99) and cs[0].yes_bid == pytest.approx(0.97)
    assert h.params["series_ticker"] == "KXBTCD"
    assert h.params["max_close_ts"] - h.params["min_close_ts"] == 120


def test_same_time_tolerance():
    assert r2.same_time(digital(), LO)
    assert not r2.same_time(digital(close=T + timedelta(minutes=5)), LO)
    assert replace(LO, expiry=T + timedelta(seconds=30)).expiry > T


def test_digital_deal_on_page_and_in_channel(tmp_path):
    o = r2.scan_coin([digital()], [LO, HI], V(), 0.01, NOW)[0]
    db = storage.connect(tmp_path / "a.db")
    res = SimpleNamespace(started=NOW, opportunities=[], cross=[], digital=[o], rejected=[], stats={},
                          health={}, spots={})
    storage.save_run(db, res)
    html = render(db)
    assert "Ставка проти спреду" in html
    assert "Продати <b>call</b> <a href='https://www.deribit.com/options/BTC/BTC-15DEC26-98000-C'" in html
    assert "+$200.97" in html
    assert o in channel.openable(res) and "BTC вище 100,000" in channel.one_line(o)
    assert "🎯 Ставка проти спреду" in channel.digest([o], NOW)[0]
    text = format_opportunity(o)
    assert "<b>+$200.97</b> гарантовано · за 1 год" in text and "вручну" in text
    assert "продай call <a href=\"https://www.deribit.com/options/BTC/BTC-15DEC26-98000-C\">" in text
    assert "маржі" in text


def test_kalshi_markets_follows_the_cursor():
    """A page is at most 200 markets: a daily event with more strikes must not lose the rest silently."""
    pages = {None: {"markets": [{"ticker": "a"}], "cursor": "c1"},
             "c1": {"markets": [{"ticker": "b"}], "cursor": ""}}

    class Paged:
        calls: list = []

        def get(self, url, params=None):
            self.calls.append(params)
            return pages[params.get("cursor")]

    h = Paged()
    assert [m["ticker"] for m in kalshi.markets(h, series_ticker="KXBTCD")] == ["a", "b"]
    assert len(h.calls) == 2 and h.calls[1]["cursor"] == "c1" and h.calls[0]["limit"] == 200
