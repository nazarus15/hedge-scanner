"""crypto_arb: math control numbers, collectors on live-captured fixtures, engine, cross, storage, paper."""

import json
import math
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

from crypto_arb import channel, export, fees, fill, gapwatch, nav, pricing, sim, storage
from crypto_arb.alerts import dispatch, format_opportunity, limit_only, should_alert, warnings
from crypto_arb.collectors import binance, bybit, deribit, kalshi, okx, polymarket
from crypto_arb.config import Config, Filters, load
from crypto_arb.cross import pairs, price_cross
from crypto_arb.engine import (
    candidates,
    contract_ok,
    is_long,
    limit_price,
    max_gap_days,
    net_cover_of,
    option_matches,
    option_sane,
    passes,
    pick_execution,
    price_pair,
    scan,
    sync_contract,
    sync_option,
    top_edge,
    touch_exit_value,
    vol_gap,
)
from crypto_arb.execution import PaperExecutor, plan_of
from crypto_arb.export import _book, render, suspicious
from crypto_arb.ladder import easier
from crypto_arb.models import (
    SRC_BINANCE_1M,
    SRC_CF_TRIMMED,
    TOUCH_DOWN,
    TOUCH_UP,
    Contract,
    Level,
    OptionQuote,
    safe_cross,
)
from crypto_arb.pricing import bs_price, touch_prob
from crypto_arb.simcfg import Settings

FX = Path(__file__).parent / "fixtures" / "arb"
NOW = datetime(2026, 12, 14, 12, 0, tzinfo=UTC)


def fx(name):
    return json.loads((FX / name).read_text(encoding="utf-8"))


# ---------- math control numbers (spec §1) ----------

def test_control_example_q_star_and_equal_branches():
    """N 10145, NO .87, bet fee $80, put 65k at $900 + $25 fee, H 55k: Q* = 1.0145, A = B = +$300.80."""
    cov = pricing.cover("put", 65000, 55000)
    assert cov == 10000
    q = 10145 / cov
    assert q == pytest.approx(1.0145)
    a, b = pricing.branches(10145, 10145 * 0.87, 80, q, q * 900, 25, cov, 0.0, 0.0)
    # capital = 8826.15 + 80 + 913.05 + 25 = 9844.20
    assert a == pytest.approx(300.80, abs=0.005)
    assert b == pytest.approx(a)
    assert pricing.recovery_level("put", 65000, q, 9844.20) == pytest.approx(55296.5, abs=0.1)


@pytest.mark.parametrize(("strike", "bound"), [(60000, 650), (65000, 1300), (70000, 1950)])
def test_premium_bounds_for_yes_013(strike, bound):
    """YES .13, H 55k: the hedge exists iff premium/cover < .13 -> K 60k < $650, 65k < $1300, 70k < $1950."""
    cov = pricing.cover("put", strike, 55000)
    assert cov * 0.13 == pytest.approx(bound)


def test_cover_wrong_side_is_zero():
    assert pricing.cover("put", 50000, 55000) == 0
    assert pricing.cover("call", 60000, 55000) == 0
    assert pricing.cover("call", 50000, 55000) == 5000


def test_kalshi_fee_rounds_up_to_cent():
    assert fees.kalshi_fee(100, 0.5) == 1.75            # 0.07*100*.25 = 1.75 exactly
    assert fees.kalshi_fee(1, 0.97) == 0.01             # 0.002037 -> 1 cent
    assert fees.kalshi_fee(10, 0.9) == 0.07             # 0.063 -> 7 cents


def test_option_fee_cap():
    # 0.0003 * 50000 = $15 per coin, but capped at 12.5 % of a $40 option = $5
    assert fees.option_fee(40, 50000, 2, 0.0003, 0.125) == pytest.approx(10.0)
    assert fees.option_fee(1000, 50000, 2, 0.0003, 0.125) == pytest.approx(30.0)


def test_touch_prob_and_implied_vol_roundtrip():
    p = pricing.touch_prob(50000, 45000, 30 / 365, 0.6)
    assert 0 < p < 1
    v = pricing.implied_touch_vol(p, 50000, 45000, 30 / 365)
    assert v == pytest.approx(0.6, rel=1e-6)
    assert pricing.touch_prob(50000, 45000, 0, 0.6) == 0


def test_walk_books_stops_at_zero_edge_and_capital():
    no = [(0.87, 1000.0), (0.95, 1000.0)]
    opt = [(900.0, 0.5), (1100.0, 5.0)]
    w = pricing.walk_books(no, opt, 10000.0, lambda p: 0.0, lambda p: 0.0, 1e9)
    # first pair: edge .13 - .09 > 0, 1000 NO / 0.1 opt; then NO .87 vs opt 1100: .13 - .11 > 0 -> NO lvl 1
    # then NO .95 vs 1100: .05 - .11 < 0 -> stop
    assert w.n == pytest.approx(1000.0)
    assert w.q == pytest.approx(0.1)
    capped = pricing.walk_books(no, opt, 10000.0, lambda p: 0.0, lambda p: 0.0, 500.0)
    assert capped.cost_bet + capped.cost_opt == pytest.approx(500.0)


def test_round_qty():
    assert pricing.round_qty(1.2345, 0.1, 0.1) == pytest.approx(1.2)
    assert pricing.round_qty(0.05, 0.1, 0.1) == 0.0


# ---------- collectors on live fixtures ----------

def test_polymarket_parse_event_skips_closed_and_reads_fee():
    ev = fx("pm_event.json")[0]
    cs = polymarket.parse_event(ev, "ETH", "yearly")
    assert cs, "at least one open level"
    assert all(c.source == SRC_BINANCE_1M and c.no_token for c in cs)
    assert all(c.fee_rate == pytest.approx(0.01) for c in cs)
    closed = {float(m["groupItemTitle"].split()[-1].replace(",", "")) for m in ev["markets"] if m["closed"]}
    assert not closed & {c.level for c in cs}


def test_polymarket_family_and_level():
    assert polymarket.family_of("what-price-will-bitcoin-hit-on-december-15-2026", "bitcoin") == "daily"
    assert polymarket.family_of("what-price-will-bitcoin-hit-december-14-20-2026", "bitcoin") == "weekly"
    assert polymarket.family_of("what-price-will-bitcoin-hit-in-december-2026", "bitcoin") == "monthly"
    assert polymarket.family_of("what-price-will-bitcoin-hit-before-2027", "bitcoin") == "yearly"
    assert polymarket.family_of("bitcoin-above-on-december-15", "bitcoin") is None
    assert polymarket.parse_level("↓ 40,000") == (TOUCH_DOWN, 40000.0)
    assert polymarket.parse_level("↑ 0.45") == (TOUCH_UP, 0.45)


def test_polymarket_book_sides():
    b = fx("pm_book.json")
    no = polymarket.parse_book_asks(b)
    yes = polymarket.parse_book_yes_asks(b)
    assert no == sorted(no, key=lambda x: x.price)
    assert yes and all(0 < x.price < 1 for x in yes)
    # complementary book: best YES ask + best NO ask >= 1 (no free money inside one book)
    assert yes[0].price + no[0].price >= 1 - 1e-9


def test_kalshi_parse_markets_and_book():
    cs = [kalshi.parse_market(m, "ETH", "KXETHMINMON") for m in fx("kalshi_markets.json")["markets"]]
    cs = [c for c in cs if c]
    assert cs and all(c.kind == TOUCH_DOWN and c.source == SRC_CF_TRIMMED for c in cs)
    assert all(c.family == "monthly" for c in cs)
    d = fx("kalshi_book.json")
    no = kalshi.parse_book_no_asks(d)
    yes = kalshi.parse_book_yes_asks(d)
    assert no[0].price == pytest.approx(0.97)     # best YES bid .03 -> NO ask .97
    assert yes[0].price == pytest.approx(0.05)    # best NO bid .95 -> YES ask .05


def test_kalshi_status():
    assert kalshi.parse_status({"status": "settled", "result": "no"}) == \
        {"closed": True, "yes_won": False, "yes_bid": None}
    assert kalshi.parse_status({"status": "active", "yes_bid_dollars": "0.2"})["closed"] is False


def test_deribit_parse_converts_inverse_to_usd():
    qs = deribit.parse("ETH", "ETH", fx("deribit_instruments.json"), fx("deribit_summary.json"))
    assert qs
    q = next(x for x in qs if x.ask)
    s = next(s for s in fx("deribit_summary.json") if s["instrument_name"] == q.instrument)
    assert q.settlement == "inverse"
    assert q.ask == pytest.approx(s["ask_price"] * s["estimated_delivery_price"])
    assert q.min_qty > 0 and q.fee_rate == pytest.approx(0.0003)


def test_okx_parse_units():
    idx = float(fx("okx_index.json")[0]["idxPx"])
    qs = okx.parse("ETH", fx("okx_instruments.json"), fx("okx_tickers.json"), fx("okx_summary.json"), idx)
    assert qs
    q = next(x for x in qs if x.ask)
    i = next(i for i in fx("okx_instruments.json") if i["instId"] == q.instrument)
    unit = float(i["ctVal"]) * float(i["ctMult"])
    assert q.contract_unit == pytest.approx(unit)
    assert q.min_qty == pytest.approx(float(i["minSz"]) * unit)
    t = next(t for t in fx("okx_tickers.json") if t["instId"] == q.instrument)
    assert q.ask == pytest.approx(float(t["askPx"]) * idx)


def test_bybit_parse_synthetic():
    """UNVERIFIED venue (geo-blocked from US): shape from the public docs."""
    inst = [{"symbol": "BTC-27DEC26-40000-P", "optionsType": "Put", "deliveryTime": "1798358400000",
             "lotSizeFilter": {"minOrderQty": "0.01", "qtyStep": "0.01"}}]
    tick = [{"symbol": "BTC-27DEC26-40000-P", "bid1Price": "300", "ask1Price": "320", "bid1Size": "1",
             "ask1Size": "2", "markIv": "0.55", "indexPrice": "46800"}]
    (q,) = bybit.parse("BTC", inst, tick)
    assert (q.opt_type, q.strike, q.ask, q.min_qty) == ("put", 40000.0, 320.0, 0.01)


def test_binance_parse_synthetic():
    info = {"optionSymbols": [{"symbol": "BTC-261227-40000-P", "underlying": "BTCUSDT", "side": "PUT",
                               "strikePrice": "40000", "expiryDate": 1798358400000, "unit": 1,
                               "minQty": "0.01"}]}
    tick = [{"symbol": "BTC-261227-40000-P", "bidPrice": "300", "askPrice": "320"}]
    (q,) = binance.parse("BTC", "BTC", info, tick, [{"symbol": "BTC-261227-40000-P", "markIV": "0.5"}], 46800)
    assert (q.opt_type, q.ask, q.mark_iv) == ("put", 320.0, 0.5)


