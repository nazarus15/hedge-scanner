"""Crypovo-inspired additions: "which first" markets as a synthetic NO, the YES + perpetual hedge
(futhedge.py, simulation only), the weekend check and the simulation page's equity curve / per-coin stats."""

import json
from datetime import timedelta
from types import SimpleNamespace

import pytest
from test_crypto_arb import NOW, FakeVenues, Level, cfg, contract, option

from crypto_arb import futhedge, rules, scenarios, sim, storage, verify
from crypto_arb.collectors import okx, polymarket
from crypto_arb.engine import real_legs
from crypto_arb.execution import PaperExecutor, plan_of
from crypto_arb.models import TOUCH_DOWN, TOUCH_UP, Leg, Opportunity, safe_url
from crypto_arb.simcfg import Settings

# ---------------------------------------------------------------- which first

EV = {"slug": "will-ethereum-hit-1k-or-3k-first", "endDate": "2027-01-01T00:00:00Z", "markets": [{
    "question": "Will Ethereum hit $1k or $3k first?", "conditionId": "0xabc", "outcomes": '["$1k", "$3k"]',
    "clobTokenIds": '["t1k", "t3k"]', "bestBid": 0.48, "bestAsk": 0.49, "endDate": "2027-01-01T00:00:00Z",
    "startDate": "2026-12-01T00:00:00Z", "active": True, "orderPriceMinTickSize": 0.01}]}


def test_first_slug():
    assert polymarket.first_slug("will-ethereum-hit-1k-or-3k-first", "ethereum")
    assert polymarket.first_slug("will-bitcoin-hit-60k-or-100k-first-2", "bitcoin")
    assert not polymarket.first_slug("will-ethereum-hit-3k-in-december", "ethereum")


def test_which_first_is_a_synthetic_no():
    """Side "$3k" costs 1 - 0.48 = 0.52 ask / 0.51 bid -> more than 0.5: no synthetic NO on $1k below $1.
    Side "$1k" (ask 0.49, bid 0.48) -> synthetic NO on touching $3k: NO ask 2 x 0.49 = 0.98."""
    cs = polymarket.parse_first(EV, "ETH")
    assert len(cs) == 2
    up = next(c for c in cs if c.kind == TOUCH_UP)
    down = next(c for c in cs if c.kind == TOUCH_DOWN)
    assert up.level == 3000.0 and up.outcome == "$1k" and up.market_id == "0xabc#0" and up.mult == 2.0
    assert up.yes_bid == pytest.approx(1 - 2 * 0.49) and up.yes_ask == pytest.approx(1 - 2 * 0.48)
    assert down.level == 1000.0 and down.yes_bid is None and down.yes_ask is None     # 1 - 2 x 0.52 < 0
    assert up.family == "first" and up.tick == pytest.approx(0.02)
    # the book: NO asks of the synthetic contract are 2 x the share's asks, half the size
    b = {"asks": [{"price": "0.49", "size": "100"}], "bids": [{"price": "0.48", "size": "50"}]}
    assert polymarket.parse_book_asks(b, 2.0) == [Level(0.98, 50.0)]
    assert polymarket.parse_book_yes_asks(b, 2.0) == [Level(pytest.approx(0.04), 25.0)]


def test_which_first_status():
    m = {"closed": True, "outcomePrices": '["0", "1"]'}            # $3k first
    assert polymarket.parse_first_status(m, 0)["yes_won"] is True   # side $1k = NO on $3k: touched
    assert polymarket.parse_first_status(m, 1)["yes_won"] is False
    half = {"closed": True, "outcomePrices": '["0.5", "0.5"]'}      # neither: 2 x 0.5 = the NO's $1
    assert polymarket.parse_first_status(half, 0)["yes_won"] is False


def test_real_legs_show_the_shares_placed():
    c = polymarket.parse_first(EV, "ETH")[0]
    o = Opportunity(strategy="reverse_hedge", coin="ETH", contract=c, option=None, n_contracts=10,
                    option_qty=1,
                    cost_bet=9.8, fee_bet=0, cost_option=1, fee_option=0, profit_not_touched=0,
                    profit_touched=0, days=10, spot=2000,
                    legs=[Leg("polymarket", c.market_id, "buy", "NO", 10, 0.98, 9.8, 0)])
    real_legs(o)
    assert (o.legs[0].outcome, o.legs[0].qty, o.legs[0].limit_price) == ("$1k", 20, pytest.approx(0.49))
    assert "синтетичний NO" in o.notes[0]