def test_binance_prices_are_per_coin():
    """Binance quotes an option per contract of `unit` coins (XRP 100): $0.22 a contract is $0.0022 a coin."""
    sym = {"symbol": "XRP-261218-0.8-C", "underlying": "XRPUSDT", "side": "CALL", "strikePrice": "0.8",
           "expiryDate": 1798358400000, "unit": 100, "minQty": "0.01",
           "filters": [{"filterType": "PRICE_FILTER", "tickSize": "0.01"}]}
    info = {"optionSymbols": [sym]}
    tick = [{"symbol": "XRP-261218-0.8-C", "bidPrice": "0.22", "askPrice": "0.30"}]
    (q,) = binance.parse("XRP", "XRP", info, tick, [], 0.745)
    got = (q.bid, q.ask, q.tick, q.contract_unit, q.min_qty)
    assert got == pytest.approx((0.0022, 0.003, 0.0001, 100, 1.0))


# ---------- engine ----------

def contract(venue="polymarket", kind=TOUCH_DOWN, level=55000.0, yes_bid=0.13, yes_ask=0.14, days=30, **kw):
    kw.setdefault("volume_24h_usd", 1e6)            # an actively traded market (limits can fill)
    return Contract(venue=venue, coin="BTC", kind=kind, level=level, window_start=NOW - timedelta(days=1),
                    window_end=NOW + timedelta(days=days), source=SRC_BINANCE_1M,
                    market_id=f"{venue}-{level}",
                    title=f"BTC {level}", url="https://x", yes_bid=yes_bid, yes_ask=yes_ask, no_token="tok",
                    family="monthly", **kw)


def option(strike=65000.0, ask=900.0, bid=850.0, days=31, opt_type="put", venue="deribit"):
    return OptionQuote(venue=venue, coin="BTC", instrument=f"BTC-{strike:g}-{opt_type[0].upper()}",
                       opt_type=opt_type, strike=strike, expiry=NOW + timedelta(days=days), bid=bid, ask=ask,
                       bid_size=None, ask_size=None, mark_iv=0.6, index=70000.0, min_qty=0.1, qty_step=0.1,
                       settlement="inverse", fee_rate=0.0003, fee_cap=0.125)


F0 = Filters(touch_exit_haircut=0.0, exit_iv_factor=0.0, max_capital_usd=1e9, min_capital_usd=0,
             min_profit_usd=0, min_apr=0)
FL = replace(F0, hedge_first=False)   # the old maker mode: both legs as limits (tests of the limit fill)


def test_price_pair_matches_hand_calc():
    c, o = contract(), option()
    opp, why = price_pair(c, o, [Level(0.87, 20000)], [Level(900.0, 50)], 60000.0, F0, NOW)
    assert why == "ok"
    # N = Q x what one option brings at the touch: 10000 (F0: no haircut) - sale fee 0.0003 x 55000 = 9983.5
    # (until 30.12.2026: x 10000, and the touched branch was short by the sale cost).
    # NO 20000 needs 2.0033 options, lots of 0.1 -> q = 2.0, n = 2.0 x 9983.5
    q, n = 2.0, 2.0 * 9983.5
    assert opp.option_qty == pytest.approx(q)
    assert opp.n_contracts == pytest.approx(n, abs=0.02)
    n = opp.n_contracts
    fee_bet = fees.polymarket_fee(n, 0.87, 0.0)             # fee_rate 0 in this contract
    fee_opt = fees.option_fee(900, 70000, q, 0.0003, 0.125)
    cap = n * 0.87 + fee_bet + q * 900 + fee_opt
    assert opp.capital == pytest.approx(cap)
    assert opp.profit_not_touched == pytest.approx(n - cap)
    sell = fees.option_fee(10000, 55000, q, 0.0003, 0.125)
    assert opp.profit_touched == pytest.approx(2.0 * 10000 - sell - cap)
    assert opp.uncovered_days == 0 and opp.uncovered_loss == 0
    assert [leg.outcome for leg in opp.legs] == ["NO", "put"]


def test_price_pair_uncovered_window_costs_expected_loss():
    c, o = contract(days=30), option(days=28)
    opp, _ = price_pair(c, o, [Level(0.87, 20000)], [Level(900.0, 50)], 60000.0, F0, NOW)
    assert opp.uncovered_days == pytest.approx(2.0)
    assert 0 < opp.uncovered_prob < 0.2
    assert opp.min_profit < min(opp.profit_not_touched, opp.profit_touched)
    assert any(e.trigger == "before_expiry" for e in opp.exits)


def test_candidates_filter_side_and_expiry():
    c = contract()
    good = option()
    wrong_side = option(strike=50000)                 # put below the barrier: no cover
    call = option(opt_type="call", strike=50000)
    too_early = option(days=20)                       # 10 days uncovered > max 3
    expensive = option(ask=2000, bid=1900)            # 2000/10000 = .2 > YES .13 -> no edge
    got = [o for _, o in candidates(c, [good, wrong_side, call, too_early, expensive], Filters())]
    assert got == [good]
    assert top_edge(c, good) == pytest.approx(0.13 - (900 + min(0.0003 * 70000, 0.125 * 900)) / 10000)


def test_contract_ok_rejects_spot_through_barrier():
    c = contract(level=55000)
    assert contract_ok(c, 55100, Filters(), NOW) == "spot at/through the barrier"
    assert contract_ok(c, 60000, Filters(), NOW) is None
    up = contract(kind=TOUCH_UP, level=70000)
    assert contract_ok(up, 69900, Filters(), NOW) == "spot at/through the barrier"


class FakeVenues:
    def __init__(self, contracts, options, books, opt_books, statuses=None):
        self.c, self.o, self.b, self.ob, self.st = contracts, options, books, opt_books, statuses or {}

    def contracts(self, coin, spec, health):
        health.setdefault("polymarket", {"ok": True, "n": len(self.c), "error": ""})
        return [c for c in self.c if c.coin == coin]

    def options(self, coin, spec, health):
        return [o for o in self.o if o.coin == coin]

    def spots(self, coins):
        return {"BTC": 60000.0}

    def book(self, c):
        return self.b[c.key]

    def opt_asks(self, o):
        return self.ob[o.key]

    def status(self, venue, market_id):
        return self.st[market_id]


def cfg(execution="taker", **kw):
    return Config(coins={"BTC": {}}, venues={}, filters=Filters(**kw), execution=execution)


def test_scan_end_to_end_with_fakes():
    c, o = contract(), option()
    v = FakeVenues([c], [o], {c.key: ([Level(0.87, 2000)], [])}, {o.key: [Level(900.0, 50)]})
    res = scan(cfg(), v, NOW)
    assert len(res.opportunities) == 1
    opp = res.opportunities[0]
    assert opp.min_profit > 5 and opp.apr > 0.10
    assert res.stats["pairs_priced"] == 1


def test_scan_rejects_below_thresholds():
    c, o = contract(yes_bid=0.10, yes_ask=0.11), option(ask=950, bid=900)
    v = FakeVenues([c], [o], {c.key: ([Level(0.90, 2000)], [])}, {o.key: [Level(950.0, 50)]})
    res = scan(cfg(min_apr=5.0), v, NOW)
    assert not res.opportunities and res.rejected


# ---------- cross venue ----------

def test_cross_pairs_and_pricing_safe_direction():
    pm = contract(venue="polymarket", yes_bid=0.04, yes_ask=0.05)
    ks = contract(venue="kalshi", yes_bid=0.08, yes_ask=0.09)
    assert pairs([pm, ks]) == [(pm, ks)]
    c = Config(coins={}, venues={}, filters=Filters(max_capital_usd=1e9))
    opp = price_cross(pm, ks, [Level(0.05, 1000)], [Level(0.92, 1000)], c, NOW)
    fee_k = fees.kalshi_fee(1000, 0.92)
    assert opp.min_profit == pytest.approx(1000 - 50 - 920 - fee_k)
    assert "безпечний" in opp.notes[0]
    risky = price_cross(ks, pm, [Level(0.05, 1000)], [Level(0.92, 1000)], c, NOW)
    assert "РИЗИК" in risky.notes[0]
    assert should_alert(opp, Config(coins={}, venues={}, alert_min_apr=0, alert_min_profit=0))
    assert not should_alert(risky, Config(coins={}, venues={}, alert_min_apr=0, alert_min_profit=0))
    # YES on Polymarket closing an hour before the Kalshi NO: a touch in that hour loses both legs
    early = price_cross(replace(pm, window_end=ks.window_end - timedelta(hours=1)), ks, [Level(0.05, 1000)],
                        [Level(0.92, 1000)], c, NOW)
    assert "раніше" in early.notes[0]
    assert not should_alert(early, Config(coins={}, venues={}, alert_min_apr=0, alert_min_profit=0))
    assert safe_cross(pm, ks) and not safe_cross(ks, pm) and not safe_cross(early.contract, ks)
    assert safe_cross({"venue": "polymarket", "window_end": "2027-01-02T00:00:00+00:00"},
                      {"venue": "kalshi", "window_end": "2027-01-01T23:00:00+00:00"})


def test_cross_pairs_need_same_level_and_deadline():
    pm = contract(venue="polymarket")
    assert pairs([pm, contract(venue="kalshi", level=56000)]) == []
    assert pairs([pm, contract(venue="kalshi", days=40)]) == []


# ---------- storage, alerts, paper, export ----------

def _opp():
    c, o = contract(), option()
    opp, _ = price_pair(c, o, [Level(0.87, 2000)], [Level(900.0, 50)], 60000.0, F0, NOW)
    return opp


def test_alert_text_has_manual_line_and_dedup(tmp_path):
    db = storage.connect(tmp_path / "a.db")
    opp = _opp()
    text = format_opportunity(opp)
    assert "Рішення і виконання — вручну" in text and "H*" in text
    c = Config(coins={}, venues={}, alert_min_apr=0, alert_min_profit=0)
    sent = []
    assert dispatch(db, [opp], c, NOW, send=sent.append) == [opp]
    assert dispatch(db, [opp], c, NOW + timedelta(hours=1), send=sent.append) == []
    assert len(sent) == 1


def test_paper_open_monitor_touch_and_resolution(tmp_path):
    db = storage.connect(tmp_path / "a.db")
    opp = _opp()
    paper = PaperExecutor(db, capital=1000)
    pid = paper.open(opp, NOW)
    assert paper.open(opp, NOW) is None                  # one open position per opportunity
    plan = json.loads(storage.open_positions(db)[0]["plan"])
    assert plan["capital"] == pytest.approx(1000)
    assert plan["n"] / plan["q"] == pytest.approx(opp.n_contracts / opp.option_qty)

    class R:  # minimal scan result
        contracts, options, spots = [], [], {"BTC": 54000.0}

    # contract no longer listed -> status: YES won (touched); option not quoted -> intrinsic at spot
    v = FakeVenues([], [], {}, {}, {opp.contract.market_id: {"closed": True, "yes_won": True,
                                                             "yes_bid": None}})
    ev = paper.monitor(R, v, NOW + timedelta(days=1))
    assert ev and "ТОРКНУЛОСЬ" in ev[0]
    row = storage.all_positions(db)[0]
    assert row["id"] == pid and row["status"] == "touched"
    q = plan["q"]
    assert row["pnl"] == pytest.approx(q * 11000 - fees.option_fee(11000, 54000, q, 0.0003, 0.125) - 1000)


def test_paper_not_touched_pays_n(tmp_path):
    db = storage.connect(tmp_path / "a.db")
    opp = _opp()
    paper = PaperExecutor(db, capital=1000)
    paper.open(opp, NOW)
    plan = json.loads(storage.open_positions(db)[0]["plan"])

    class R:
        contracts, options, spots = [], [], {"BTC": 61000.0}

    v = FakeVenues([], [], {}, {}, {opp.contract.market_id: {"closed": True, "yes_won": False,
                                                             "yes_bid": None}})
    paper.monitor(R, v, NOW + timedelta(days=40))
    row = storage.all_positions(db)[0]
    assert row["status"] == "not_touched"
    # the put (K 65,000) expired before the deadline in the money at spot 61,000: settled to intrinsic
    assert row["pnl"] == pytest.approx(plan["n"] + plan["q"] * 4000 - 1000)


def test_paper_not_touched_sells_live_option_with_fee(tmp_path):
    """NO resolved while the option still lives: it is sold at its bid minus the sale fee, as at a touch."""
    db = storage.connect(tmp_path / "a.db")
    opp = _opp()
    paper = PaperExecutor(db, capital=1000)
    paper.open(opp, NOW)
    plan = json.loads(storage.open_positions(db)[0]["plan"])
    o = plan["option"]

    class R:
        contracts, options, spots = [], [option(ask=310, bid=300)], {"BTC": 70000.0}

    v = FakeVenues([], [], {}, {}, {opp.contract.market_id: {"closed": True, "yes_won": False,
                                                             "yes_bid": None}})
    paper.monitor(R, v, NOW + timedelta(days=5))
    row = storage.all_positions(db)[0]
    fee = fees.option_fee(300.0, 70000.0, plan["q"], o["fee_rate"], o["fee_cap"])
    assert fee > 0 and row["status"] == "not_touched"
    assert row["pnl"] == pytest.approx(plan["n"] + plan["q"] * 300.0 - fee - plan["capital"])


def test_plan_of_scales_legs():
    opp = _opp()
    p = plan_of(opp, opp.capital / 2)
    assert p["scale"] == pytest.approx(0.5)
    assert p["legs"][0]["qty"] == pytest.approx(opp.n_contracts / 2)


def test_save_run_and_render(tmp_path):
    db = storage.connect(tmp_path / "a.db")
    c, o = contract(), option()
    v = FakeVenues([c], [o], {c.key: ([Level(0.87, 2000)], [])}, {o.key: [Level(900.0, 50)]})
    res = scan(cfg(), v, NOW)
    storage.save_run(db, res)
    html = render(db)
    assert "Зворотний хедж" in html and "BTC-65000-P" in html and "вручну" in html
    storage.prune(db, now=NOW)            # the test's clock: with the real one, runs at NOW age out
    assert storage.last_run(db) is not None


def test_repo_config_loads():
    c = load(Path(__file__).parents[1] / "config" / "arb.yaml")
    assert {"BTC", "ETH", "SOL"} <= set(c.coins)
    assert c.filters.max_uncovered_days == 0 and c.filters.hedge_first   # 15.12 losses: no gap, hedge first


# ---------- all profitable levels: ladder, pooled options, page details ----------

def test_ladder_sums_to_walk_profit():
    c, o = contract(), option()
    opp, _ = price_pair(c, o, [Level(0.87, 1000), Level(0.88, 1000), Level(0.95, 1000)],
                        [Level(900.0, 0.1), Level(1000.0, 5)], 60000.0, F0, NOW)
    lad = opp.ladder
    assert len(lad) >= 2 and all(step[3] > 0 for step in lad)      # every step profitable
    assert lad[-1][4] == pytest.approx(sum(s[2] for s in lad))     # cumulative contracts
    assert lad[-1][5] == pytest.approx(sum(s[2] * s[3] for s in lad))


def test_walk_pool_takes_second_option_after_first_runs_out():
    no = [(0.87, 3000.0)]
    a = ("A", 10000.0, [(900.0, 0.1)], lambda p: 0.0)      # .09 per $ cover, room for 1000 NO
    b = ("B", 5000.0, [(500.0, 10.0)], lambda p: 0.0)      # .10 per $ cover
    w = pricing.walk_pool(no, [a, b], lambda p: 0.0, 1e9)
    assert w.q["A"] == pytest.approx(0.1) and w.q["B"] == pytest.approx(2000 / 5000)
    assert w.n == pytest.approx(3000)
    assert [s[1] for s in w.steps] == ["A", "B"]           # cheapest per $ of cover first
    # expensive option (.14 per $ > YES .13) is never taken
    c_ = ("C", 10000.0, [(1400.0, 10.0)], lambda p: 0.0)
    assert "C" not in pricing.walk_pool(no, [c_], lambda p: 0.0, 1e9).q


def test_scan_attaches_alternatives_and_combined():
    c = contract()
    o1, o2 = option(strike=65000, ask=900), option(strike=60000, ask=480, bid=450)
    v = FakeVenues([c], [o1, o2], {c.key: ([Level(0.87, 5000)], [])},
                   {o1.key: [Level(900.0, 0.2)], o2.key: [Level(480.0, 20)]})
    res = scan(cfg(), v, NOW)
    (best,) = res.opportunities
    assert len(best.alternatives) == 1
    cb = best.combined
    assert cb and len(cb["legs"]) == 2
    assert cb["n"] > best.n_contracts                      # deeper than the single best option
    assert cb["a"] == pytest.approx(cb["n"] - cb["capital"])


def test_page_has_expandable_details_with_books(tmp_path):
    db = storage.connect(tmp_path / "a.db")
    c = contract()
    o1, o2 = option(strike=65000, ask=900), option(strike=60000, ask=480, bid=450)
    v = FakeVenues([c], [o1, o2], {c.key: ([Level(0.87, 5000)], [Level(0.14, 300)])},
                   {o1.key: [Level(900.0, 0.2)], o2.key: [Level(480.0, 20)]})
    storage.save_run(db, scan(cfg(), v, NOW))
    html = render(db)
    # expandable rows: steps, copy button and books behind a click
    assert "tr class=det hidden" in html and "onclick='tg(this,event)'" in html and "Копіювати план" in html
    assert "продавці (ми купуємо)" in html and "покупці (вихід зі ставки)" in html
    assert "class='take'" in html or "class='part'" in html
    assert "Усі прибуткові рівні стакана" in html and "всіх опціонів разом" in html
    assert "0.860" in html                                 # NO bid = 1 - YES ask .14


# ---------- maker (limit order) execution ----------

def test_limit_price_improves_bid_without_crossing():
    assert limit_price(0.85, 0.87, 0.01) == pytest.approx(0.86)     # one tick above the bid
    assert limit_price(0.86, 0.87, 0.01) == pytest.approx(0.86)     # one-tick spread: join the bid
    assert limit_price(None, 0.87, 0.01) == pytest.approx(0.86)     # empty bid side: under the ask
    assert limit_price(850.0, 900.0, 0.0) == 850.0                   # unknown tick: join the bid
    assert limit_price(None, None, 0.01) is None


def test_maker_pricing_uses_limits_and_maker_fees():
    c = contract(venue="kalshi", yes_bid=0.13, yes_ask=0.15)          # NO bid .85, ask .87
    o = option(ask=900, bid=850)
    o.tick = 5.0
    opp, why = price_pair(c, o, [Level(0.87, 3000)], [Level(900.0, 0.2)], 60000.0, FL, NOW, "maker")
    assert why == "ok" and opp.execution == "maker"
    assert opp.legs[0].limit_price == pytest.approx(0.86)
    assert opp.cost_option / opp.option_qty == pytest.approx(855.0)
    # size = flow at the best asks: min(3000 NO, 0.2 coin x what it brings at the touch)
    n = math.floor(0.2 * net_cover_of(c, o, FL))
    assert opp.n_contracts == n and 1960 < n < 2000 and opp.option_qty == pytest.approx(0.2)
    assert opp.fee_bet == fees.kalshi_fee(n, 0.86, fees.KALSHI_MAKER_K)
    tk, _ = price_pair(c, o, [Level(0.87, 3000)], [Level(900.0, 0.2)], 60000.0, FL, NOW, "taker")
    assert opp.min_profit > tk.min_profit                              # limits are cheaper than market


def test_scan_maker_mode_attaches_taker_reference():
    c, o = contract(), option()
    v = FakeVenues([c], [o], {c.key: ([Level(0.87, 2000)], [])}, {o.key: [Level(900.0, 50)]})
    (opp,) = scan(cfg("maker", hedge_first=False), v, NOW).opportunities
    assert opp.execution == "maker" and opp.taker_ref and opp.taker_ref["min_profit"] < opp.min_profit


def test_paper_maker_fills_only_when_market_reaches_limit(tmp_path):
    db = storage.connect(tmp_path / "a.db")
    c, o = contract(yes_bid=0.13, yes_ask=0.15), option(ask=900, bid=850)
    opp, _ = price_pair(c, o, [Level(0.87, 3000)], [Level(900.0, 0.2)], 60000.0, F0, NOW, "maker")
    paper = PaperExecutor(db, capital=1000)
    pid = paper.open(opp, NOW)
    assert storage.all_positions(db)[0]["status"] == "pending"

    class R:
        contracts, options, spots = [c], [o], {"BTC": 60000.0}

    paper.monitor(R, FakeVenues([], [], {}, {}), NOW + timedelta(hours=1))   # asks .87 / 900: no fill
    assert storage.all_positions(db)[0]["status"] == "pending"
    c2 = contract(yes_bid=0.14, yes_ask=0.15)                                # NO ask .86 = our limit
    o2 = option(ask=850, bid=840)                                            # option ask = our limit

    class R2:
        contracts, options, spots = [c2], [o2], {"BTC": 60000.0}

    ev = paper.monitor(R2, FakeVenues([], [], {}, {}), NOW + timedelta(hours=2))
    row = storage.all_positions(db)[0]
    assert row["id"] == pid and row["status"] == "open" and "виконані" in ev[0]