# ---------------------------------------------------------------- futures hedge

PERP = {"inst": "BTC-USDT-SWAP", "price": 60000.0, "funding": 0.0001}


def _fc(yes=0.40):
    """Down barrier 55,000 in 20 days, spot 60,000."""
    return contract(level=55000.0, yes_bid=yes - 0.01, yes_ask=yes, days=20)


def _fopp(yes=0.40, size=5000.0, capital=1000.0):
    return futhedge.price(_fc(yes), [Level(yes, size)], 60000.0, PERP, 0.6, NOW, capital, 5.0)


def test_okx_perp_parse():
    p = okx.parse_perp("BTC-USDT-SWAP", {"last": "60000.5"}, {"fundingRate": "0.0001"})
    assert p == {"inst": "BTC-USDT-SWAP", "price": 60000.5, "funding": 0.0001}
    assert okx.parse_perp("X", {"last": "0"}, {}) is None


def test_futures_hedge_branches_match_the_formula():
    o = _fopp()
    n, q, gap = o.n_contracts, o.option_qty, 5000.0
    yes = o.cost_bet + o.fee_bet
    fee = q * 60000 * futhedge.PERP_FEE
    assert q == pytest.approx((n - yes) / gap)                     # the touch pays for the perp's loss
    assert o.profit_not_touched == pytest.approx(-yes - 2 * fee)    # A: nothing moves, the bet is lost
    assert o.profit_touched == pytest.approx(-2 * fee)              # B: ~0 at the touch
    assert o.recovery_level == pytest.approx(60000 + yes / q)       # RR 1.0: perp gain = bet cost
    assert o.margin == pytest.approx(q * 60000 / 5)
    assert o.capital == pytest.approx(1000.0, rel=0.02)             # sized to the capital (lot rounding)
    assert o.legs[1].side == "buy" and o.legs[1].outcome == "perp"  # down barrier: long
    assert o.min_profit < 0 and "НЕ АРБІТРАЖ" in o.notes[0]
    assert _fopp(yes=0.80) is None                                  # outside YES_RANGE


def test_futures_scan_needs_cheap_movement():
    c = _fc()
    cheap = [option(strike=55000.0, days=21)]                       # mark IV 0.6
    v = FakeVenues([c], cheap, {c.key: ([], [Level(0.40, 5000)])}, {})
    v.perp = lambda coin: PERP
    conf = cfg(min_profit_usd=0, min_apr=0, min_capital_usd=0)
    from crypto_arb.pricing import implied_touch_vol  # noqa: PLC0415

    bv = implied_touch_vol(0.40, 60000.0, 55000.0, 20 / 365.25)
    got = futhedge.scan(conf, v, [c], cheap, {"BTC": 60000.0}, NOW)
    assert (len(got) == 1) == (bv <= conf.futures_cheap * 0.6)
    dear = [option(strike=55000.0, days=21)]
    dear[0] = dear[0].__class__(**{**dear[0].__dict__, "mark_iv": bv})   # IV = the bet's vol: not cheap
    assert futhedge.scan(conf, v, [c], dear, {"BTC": 60000.0}, NOW) == []
    del v.perp
    assert futhedge.scan(conf, v, [c], cheap, {"BTC": 60000.0}, NOW) == []   # no perpetual: nothing


def _fsim(tmp_path, o):
    db = storage.connect(tmp_path / "f.db")
    assert sim.auto_open(db, [o], NOW, Settings()) and sim.auto_open(db, [o], NOW, Settings()) == []
    return db, storage.sim_positions(db, 10)[0]["id"]


class PerpVenues(FakeVenues):
    def __init__(self, px, funding=0.0001, statuses=None):
        super().__init__([], [], {}, {}, statuses)
        self.p = {"inst": "BTC-USDT-SWAP", "price": px, "funding": funding}

    def perp(self, coin):
        return self.p


def _res(c=None, spot=60000.0):
    return SimpleNamespace(contracts=[c] if c else [], options=[], spots={"BTC": spot})


def test_futures_monitor_funding_and_touch(tmp_path):
    o = _fopp()
    db, pid = _fsim(tmp_path, o)
    ex = PaperExecutor(db, early_close=True)
    # 8 hours later, price unchanged: the long pays one funding period
    ex.monitor(_res(_fc()), PerpVenues(60000.0), NOW + timedelta(hours=8))
    r = storage.get_position(db, pid)
    p = json.loads(r["plan"])
    fund = o.option_qty * 60000 * 0.0001
    assert p["perp"]["funding"] == pytest.approx(fund)
    yes = p["legs"][0]["est_cost_usd"] + p["legs"][0]["est_fee_usd"]
    assert r["status"] == "open"
    assert r["mtm"] == pytest.approx(p["n"] * 0.39 - yes - 2 * p["perp"]["fee"] - fund)
    # touched: the bet pays n, the perp closes at 55,000
    c = contract(level=55000.0, yes_bid=0.99, yes_ask=1.0, days=20)
    ex.monitor(_res(c, 54990.0), PerpVenues(55000.0, 0.0), NOW + timedelta(hours=8, minutes=5))
    r = storage.get_position(db, pid)
    want = p["n"] + o.option_qty * (55000 - 60000) - fund - 2 * p["perp"]["fee"] - yes
    assert r["status"] == "touched" and r["pnl"] == pytest.approx(want, abs=0.01)
    assert abs(r["pnl"]) < 0.05 * o.capital                          # ~0 by design
    src = SimpleNamespace(status=lambda *_: {"closed": True, "yes_won": False}, path=lambda *_: None)
    v = verify.verify(r, json.loads(r["plan"]), src, NOW + timedelta(days=21))
    assert v["final"] and v["pnl_check"] == pytest.approx(r["pnl"] - p["n"])   # exchange said No: YES lost


def test_futures_monitor_rr_close_and_resolved_no(tmp_path):
    o = _fopp()
    db, pid = _fsim(tmp_path, o)
    ex = PaperExecutor(db, early_close=True)
    ex.monitor(_res(_fc(0.10)), PerpVenues(o.recovery_level + 100, 0.0), NOW + timedelta(hours=1))
    r = storage.get_position(db, pid)
    assert r["status"] == "early" and "RR 1.0" in r["events"] and r["pnl"] > 0
    o2 = _fopp(yes=0.35)
    db2 = storage.connect(tmp_path / "g.db")
    pid2 = storage.insert_position(db2, o2.key, plan_of(o2, o2.capital), NOW, "open", source="sim")
    st = {o2.contract.market_id: {"closed": True, "yes_won": False}}
    PaperExecutor(db2).monitor(_res(), PerpVenues(60000.0, 0.0, st), NOW + timedelta(days=21))
    r2 = storage.get_position(db2, pid2)
    assert r2["status"] == "not_touched" and r2["pnl"] == pytest.approx(o2.profit_not_touched, abs=0.01)


def test_futures_rules_scenarios_and_sim_page(tmp_path):
    o = _fopp()
    d = o.to_dict()
    sc = scenarios.of(d)
    assert [x["pnl"] for x in sc] == [round(o.profit_touched, 2), 0.0, round(o.profit_not_touched, 2)]
    ids = {x["id"] for x in rules.check(d, now=NOW)}
    assert {"model", "vol", "funding", "basis", "weekend", "margin"} <= ids
    db, pid = _fsim(tmp_path, o)
    page = sim.page(db, NOW)
    assert "id=sec-futures" in page and "Ставка + ф'ючерс" in page


def test_weekend_warning():
    sat = NOW + timedelta(days=(5 - NOW.weekday()) % 7)
    from crypto_arb.engine import scan  # noqa: PLC0415

    c, o = contract(), option()
    v = FakeVenues([c], [o], {c.key: ([Level(0.87, 2000)], [])}, {o.key: [Level(900.0, 50)]})
    d = scan(cfg(), v, NOW).opportunities[0].to_dict()
    assert any(x["id"] == "weekend" and x["lvl"] == "warn" for x in rules.check(d, now=sat))
    mon = sat + timedelta(days=2)
    assert not any(x["id"] == "weekend" for x in rules.check(d, now=mon))


# ---------------------------------------------------------------- reporting