def test_paper_maker_one_leg_then_market_at_once(tmp_path):
    """One limit filled -> the other leg is bought at market in the same scan (no unhedged waiting)."""
    db = storage.connect(tmp_path / "a.db")
    c, o = contract(yes_bid=0.13, yes_ask=0.15), option(ask=900, bid=850)
    opp, _ = price_pair(c, o, [Level(0.87, 3000)], [Level(900.0, 0.2)], 60000.0, FL, NOW, "maker")
    paper = PaperExecutor(db, capital=1000)
    paper.open(opp, NOW)
    plan0 = json.loads(storage.open_positions(db)[0]["plan"])

    class R:   # NO limit filled, option still at 900
        contracts, options, spots = [contract(yes_bid=0.14, yes_ask=0.15)], [o], {"BTC": 60000.0}

    ev = paper.monitor(R, FakeVenues([], [], {}, {}), NOW + timedelta(minutes=5))
    row = storage.all_positions(db)[0]
    plan = json.loads(row["plan"])
    extra = (900.0 - 850.0) * plan0["q"]
    assert row["status"] == "open" and "маркетом" in ev[0]
    assert plan["capital"] == pytest.approx(plan0["capital"] + extra)


def test_paper_one_leg_pair_too_dear_sells_back(tmp_path):
    """The pair at market would lock in a loss (#8, #12, #157, #173, #183 went from +$10..+$18 plans to
    -$11..-$43): the filled bet is sold back at its bid instead, the smaller loss, status 'unfilled'."""
    db = storage.connect(tmp_path / "a.db")
    c, o = contract(yes_bid=0.13, yes_ask=0.15), option(ask=900, bid=850)
    opp, _ = price_pair(c, o, [Level(0.87, 3000)], [Level(900.0, 0.2)], 60000.0, FL, NOW, "maker")
    paper = PaperExecutor(db, capital=1000)
    paper.open(opp, NOW)
    plan0 = json.loads(storage.open_positions(db)[0]["plan"])

    class R:   # NO limit filled (NO bid .85), the option now 3000: buying it would lose far more
        contracts, options, spots = [contract(yes_bid=0.14, yes_ask=0.15)], [option(ask=3000, bid=2900)], \
            {"BTC": 60000.0}

    ev = paper.monitor(R, FakeVenues([], [], {}, {}), NOW + timedelta(minutes=5))
    row = storage.all_positions(db)[0]
    bet = plan0["legs"][0]
    locked = min(plan0["profit_not_touched"], plan0["profit_touched"]) - (3000.0 - 850.0) * plan0["q"]
    assert row["status"] == "unfilled" and "продано" in ev[0]
    assert row["pnl"] > locked
    assert row["pnl"] <= plan0["n"] * 0.85 - bet["est_cost_usd"] - bet["est_fee_usd"] + 1e-9


def test_page_maker_shows_our_limit_in_bids(tmp_path):
    db = storage.connect(tmp_path / "a.db")
    c, o = contract(), option()
    v = FakeVenues([c], [o], {c.key: ([Level(0.87, 2000)], [Level(0.14, 300), Level(0.15, 500)])},
                   {o.key: [Level(900.0, 50)]})
    storage.save_run(db, scan(cfg("maker"), v, NOW))
    html = render(db)
    assert "лімітні ордери (maker)" in html and "◀ наш ліміт" in html and "Для порівняння, маркетом" in html


def test_book_shows_usd_volumes():
    html = _book("NO", [[0.87, 1000.0], [0.9, 500.0]], 1200.0, "{:.3f}", "{:,.2f}")
    assert "Обсяг $" in html and "$870" in html and "$1,320" in html     # 870 + 450 cumulative
    assert "200.00 · $180" in html and "угода бере $1,050" in html       # partial level: 200 x .90


def test_maker_uses_market_for_a_wide_leg():
    """Each leg: a limit where the book is narrow, else the best ask at market (with the taker fee)."""
    wide_bet = contract(yes_bid=0.20, yes_ask=0.30)                  # NO .70 / .80: bet at market
    nb, ob = [Level(0.80, 100)], [Level(900.0, 1)]
    opp, why = price_pair(wide_bet, option(), nb, ob, 60000.0, FL, NOW, "maker")
    assert opp and opp.leg_exec == {"bet": "market", "opt": "limit"}
    assert opp.cost_bet / opp.n_contracts == 0.80
    no_bid = option(bid=None)                                         # option without a bid: at market
    opp, _ = price_pair(contract(), no_bid, [Level(0.87, 100)], [Level(900.0, 1)], 60000.0, FL, NOW, "maker")
    assert opp.leg_exec == {"bet": "limit", "opt": "market"} and opp.cost_option / opp.option_qty == 900.0
    _, why = price_pair(wide_bet, no_bid, [Level(0.80, 100)], [Level(900.0, 1)], 60000.0, FL, NOW, "maker")
    assert why.startswith("no leg suits a limit")


def test_pick_execution_prefers_more_guaranteed_dollars():
    c, o = contract(), option()
    mk, _ = price_pair(c, o, [Level(0.87, 30)], [Level(900.0, 1)], 60000.0, F0, NOW, "maker")
    tk, _ = price_pair(c, o, [Level(0.87, 30), Level(0.871, 3000)], [Level(900.0, 1)], 60000.0, F0, NOW)
    f = Filters(min_profit_usd=0, min_apr=0, min_capital_usd=0)
    best = pick_execution(mk, tk, f)
    assert best is (tk if tk.min_profit > mk.min_profit else mk)
    assert pick_execution(None, tk, f) is tk and "маркетом" in tk.notes[0]


def test_option_below_min_lot_is_overhedged():
    o = option()
    o.min_qty, o.qty_step = 0.1, 0.1
    # 300 NO contracts need 300 / 10000 = 0.03 BTC of cover: bought at the 0.1 lot
    opp, why = price_pair(contract(), o, [Level(0.80, 300)], [Level(500.0, 5)], 60000.0, F0, NOW)
    assert opp and opp.option_qty == 0.1 and opp.n_contracts == 300
    assert any("перехедж" in n for n in opp.notes)


# ---------- long-dated bets (quarterly / half-year / year+) ----------

def test_polymarket_dated_family_and_level():
    assert polymarket.family_of("when-will-bitcoin-hit-100k", "bitcoin") == "dated"
    assert polymarket.family_of("when-will-the-bitcoin-halving-occur", "bitcoin") is None
    hi = 'any Binance 1 minute candle ... has a final "High" price equal to or greater than'
    lo = 'any Binance 1 minute candle ... has a final "Low" price equal to or less than'
    btc = polymarket.parse_dated_level("Will Bitcoin hit $100k by June 30, 2027?", hi)
    assert btc == (TOUCH_UP, 100000.0)
    assert polymarket.parse_dated_level("Will XRP hit $2 by March 31, 2027?", hi) == (TOUCH_UP, 2.0)
    dip = polymarket.parse_dated_level("Will ETH dip to $1,500 by June 30, 2027?", lo)
    assert dip == (TOUCH_DOWN, 1500.0)
    ev = {"slug": "when-will-bitcoin-hit-100k", "description": hi, "markets": [{
        "question": "Will Bitcoin hit $100k by June 30, 2027?", "groupItemTitle": "by June 30, 2027",
        "clobTokenIds": '["y", "n"]', "outcomes": '["Yes", "No"]', "startDate": "2026-08-20T17:50:40Z",
        "endDate": "2027-07-01T04:00:00Z", "bestBid": 0.09, "bestAsk": 0.10, "conditionId": "0x1"}]}
    (c,) = polymarket.parse_event(ev, "BTC", "dated")
    assert (c.kind, c.level, c.no_token, c.family) == (TOUCH_UP, 100000.0, "n", "dated")
    assert c.window_end == datetime(2027, 7, 1, 4, tzinfo=UTC)


def test_kalshi_dated_series_family():
    assert kalshi.family_of("KXBTCPRICE") == "dated" and kalshi.family_of("KXBTCHITBY") == "dated"


def test_long_bets_allow_quarterly_expiry_a_few_days_early():
    """full_cover_only off: a long bet may use an expiry up to 7 % of the time left before its deadline."""
    f = Filters(full_cover_only=False)
    half_year = contract(days=200)                       # deadline in 200 days
    early = option(days=200 - 8)                          # quarterly expiry 8 days before it
    assert max_gap_days(half_year, f, NOW) == pytest.approx(14.0)
    assert option_matches(half_year, early, f, NOW)
    month = contract(days=30)
    assert not option_matches(month, option(days=30 - 8), f, NOW)   # short bet: still 3 days at most


def test_full_cover_only_by_default():
    """25.12 (owner): by default only an option that lives to the bet's deadline hedges it (#188, #189 lost
    -$499 to touches after a shorter option had expired)."""
    assert Filters().full_cover_only
    f = Filters(tail_gap_days=0.0)      # the exception for the longest bets has its own test
    half_year = contract(days=200)
    assert not option_matches(half_year, option(days=200 - 8), f, NOW)           # 8 days early: out
    assert not option_matches(half_year, option(days=200 - 1 / 24), f, NOW)      # even an hour early
    assert option_matches(half_year, option(days=200), f, NOW)                   # same moment: in
    assert option_matches(half_year, option(days=210), f, NOW)                   # later: in


def test_long_bet_without_any_full_cover_may_end_a_day_after_its_option():
    """29.12 (owner): bets to 31.12.2027, whose longest option expires 21 h earlier, are shown with a mark."""
    f, bet = Filters(), contract(days=367)
    early, full = option(days=367 - 21 / 24), option(days=370)
    assert option_matches(bet, early, f, NOW)
    assert not option_matches(bet, option(days=367 - 1.1), f, NOW)                   # over a day: out
    assert not option_matches(contract(days=100), option(days=100 - 21 / 24), f, NOW)
    assert not option_matches(bet, early, replace(f, tail_gap_days=0.0), NOW)
    assert [o for _, o in candidates(bet, [early], f, now=NOW)] == [early]
    assert early not in [o for _, o in candidates(bet, [early, full], f, now=NOW)]   # full cover is listed
    opp, why = price_pair(bet, early, [Level(0.87, 2000)], [Level(900.0, 50)], 60000.0, f, NOW)
    assert why == "ok" and opp.uncovered_days == pytest.approx(21 / 24) and opp.uncovered_loss > 0
    assert "21 год без захисту" in channel.one_line(opp) and "21 год без захисту" in " ".join(warnings(opp))