def test_equity_curve_compounds_15_percent_and_by_coin():
    rows = [{"id": 1, "status": "touched", "closed": "2026-01-02", "pnl": 10.0},
            {"id": 2, "status": "early", "closed": "2026-01-01", "pnl": -5.0},
            {"id": 3, "status": "open", "closed": None, "pnl": None}]
    plans = {1: {"capital": 100.0, "coin": "BTC", "strategy": "reverse_hedge"},
             2: {"capital": 50.0, "coin": "ETH", "strategy": "reverse_hedge"},
             3: {"capital": 10.0, "coin": "BTC", "strategy": "reverse_hedge"}}
    pts = sim.equity(rows, plans)
    assert [x for x, _ in pts] == ["2026-01-01", "2026-01-02"]          # closing order
    assert pts[-1][1] == pytest.approx(1000 * (1 - 0.15 * 0.1) * (1 + 0.15 * 0.1))
    bc = sim.by_coin(rows, plans)
    assert bc["BTC"] == {"n": 1, "pnl": 10.0, "wins": 1, "cap": 100.0} and bc["ETH"]["wins"] == 0
    assert sim.comment({"story": ["x" * 200, "Підсумок"]}).endswith("…")


# ---------------------------------------------------------------- lost history merged back


def test_dbmerge_puts_the_lost_history_back(tmp_path):
    from crypto_arb import dbmerge  # noqa: PLC0415

    old, cur = tmp_path / "old", tmp_path / "data"
    old.mkdir()
    cur.mkdir()
    o = _fopp()
    a = storage.connect(old / "arb.db")
    storage.insert_position(a, "k1", plan_of(o, o.capital), NOW, "open", source="sim")
    m = storage.insert_position(a, "k2", plan_of(o, o.capital), NOW, "open", source="manual")
    a.execute("UPDATE paper_positions SET cid = 'c1' WHERE id = ?", (m,))
    a.execute("INSERT INTO meta VALUES ('channel_id', '-100')")
    a.execute("INSERT INTO applied VALUES ('act1', 't', 1, 'opened')")
    a.commit()
    b = storage.connect(cur / "arb.db")
    later = NOW + timedelta(days=2)
    storage.insert_position(b, "k1", plan_of(o, o.capital), later, "open", source="sim")      # re-opened dup
    r = storage.insert_position(b, "k2b", plan_of(o, o.capital), later, "open", source="manual")
    b.execute("UPDATE paper_positions SET cid = 'c1' WHERE id = ?", (r,))   # replayed action
    new = storage.insert_position(b, "k3", plan_of(o, o.capital), later, "open", source="sim")  # really new
    b.execute("INSERT INTO marks VALUES (?, 't', 1.0, 1.0, 1.0, 1.0)", (new,))
    b.execute("INSERT INTO applied VALUES ('act1', 't2', 0, 'failed replay')")
    b.commit()
    b.close()
    got = dbmerge.merge(old, cur)["arb"]
    assert got["positions"] == 1 and got["positions_dropped"] == 2 and got["marks"] == 1
    db = storage.connect(cur / "arb.db")
    rows = db.execute("SELECT id, key FROM paper_positions ORDER BY id").fetchall()
    assert [x[1] for x in rows] == ["k1", "k2", "k3"]
    assert db.execute("SELECT pid FROM marks").fetchone()[0] == rows[2][0]
    assert db.execute("SELECT ok FROM applied WHERE id = 'act1'").fetchone()[0] == 1          # old wins
    assert db.execute("SELECT v FROM meta WHERE k = 'channel_id'").fetchone()[0] == "-100"
    db.close()
    assert dbmerge.merge(old, cur)["arb"] == {"already": 1}                                    # once only


def test_polymarket_status_finds_resolved_markets():
    """Gamma hides closed markets unless closed=true: the monitor must still see the resolution."""
    calls = []

    class H:
        def get(self, url, params=None):
            calls.append(params)
            if params.get("closed") == "true":
                return [{"closed": True, "outcomes": '["Yes", "No"]', "outcomePrices": '["0", "1"]'}]
            return []

    st = polymarket.status(H(), "0xabc")
    assert st["closed"] is True and st["yes_won"] is False and calls[-1]["closed"] == "true"


def test_safe_url_only_http():
    """Links from venue data go into hrefs: javascript:/data: URLs must never reach the page."""
    assert safe_url("https://polymarket.com/event/x") == "https://polymarket.com/event/x"
    assert safe_url(" JavaScript:alert(1)") == ""
    assert safe_url("data:text/html,x") == ""
    assert safe_url(None) == ""