def test_cross_maker_mixes_limit_and_market_legs():
    pm = contract(venue="polymarket", yes_bid=0.04, yes_ask=0.05)          # narrow: YES by limit
    ks = contract(venue="kalshi", yes_bid=0.12, yes_ask=0.20)              # NO .80 / .88: NO at market
    c = Config(coins={}, venues={}, filters=Filters(max_capital_usd=1e9), execution="maker")
    opp = price_cross(pm, ks, [Level(0.05, 1000)], [Level(0.88, 1000)], c, NOW, "maker")
    assert opp.leg_exec == {"bet": "limit", "opt": "market"}
    assert opp.legs[1].limit_price == 0.88 and opp.legs[0].limit_price == pytest.approx(0.04)


def test_pair_of_bets_never_counts_two_limit_fills():
    """29.12 (owner's screenshot): YES asks from .042 and NO asks from .970 (1.012: a loss) shown as +$5.77
    because both legs were priced as filled limits (.020 + .950)."""
    pm = contract(venue="polymarket", yes_bid=0.019, yes_ask=0.042)
    pm.tick = 0.001
    ks = contract(venue="kalshi", yes_bid=0.03, yes_ask=0.06)              # NO bid .94, ask .97
    c = Config(coins={}, venues={}, filters=Filters(), execution="maker")
    asks = [Level(0.042, 505)], [Level(0.97, 198)]
    assert price_cross(pm, ks, *asks, c, NOW, "taker") is None
    assert price_cross(pm, ks, *asks, c, NOW, "maker") is None             # not worth showing at all
    opp = price_cross(pm, ks, *asks, replace(c, cross_min_profit=0.0), NOW, "maker")
    # one limit, the other leg at its ask
    assert sorted(opp.leg_exec.values()) == ["limit", "market"]
    assert opp.min_profit < 3 and passes(opp, c.filters)               # too little to be shown
    assert limit_only(opp) and "⏳ лімітом" in channel.one_line(opp)
    assert any("лімітка" in w for w in warnings(opp))


def test_limit_fill_chance_levels():
    """Thresholds of fill.py: the gap to the seller counts relative to the cheaper side, then the volume."""
    assert fill.level(0.020, 0.042, 50_000) == "low"            # the 29.12 screenshot: the seller asks double
    assert fill.level(0.50, 0.52, 500) == "high"                # the same 2 cents at 0.50
    assert fill.level(0.98, 0.99, 500) == fill.level(0.01, 0.02 - 0.005, 500)      # NO .98 = YES .02
    assert fill.level(0.50, 0.52, 0) == "low" and fill.level(0.50, None, 500) == "low"      # nobody trades
    assert fill.level(0.10, 0.12, 50) == "mid" and fill.level(0.10, 0.14, 50) == "low"
    assert fill.level(0.10, 0.14, 5000) == "mid"
    c = contract(venue="kalshi", yes_bid=0.04, yes_ask=0.06)
    c.volume_24h_usd = 10.0                                     # Kalshi: 200 contracts x 0.05
    assert fill.of_limit(c, 0.95, 0.955) == "high"


def test_unlikely_limit_is_folded_on_the_page_and_not_posted(tmp_path):
    db = storage.connect(tmp_path / "a.db")
    good, low = _opp(), _opp()
    good.fill, low.fill = "high", "low"
    res = SimpleNamespace(started=datetime.now(UTC), stats={}, health={}, spots={}, opportunities=[low],
                          cross=[], rejected=[])
    assert channel.openable(res) == []
    assert channel.openable(SimpleNamespace(opportunities=[good], cross=[])) == [good]
    assert "шанс ліміту високий" in channel.one_line(good)
    storage.save_run(db, res)
    page = render(db)
    assert "Лімітка навряд чи виконається <span class=dim>1</span>" in page
    assert "Зараз немає хеджів" in page and nav.counts(db)["deals"] == 0


def test_long_bets_below_the_yearly_rate_are_kept_and_listed(tmp_path):
    f, o = Filters(), _opp()
    o.days = 367.0
    assert o.min_profit >= 5 and o.apr < f.min_apr_long and is_long(o, f)
    o.reject = passes(o, f)
    assert "5%" in o.reject
    rate = replace(f, min_apr_long=o.apr * 0.9)                 # 29.12: a lower minimum for 60+ days only
    assert passes(o, rate) is None
    short = replace(o, days=59.0, cost_bet=o.cost_bet * 20)     # the same dollars on 20 x the capital
    assert short.apr < 0.10 and "10%" in passes(short, replace(f, min_profit_frac=0.0, max_capital_usd=1e9))
    db = storage.connect(tmp_path / "a.db")
    storage.save_run(db, SimpleNamespace(started=datetime.now(UTC), stats={}, health={}, spots={},
                                         opportunities=[], cross=[], rejected=[o]))
    assert "Довгі ставки на 2027 рік" in render(db)
    o.days = 20.0
    assert not is_long(o, f)


def test_plan_line_names_units_total_and_worst_price():
    """29.12 (owner: "what does 440 x 0.32 mean"): coins, dollars, and the highest price the plan pays."""
    d = _opp().to_dict()
    d["option"]["settlement"] = "linear"
    d["legs"][1].update(limit_price=0.35, est_cost_usd=140.8)
    assert "= $141, середня ціна; лімітка не вище $0.35<" in export._cap(d, 1, 0.32, 2)
    assert "лімітка" not in export._cap(d, 1, 0.35, 2)                     # one level: nothing to add
    d["option"].update(settlement="inverse", index=48000.0)
    d["legs"][1]["limit_price"] = 0.017
    assert "не вище $816" in export._cap(d, 1, 800.0, 2)


def test_market_beats_a_limit_that_will_hardly_fill():
    f = Filters()
    mk, tk = _opp(), _opp()
    assert passes(tk, f) is None
    mk.execution, mk.profit_not_touched, mk.profit_touched = "maker", 900.0, 900.0
    mk.fill = "high"
    assert pick_execution(mk, tk, f) is mk
    mk.fill = "low"
    assert pick_execution(mk, tk, f) is tk


def test_pair_dropped_only_by_the_full_cover_rule_is_explained():
    """29.12: a signal from elsewhere (Kalshi NO .95 to 09.01 04:59, call expiring 08.01 08:00, "+$92 either
    way") was missing without a word. Now it is priced and listed. Sized for the haircut (30.12) it
    keeps a few dollars after the average loss of the gap, but a touch in the gap still takes it all."""
    now = datetime(2026, 12, 29, 11, 41, tzinfo=UTC)
    c = replace(contract(venue="kalshi", yes_bid=0.05, yes_ask=0.06), kind=TOUCH_UP, level=60000.0,
                window_end=datetime(2027, 1, 9, 4, 59, tzinfo=UTC))
    o = replace(option(strike=56000, ask=140.0, bid=130.0), opt_type="call", index=48253.0, mark_iv=0.58,
                expiry=datetime(2027, 1, 8, 8, tzinfo=UTC), settlement="linear", ask_size=5.0)
    f = Filters()
    assert not candidates(c, [o], f, now=now)
    ((e, got),) = gapwatch.find(c, [o], f, now)
    assert e > 0 and got is o
    assert gapwatch.find(c, [replace(o, expiry=datetime(2027, 1, 9, 8, tzinfo=UTC))], f, now) == []  # full
    assert gapwatch.find(c, [replace(o, expiry=datetime(2027, 1, 7, 8, tzinfo=UTC))], f, now) == []  # 45 h
    v = SimpleNamespace(book=lambda _c: ([Level(0.95, 12000)], [Level(0.06, 4000)]),
                        opt_asks=lambda _o: [Level(140.0, 2.6)])
    (row,) = gapwatch.price([(e, c, o, 48253.0)], v, f, now)
    assert min(row["quiet"], row["touched"]) > row["result"] and row["result"] < f.min_profit_usd
    assert row["prob"] > 0 and round(row["gap_h"]) == 21
    page = export._almost([row])
    assert "BTC ↑60,000" in page and "21 год" in page


def test_kalshi_which_first_market_is_a_no_only_touch():
    """29.12: "BTC $25,000 before $100,000 by Dec 31, 2027" pays NO also when neither level is reached, so its
    NO is at least a NO on "touch 25,000"; its YES is not "touch 25,000" (100,000 may come first)."""
    m = {"ticker": "KXBTC25VS100-BTC-27DEC31",
         "title": "Will BTC hit $25,000 before $100,000 by Dec 31, 2027?",
         "close_time": "2028-01-01T04:59:00Z", "open_time": "2026-12-04T01:00:00Z", "status": "active",
         "yes_bid_dollars": "0.3500", "yes_ask_dollars": "0.3600", "volume_24h_fp": "4996.16",
         "rules_primary": "If BTC reaches $25,000 before reaching $100,000 ... resolves to Yes.",
         "rules_secondary": "If neither threshold is reached by the deadline, the market resolves to No."}
    c = kalshi.parse_versus(m, "BTC", "KXBTC25VS100")
    assert (c.kind, c.level, c.no_only, round(c.no_ask, 2)) == (TOUCH_DOWN, 25000.0, True, 0.65)
    assert kalshi.parse_versus(dict(m, rules_secondary=""), "BTC", "KXBTC25VS100") is None
    up = kalshi.parse_versus(dict(m, title="Will SOL hit $90 before $45?"), "SOL", "KXSOL90VS45")
    assert (up.kind, up.level) == (TOUCH_UP, 90.0)
    names = [{"ticker": "KXBTC25VS100"}, {"ticker": "KXBTCD"}]
    assert kalshi.series_candidates(names, "BTC") == ["KXBTC25VS100"]
    # as the YES leg of a pair it is refused, as the NO leg it is fine
    pm = contract(venue="polymarket", yes_bid=0.29, yes_ask=0.30)
    cfg = Config(coins={}, venues={}, filters=Filters(), execution="taker")
    assert price_cross(c, pm, [Level(0.36, 500)], [Level(0.60, 500)], cfg, NOW) is None
    assert price_cross(pm, c, [Level(0.30, 500)], [Level(0.65, 500)], cfg, NOW) is not None


def test_quotes_synced_from_books_and_broken_quotes_rejected():
    c = contract(yes_bid=0.13, yes_ask=0.14)
    s = sync_contract(c, [Level(0.88, 100)], [Level(0.15, 50)])        # book moved: NO ask .88, YES ask .15
    assert (s.yes_bid, s.yes_ask, s.no_ask, s.no_bid) == (0.12, 0.15, 0.88, 0.85)
    assert sync_contract(c, [Level(0.87, 1)], [Level(0.14, 1)]) is c
    o = sync_option(option(ask=900, bid=850), [Level(840.0, 2)])        # ask fell under the stale bid
    assert (o.ask, o.ask_size, o.bid) == (840.0, 2, None)
    assert not option_sane(option(strike=75000, ask=900))       # put 75000 at index 70000: under 5000
    assert not option_sane(option(ask=800, bid=850))                     # crossed
    assert option_sane(option())


def test_deal_lifetime_carried_across_scans(tmp_path):
    db = storage.connect(tmp_path / "a.db")
    o = _opp()
    t0 = datetime.now(UTC) - timedelta(minutes=30)
    for i, present in enumerate([True, True, True, False, True]):
        res = SimpleNamespace(started=t0 + timedelta(minutes=5 * i), stats={}, health={}, spots={},
                              opportunities=[o] if present else [], cross=[], rejected=[])
        storage.save_run(db, res)
        if i == 2:
            assert o.since == storage.iso(t0)                     # unbroken since the first scan
            assert "тримається" in render(db)
    assert o.since == storage.iso(t0 + timedelta(minutes=20))     # a new streak after the gap
    lt = storage.lifetimes(db, 3)
    assert lt["n"] == 1 and lt["median_min"] == 10.0 and lt["single_share"] == 0
    assert "tag new" in render(db)                              # reappeared in the last scan: «нова»


def test_kalshi_series_autodiscovery_keeps_only_one_touch():
    series = [{"ticker": t} for t in ["KXBTCMAXMON", "KXBTCHIT95K", "KXBTCD", "KXBTCY", "KXETHABOVEBY",
                                      "KXBTCPRICE", "KXBTCVSETH"]]
    assert kalshi.series_candidates(series, "BTC") == ["KXBTCHIT95K", "KXBTCMAXMON", "KXBTCPRICE"]
    assert kalshi.one_touch_rules("If the BRTI is above $95,000 after issuance at Nov 9 and before Jan 1")
    assert kalshi.one_touch_rules("If the price of BTC ... is ever above $82500.00, then")
    assert not kalshi.one_touch_rules("If the simple average of the sixty seconds of BRTI before 5 PM EST is "
                                      "above 56249.99 at 5 PM EST on Dec 15, 2026")
    assert kalshi.family_of("KXBTCHIT95K") == "dated"


def test_touch_exit_uses_time_value_when_the_option_outlives_the_bet():
    f = Filters()
    c = contract()                                  # ↓55000 in 30 days
    long_put = option(days=120)                     # 90 days left after the deadline
    v, timed = touch_exit_value(c, long_put, 10000.0, f)
    assert timed and v > 10000.0 * 0.99
    assert v == pytest.approx(bs_price("put", 55000, 65000, 90 / 365, 0.6 * 0.7) * (1 - 50 / 900 / 2))
    v0, timed0 = touch_exit_value(c, option(days=30), 10000.0, f)   # expires at the deadline: intrinsic
    assert not timed0 and v0 == pytest.approx(9900.0)
    opp, _ = price_pair(c, long_put, [Level(0.87, 2000)], [Level(900.0, 50)], 70000.0, f, NOW)
    flat, _ = price_pair(c, long_put, [Level(0.87, 2000)], [Level(900.0, 50)], 70000.0,
                         Filters(exit_iv_factor=0), NOW)
    assert opp.profit_touched > flat.profit_touched and opp.profit_not_touched == flat.profit_not_touched


def test_paper_limit_stats_on_page(tmp_path):
    db = storage.connect(tmp_path / "a.db")
    c, o = contract(), option()
    mk, _ = price_pair(c, o, [Level(0.87, 2000)], [Level(900.0, 50)], 60000.0, F0, NOW, "maker")
    PaperExecutor(db).open(mk, NOW)
    storage.save_run(db, SimpleNamespace(started=NOW, stats={}, health={}, spots={}, opportunities=[],
                                         cross=[], rejected=[]))
    html = sim.page(db, NOW)                     # paper positions live on the simulation tab
    assert "Лімітні paper-ордери: 1" in html and "ще чекають 1" in html
    assert "Лімітні paper-ордери" not in render(db)


def test_deal_links_point_to_the_page_row(tmp_path):
    db = storage.connect(tmp_path / "a.db")
    o = _opp()
    storage.save_run(db, SimpleNamespace(started=NOW, stats={}, health={}, spots={}, opportunities=[o],
                                         cross=[], rejected=[]))
    assert o.anchor.startswith("d-") and f"id={o.anchor}" in render(db)
    assert f"#{o.anchor}" in format_opportunity(o)


def test_bet_limit_capped_by_24h_volume_else_market():
    o = option()
    thin = contract(volume_24h_usd=87.0)          # $87 a day: a limit at .86 catches <= 50.6 contracts
    opp, _ = price_pair(thin, o, [Level(0.87, 2000)], [Level(900.0, 50)], 70000.0, FL, NOW, "maker")
    assert opp.leg_exec["bet"] == "limit" and opp.n_contracts == pytest.approx(0.5 * 87 / 0.86, abs=0.01)
    dead = contract(volume_24h_usd=0.0)           # nothing traded: the bet is bought at the ask
    opp, _ = price_pair(dead, o, [Level(0.87, 2000)], [Level(900.0, 50)], 70000.0, FL, NOW, "maker")
    assert opp.leg_exec["bet"] == "market" and opp.cost_bet / opp.n_contracts == 0.87


def test_vol_gap_compares_bet_vol_with_option_iv():
    p = touch_prob(60000, 55000, 30 / 365, 0.9)                 # YES priced at 90 % vol
    c = contract(yes_bid=p - 0.005, yes_ask=p + 0.005)
    g = vol_gap(c, [option(strike=55000), option(strike=65000)], 60000.0, NOW)
    assert g["opt"].endswith("BTC-55000-P") and g["ratio"] == pytest.approx(0.9 / 0.6, rel=0.02)


def test_prune_slims_old_runs_but_keeps_lifetimes(tmp_path):
    db = storage.connect(tmp_path / "a.db")
    o = _opp()
    t0 = datetime.now(UTC) - timedelta(minutes=30)
    for i in range(4):
        storage.save_run(db, SimpleNamespace(started=t0 + timedelta(minutes=5 * i), stats={"vol_gaps": []},
                                             health={}, spots={}, opportunities=[o], cross=[], rejected=[]))
    before = storage.lifetimes(db, 3)
    storage.prune(db)
    sizes = [r[0] for r in db.execute("SELECT length(data) FROM opportunities ORDER BY run_id")]
    assert sizes[0] < 600 and sizes[1] < 600 and sizes[-1] > 600        # the last two runs keep the books
    assert "vol_gaps" not in db.execute("SELECT stats FROM runs ORDER BY id LIMIT 1").fetchone()[0]
    assert storage.lifetimes(db, 3) == before
    assert "Зворотний хедж" in render(db)


def test_contract_already_touched_is_skipped():
    """SOL ↓55 at NO .001 (14.12): the dip already happened, the touch branch (sell the put at H) is gone."""
    f = Filters()
    assert contract_ok(contract(yes_bid=0.999, yes_ask=1.0), 60000.0, f, NOW) is not None
    assert contract_ok(contract(yes_bid=0.5, yes_ask=0.51), 60000.0, f, NOW) is None


def test_suspicious_deal_flag():
    assert suspicious({"capital": 89.0, "days": 0.25, "min_profit": 139.97})      # SOL 55, 14.12
    assert not suspicious({"capital": 822.0, "days": 17.3, "min_profit": 7.49})
    assert not suspicious({"capital": 100.0, "days": 200, "min_profit": 40.0})    # long deals may earn more


def test_min_profit_relative_to_capital():
    o = _opp()
    frac = o.min_profit / o.capital + 0.01
    f = Filters(min_profit_usd=0, min_apr=0, min_capital_usd=0, min_profit_frac=frac)
    assert "капіталу" in passes(o, f)
    assert passes(o, Filters(min_profit_usd=0, min_apr=0, min_capital_usd=0)) is None


def test_page_main_tables_match_the_channel(tmp_path):
    """Risky-direction cross pairs (YES Kalshi) are not posted: the page keeps them out of the main table."""
    db = storage.connect(tmp_path / "a.db")
    pm, ks = contract(), contract(venue="kalshi")
    safe = SimpleNamespace(contract=pm)
    opp = _opp()
    risky = replace(opp, strategy="cross_venue", contract=ks, other_contract=pm, option=None)
    res = SimpleNamespace(started=NOW, opportunities=[], cross=[risky], rejected=[], stats={}, health={},
                          spots={})
    storage.save_run(db, res)
    html = render(db)
    assert "Між майданчиками <span class=n>0</span>" in html and "Ризиковий напрям між майданчиками" in html
    assert safe.contract.venue == "polymarket"


def test_page_enter_button_and_my_deals(tmp_path):
    from crypto_arb import manage  # noqa: PLC0415

    db = storage.connect(tmp_path / "a.db")
    c, o = contract(), option()
    v = FakeVenues([c], [o], {c.key: ([Level(0.87, 2000)], [])}, {o.key: [Level(900.0, 50)]})
    res = scan(cfg(), v, NOW)
    storage.save_run(db, res)
    deal = res.opportunities[0]
    html = render(db)
    assert f"trade.html#/d/{deal.anchor}" in html
    storage.cache_deals(db, [(deal.anchor, deal.key, plan_of(deal, deal.capital))], NOW)
    manage.enter(db, deal.anchor, NOW, cid="c1")
    storage.update_position(db, 1, mtm=1.25, now=NOW)
    storage.add_mark(db, 1, NOW, 0.5, 60000.0, 0.88, 900.0)
    storage.add_mark(db, 1, NOW, 1.25, 61000.0, 0.89, 905.0)
    html = render(db)                            # the deals tab does not list open positions
    assert "id=m-1" not in html and "sec-mine" not in html
    assert "<b class=cnt>1</b>" in html          # only the count on the "Мої угоди" tab


def test_page_shows_profit_for_the_term(tmp_path):
    from crypto_arb.export import roi  # noqa: PLC0415

    assert roi({"min_profit": 7.5, "capital": 300.0}) == pytest.approx(0.025)
    assert roi({"min_profit": 1.0, "capital": 0.0}) == 0.0
    db = storage.connect(tmp_path / "a.db")
    c, o = contract(), option()
    v = FakeVenues([c], [o], {c.key: ([Level(0.87, 2000)], [])}, {o.key: [Level(900.0, 50)]})
    res = scan(cfg(), v, NOW)
    storage.save_run(db, res)
    deal = res.opportunities[0]
    html = render(db)
    assert "За строк" in html and f"{deal.min_profit / deal.capital:.2%}" in html


def test_manual_position_gets_marks_and_private_events(tmp_path):
    db = storage.connect(tmp_path / "a.db")
    opp = _opp()
    paper = PaperExecutor(db, capital=1000)
    pid = paper.open_manual(plan_of(opp, 1000), opp.key, NOW, "42")

    class R:
        contracts, options, spots = [], [], {"BTC": 54000.0}

    v = FakeVenues([], [], {}, {}, {opp.contract.market_id: {"closed": True, "yes_won": True,
                                                             "yes_bid": None}})
    assert paper.monitor(R, v, NOW + timedelta(days=1)) == []     # not to the public alerts
    assert paper.manual[0][0] == "42" and "продавай опціон зараз" in paper.manual[0][1]
    marks = storage.get_marks(db, pid)
    assert len(marks) == 1 and marks[0]["spot"] == 54000.0
    assert marks[0]["mtm"] == pytest.approx(storage.get_position(db, pid)["pnl"])


def test_hedge_first_option_at_market_bet_waits_safely(tmp_path):
    """18 of 30 touched paper positions had the bet filled and the option not (-$4,717). Hedge first: the
    option is bought at market at once, only the bet rests as a limit; a touch before the bet fills pays the
    option, a bet that never fills ends with the option sold back (a small round-trip loss, never the bet)."""
    c, o = contract(yes_bid=0.13, yes_ask=0.15), option(ask=900, bid=850)
    opp, why = price_pair(c, o, [Level(0.87, 3000)], [Level(900.0, 0.2)], 60000.0, F0, NOW, "maker")
    assert why == "ok" and opp.leg_exec == {"bet": "limit", "opt": "market"}
    assert opp.cost_option / opp.option_qty == 900.0                    # the ask, not a limit
    db = storage.connect(tmp_path / "a.db")
    paper = PaperExecutor(db, capital=1000)
    paper.open(opp, NOW)
    plan = json.loads(storage.open_positions(db)[0]["plan"])
    assert plan["filled"] == {"bet": False, "opt": True}

    class Wait:     # NO ask .87 over the limit, 5 h later: keep waiting (the option protects)
        contracts, options, spots = [c], [o], {"BTC": 60000.0}

    assert paper.monitor(Wait, FakeVenues([], [], {}, {}), NOW + timedelta(hours=5)) == []
    assert storage.all_positions(db)[0]["status"] == "pending"

    class Touch:    # YES bid .99: touched, the bet never filled -> the option is sold at its bid
        contracts = [contract(yes_bid=0.99, yes_ask=1.0)]
        options, spots = [option(ask=5100, bid=5000)], {"BTC": 55000.0}

    ev = paper.monitor(Touch, FakeVenues([], [], {}, {}), NOW + timedelta(hours=6))
    row = storage.all_positions(db)[0]
    assert row["status"] == "unfilled" and row["pnl"] > 0 and "опціон" in ev[0]


def test_hedge_first_unfilled_bet_sells_the_option_after_a_day(tmp_path):
    c, o = contract(yes_bid=0.13, yes_ask=0.15), option(ask=900, bid=850)
    opp, _ = price_pair(c, o, [Level(0.87, 3000)], [Level(900.0, 0.2)], 60000.0, F0, NOW, "maker")
    db = storage.connect(tmp_path / "a.db")
    paper = PaperExecutor(db, capital=1000)
    paper.open(opp, NOW)

    class Gone:     # a day later the NO ask is .95: buying it now leaves no profit -> sell the option back
        contracts, options, spots = [contract(yes_bid=0.04, yes_ask=0.05)], [o], {"BTC": 60000.0}

    paper.monitor(Gone, FakeVenues([], [], {}, {}), NOW + timedelta(hours=25))
    row = storage.all_positions(db)[0]
    leg = json.loads(row["plan"])["legs"][1]
    assert row["status"] == "unfilled"
    assert -(leg["est_cost_usd"] + leg["est_fee_usd"]) < row["pnl"] < 0   # the spread, not the bet


def test_settlement_checks_follow_the_deadline_and_report_a_hang(tmp_path):
    """A market gone from the scan is asked about on a schedule after its deadline (every scan for an hour,
    every 15 min to 6 h, then hourly), and a position unsettled a day after the deadline is reported once."""
    db = storage.connect(tmp_path / "a.db")
    opp = _opp()
    paper = PaperExecutor(db, capital=1000)
    paper.open(opp, NOW)
    end = opp.contract.window_end
    calls = []

    class V(FakeVenues):
        def status(self, venue, market_id):
            calls.append(market_id)
            return {"closed": False, "yes_won": None, "yes_bid": None}

    class R:
        contracts, options, spots = [], [], {"BTC": 61000.0}

    v = V([], [], {}, {})
    for minutes in (10, 15, 20):                                   # first hour: every scan
        paper.monitor(R, v, end + timedelta(minutes=minutes))
    assert len(calls) == 3
    paper.monitor(R, v, end + timedelta(hours=2))                  # 2 h: due (last check 100 min ago)
    paper.monitor(R, v, end + timedelta(hours=2, minutes=5))       # 5 min later: not yet
    assert len(calls) == 4
    paper.monitor(R, v, end + timedelta(hours=30))                 # hourly
    ev = paper.monitor(R, v, end + timedelta(hours=30, minutes=5))
    assert len(calls) == 5 and ev and "дедлайн минув" in ev[0]
    assert paper.monitor(R, v, end + timedelta(hours=30, minutes=10)) == []   # reported once


def test_scanner_positions_keep_away_from_the_barrier_and_spread_out(tmp_path):
    """#200 was opened 1.5 % from the barrier; up to 5 simulations sat on one level (SOL ↓40). The scanner's
    own positions open >= 2 % away and at most 2 per coin / direction / level / deadline day."""
    from crypto_arb.execution import too_close  # noqa: PLC0415

    near = _opp()
    near.spot = near.contract.level * 1.015                     # down barrier, spot 1.5 % above it
    assert too_close(near) and not too_close(_opp())            # 60000 vs 55000: 9 % away
    db = storage.connect(tmp_path / "a.db")
    paper = PaperExecutor(db, capital=1000)
    assert paper.open(near, NOW) is None
    def other(strike):   # another option on the same bet level: another deal key
        opp, _ = price_pair(contract(), option(strike=strike), [Level(0.87, 2000)], [Level(900.0, 50)],
                            60000.0, F0, NOW)
        return opp

    ids = [paper.open(other(k), NOW) for k in (64000, 65000, 66000)]
    assert ids[0] and ids[1] and ids[2] is None
    deals = [other(k) for k in (63000, 64000, 65000)]
    assert len(sim.auto_open(db, deals, NOW, Settings())) == 2


def test_unfilled_position_renders_everywhere(tmp_path):
    """A hedge-first position whose bet never filled: counted in the results, no venue check expected."""
    from crypto_arb import audit, bot, trade, verify  # noqa: PLC0415

    c, o = contract(yes_bid=0.13, yes_ask=0.15), option(ask=900, bid=850)
    opp, _ = price_pair(c, o, [Level(0.87, 3000)], [Level(900.0, 0.2)], 60000.0, F0, NOW, "maker")
    db = storage.connect(tmp_path / "a.db")
    pid = sim.auto_open(db, [opp], NOW, Settings())[0]

    class Gone:
        contracts, options, spots = [contract(yes_bid=0.04, yes_ask=0.05)], [o], {"BTC": 60000.0}

    PaperExecutor(db).monitor(Gone, FakeVenues([], [], {}, {}), NOW + timedelta(hours=25))
    row = storage.get_position(db, pid)
    assert row["status"] == "unfilled"
    assert sim.summary(storage.sim_positions(db, 10))["closed"] == 1
    assert not verify.due(row, NOW + timedelta(days=2))
    assert "ставка не виконалась" in sim.page(db, NOW + timedelta(days=2))
    audit.report(row, json.loads(row["plan"]), [], None)
    trade.data(db, NOW + timedelta(days=2))
    bot.report_text(db, NOW + timedelta(days=2))


def test_kalshi_status_reads_cents_and_dollars():
    assert kalshi.parse_status({"status": "active", "yes_bid_dollars": "0.9900"})["yes_bid"] == 0.99
    assert kalshi.parse_status({"status": "active", "yes_bid": 99})["yes_bid"] == 0.99
    st = kalshi.parse_status({"status": "finalized", "result": "no"})
    assert st["closed"] and st["yes_won"] is False and st["yes_bid"] is None


def test_pending_market_gone_from_the_scan_is_not_a_touch(tmp_path):
    """#88, #91: a bet-only pending position whose market left the scan was booked as touched (-$248,
    -$121); the price never reached the level and the NO paid. Now the venue is asked."""
    c, o = contract(yes_bid=0.13, yes_ask=0.15), option(ask=900, bid=850)
    opp, _ = price_pair(c, o, [Level(0.87, 3000)], [Level(900.0, 0.2)], 60000.0, FL, NOW, "maker")
    db = storage.connect(tmp_path / "a.db")
    paper = PaperExecutor(db, capital=1000)
    pid = paper.open(opp, NOW)
    p = json.loads(storage.get_position(db, pid)["plan"])
    p["filled"] = {"bet": True, "opt": False}                    # the old two-limit mode: bet only
    storage.update_plan(db, pid, p)

    class Gone:
        contracts, options, spots = [], [o], {"BTC": 60000.0}

    open_ = FakeVenues([], [], {}, {}, {c.market_id: {"closed": False, "yes_won": None, "yes_bid": 0.1}})
    assert paper.monitor(Gone, open_, NOW + timedelta(hours=1)) == []
    assert storage.get_position(db, pid)["status"] == "pending"          # not settled: wait
    no = FakeVenues([], [], {}, {}, {c.market_id: {"closed": True, "yes_won": False, "yes_bid": None}})
    paper.monitor(Gone, no, NOW + timedelta(hours=2))
    row = storage.get_position(db, pid)
    bet = p["legs"][0]["est_cost_usd"] + p["legs"][0]["est_fee_usd"]
    assert row["status"] == "not_touched" and row["pnl"] == pytest.approx(p["n"] - bet)


def test_hedge_first_option_expired_while_market_gone_keeps_its_value(tmp_path):
    """The market left the scan, the option expired before the venue's answer: the option is valued at its
    intrinsic value at the first scan after expiry (#188, #189 got 0 for an option in the money)."""
    c, o = contract(yes_bid=0.13, yes_ask=0.15), option(ask=900, bid=850)
    opp, _ = price_pair(c, o, [Level(0.87, 3000)], [Level(900.0, 0.2)], 60000.0, F0, NOW, "maker")
    db = storage.connect(tmp_path / "a.db")
    paper = PaperExecutor(db, capital=1000)
    pid = paper.open(opp, NOW)
    plan = json.loads(storage.get_position(db, pid)["plan"])
    plan["option"]["expiry"] = storage.iso(NOW + timedelta(hours=1))
    storage.update_plan(db, pid, plan)

    class After:    # expired, the market gone, spot 54,000; the venue: touched
        contracts, options, spots = [], [], {"BTC": 54000.0}

    st = {plan["contract"]["market_id"]: {"closed": True, "yes_won": True, "yes_bid": None}}
    paper.monitor(After, FakeVenues([], [], {}, {}, st), NOW + timedelta(hours=2))
    row = storage.get_position(db, pid)
    p = json.loads(row["plan"])
    k = p["option"]["strike"]
    leg = p["legs"][1]
    assert p["opt_settled"] == pytest.approx(p["q"] * max(k - 54000.0, 0.0)) and p["opt_settled"] > 0
    assert row["status"] == "unfilled"
    assert row["pnl"] == pytest.approx(p["opt_settled"] - leg["est_cost_usd"] - leg["est_fee_usd"])


def test_expired_option_after_window_end_no_uncovered_alert_and_no_fee(tmp_path):
    """The bet's window has ended and it is only settling: an expired option is no 'uncovered window'.
    A touch booked after expiry counts the settled value with no sale fee."""
    c, o = contract(yes_bid=0.13, yes_ask=0.15), option(ask=900, bid=850)
    opp, _ = price_pair(c, o, [Level(0.87, 3000)], [Level(900.0, 0.2)], 60000.0, F0, NOW)
    db = storage.connect(tmp_path / "a.db")
    pid = PaperExecutor(db, capital=1000).open(opp, NOW)
    plan = json.loads(storage.get_position(db, pid)["plan"])
    plan["contract"]["window_end"] = storage.iso(NOW + timedelta(hours=1))
    plan["option"]["expiry"] = storage.iso(NOW + timedelta(hours=2))
    storage.update_plan(db, pid, plan)
    paper = PaperExecutor(db, capital=1000)

    class Settling:   # spot away from the barrier (no 'near' alert); the 65,000 put is still in the money
        contracts, options, spots = [c], [], {"BTC": 60000.0}

    assert paper.monitor(Settling, FakeVenues([], [], {}, {}), NOW + timedelta(hours=3)) == []
    assert "uncovered" not in storage.get_position(db, pid)["events"]

    class Touched:
        contracts, options, spots = [contract(yes_bid=0.99, yes_ask=1.0)], [], {"BTC": 54000.0}

    paper.monitor(Touched, FakeVenues([], [], {}, {}), NOW + timedelta(hours=4))
    row = storage.get_position(db, pid)
    p = json.loads(row["plan"])
    assert row["status"] == "touched" and p["opt_settled"] > 0
    assert row["pnl"] == pytest.approx(p["opt_settled"] - p["capital"])


def test_monitor_error_logged_once_while_it_repeats(tmp_path):
    db = storage.connect(tmp_path / "a.db")
    opp = _opp()
    paper = PaperExecutor(db, capital=1000)
    pid = paper.open(opp, NOW)

    class Down:
        contracts, options, spots = [], [], {"BTC": 60000.0}

    class Broken(FakeVenues):
        def status(self, venue, market_id):
            raise RuntimeError("gamma-api.polymarket.com: HTTP 403")

    for k in range(3):
        paper.monitor(Down, Broken([], [], {}, {}), NOW + timedelta(minutes=5 * (k + 1)))
    events = [e["event"] for e in json.loads(storage.get_position(db, pid)["events"])]
    assert sum("monitor error" in e for e in events) == 1


def test_sim_plan_totals_skip_non_arbitrage_worst_case():
    """28.12: YES + perpetual / mirror carry their worst case in min_profit (a loss by design); summed into
    "План" they turned the simulation's plan negative (-$3,703 closed) though every arbitrage plan was > 0."""
    from crypto_arb import sim  # noqa: PLC0415

    def row(i, strat, mp, st="early"):
        plan = {"strategy": strat, "min_profit": mp, "capital": 100.0, "coin": "BTC"}
        return {"id": i, "status": st, "plan": json.dumps(plan), "pnl": 5.0, "mtm": None, "verify": None}

    s = sim.summary([row(1, "reverse_hedge", 7.0), row(2, "futures_hedge", -150.0),
                     row(3, "mirror_hedge", -40.0, "open")])
    assert s["plan_closed"] == 7.0 and s["plan_open"] == 0.0
    assert s["by"]["futures_hedge"]["plan"] == 0.0


def test_deep_thin_levels_do_not_spoil_a_long_deal():
    """30.12: Kalshi BTC up 130,000, 162 days: $11k at 5 % a year was rejected because the walk went on to a
    zero edge and the whole $15k earned 1.6 %. Now a level is taken only if it earns the minimum itself."""
    f = Filters(min_apr_long=0.05)
    c = replace(contract(venue="kalshi", yes_bid=0.04, yes_ask=0.06, days=162), kind=TOUCH_UP, level=130000.0)
    o = replace(option(strike=100000, ask=300.0, bid=290.0, days=177), opt_type="call", index=48400.0,
                settlement="linear", mark_iv=None, qty_step=0.01, min_qty=0.01)
    no = [Level(0.95, 9000), Level(0.985, 40000)]
    opp, _ = price_pair(c, o, no, [Level(300.0, 50)], 48400.0, f, NOW)
    assert passes(opp, f) is None
    assert opp.n_contracts < 9300 and abs(opp.profit_not_touched - opp.profit_touched) < 5    # A = B
    greedy, _ = price_pair(c, o, no, [Level(300.0, 50)], 48400.0, replace(f, min_apr_long=0.0), NOW)
    assert greedy.n_contracts > 10000 and passes(greedy, f).startswith("APR")
    # a tiny good level before a deep poor one: the poor size is shown, not $1 on 40 contracts
    tiny, _ = price_pair(c, o, [Level(0.94, 40), Level(0.985, 40000)], [Level(300.0, 50)], 48400.0, f, NOW)
    assert tiny.capital > 1000 and tiny.min_profit > 5
    # coarse option lots: the next whole lot is tried too
    lots, _ = price_pair(c, replace(o, qty_step=0.1, min_qty=0.1), [Level(0.94, 1500), Level(0.955, 40000)],
                         [Level(300.0, 50)], 48400.0, f, NOW)
    assert lots.option_qty >= 0.1 and passes(lots, f) is None
    # nothing reaches the minimum: still priced, so the page can show how far it is
    poor, _ = price_pair(c, o, [Level(0.985, 40000)], [Level(300.0, 50)], 48400.0, f, NOW)
    assert poor.min_profit > 0 and passes(poor, f).startswith("APR")


def test_losing_limit_plan_does_not_hide_a_paying_market_plan():
    """30.12: with both plans under the minimum the limit one was always kept, so -$2.60 hid +$87."""
    f = Filters()
    mk, tk = _opp(), _opp()
    for o, p in ((mk, -2.6), (tk, 87.0)):
        o.days, o.profit_not_touched, o.profit_touched, o.cost_bet = 162.0, p, p, 14000.0
    mk.execution = "maker"
    assert passes(tk, f) and passes(mk, f)
    assert pick_execution(mk, tk, f) is tk
    mk.profit_not_touched = mk.profit_touched = 90.0
    assert pick_execution(mk, tk, f) is mk


def test_week_long_gap_is_listed_with_its_risk():
    """Quarterly bets end 6 days after the quarterly options: shown with the chance of a touch in the gap."""
    f = Filters()
    c = replace(contract(venue="polymarket", yes_bid=0.13, yes_ask=0.15, days=182),
                kind=TOUCH_UP, level=100000.0)
    o = replace(option(strike=80000, ask=800.0, bid=780.0, days=176), opt_type="call", index=48400.0,
                settlement="linear", mark_iv=0.54)
    assert not candidates(c, [o], f, now=NOW)
    found = [(e, c, x, 48400.0) for e, x in gapwatch.find(c, [o], f, NOW)]
    v = SimpleNamespace(book=lambda _c: ([Level(0.87, 3000)], [Level(0.15, 100)]),
                        opt_asks=lambda _o: [Level(800.0, 9)])
    (row,) = gapwatch.price(found, v, f, NOW)
    assert row["prob"] >= gapwatch.MIN_LONG_PROB and 0 < row["result"] < min(row["quiet"], row["touched"])
    page = export._almost([row])
    assert "6.0 дн" in page and "не гарантований" in page and "/рік" in page
    short = replace(c, window_end=NOW + timedelta(days=30))       # a week of a month is a lot
    assert not gapwatch.find(short, [replace(o, expiry=NOW + timedelta(days=24))], f, NOW)


def test_kalshi_price_by_a_date_is_a_touch_only_with_any_minute_rules():
    p = "If the price of Bitcoin is above 149999.99 by Dec 31, 2026 at 11:59PM ET, then it resolves to Yes."
    s = "settled by taking an average of CF Benchmarks' BRTI in any sixty second period, excluding the top"
    assert kalshi.one_touch_rules(p, s) and not kalshi.one_touch_rules(p)
    assert not kalshi.one_touch_rules("If the average of the price of BTC is above 9 before Jan 2, 2027", s)
    names = [{"ticker": t} for t in ("KXBTC2027200", "KXBTC", "KXBTCD27", "KXBTCY")]
    assert kalshi.series_candidates(names, "BTC") == ["KXBTC2027200"]


def test_polymarket_search_reads_on_while_pages_have_the_coins_bets():
    asked = []

    class H:
        def get(self, url, params):
            if url.endswith("/events"):
                return []
            asked.append((params["q"], params.get("page", 1)))
            hit = params["q"].startswith("what") and params.get("page", 1) < 3
            slug = f"what-price-will-ethereum-hit-in-may-202{params.get('page', 1)}" if hit else "other"
            return {"events": [{"slug": slug}], "pagination": {"hasMore": True}}
    polymarket.discover(H(), "ETH", "ethereum")
    assert [p for q, p in asked if q.startswith("what")] == [1, 2, 3]
    assert [p for q, p in asked if q.startswith("when")] == [1]


def test_ladder_compares_windows_that_are_both_open():
    a, b = contract(), contract()
    a = replace(a, market_id="a", window_start=NOW - timedelta(days=1))
    b = replace(b, market_id="b", window_start=NOW - timedelta(days=30))
    assert not easier(a, b) and easier(a, b, NOW)
