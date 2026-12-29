"""Mirror hedge (mirror.py: YES + a sold option, risky, simulation only) and the early close of simulations."""

import json
from dataclasses import replace
from datetime import timedelta
from types import SimpleNamespace

import pytest
from test_crypto_arb import F0, NOW, FakeVenues, Level, cfg, contract, option

from crypto_arb import mirror, rules, scenarios, sim, storage, verify
from crypto_arb.config import Config
from crypto_arb.execution import PaperExecutor, plan_of
from crypto_arb.export import render
from crypto_arb.models import TOUCH_UP
from crypto_arb.simcfg import Settings


def _pair(yes_ask=0.20):
    """Up barrier 70,000 in 7 days, spot 60,000; a call at 70,000 expiring in 6 days, bid $1,000."""
    c = contract(kind=TOUCH_UP, level=70000.0, yes_bid=yes_ask - 0.01, yes_ask=yes_ask, days=7)
    o = replace(option(strike=70000.0, ask=1050.0, bid=1000.0, days=6, opt_type="call"), bid_size=50.0)
    return c, o


def _opp(yes_ask=0.20, size=500.0):
    c, o = _pair(yes_ask)
    return mirror.price(c, o, [Level(yes_ask, size)], 60000.0, NOW, 1.25, 1e9)


def test_buyback_is_the_worst_case_and_branches_match_the_formula():
    c, o = _pair()
    bb = mirror.buyback(c, o, NOW, 1.25)
    t = 6 / 365
    assert bb == pytest.approx(mirror.bs_price("call", 70000, 70000, t, 0.75) * (1 + (50 / 1050) / 2))
    assert bb > mirror.buyback(c, o, NOW + timedelta(days=3), 1.25)          # later touch: cheaper buyback
    opp = _opp()
    fs = fb = 0.0003 * 70000                                                  # fee = min(rate x index, cap x price)
    q, n = opp.option_qty, opp.n_contracts
    a = q * 1000 - q * fs - opp.cost_bet - opp.fee_bet
    assert opp.profit_not_touched == pytest.approx(a)
    assert opp.profit_touched == pytest.approx(a + n - q * (bb + fb))
    assert abs(opp.profit_touched - opp.profit_not_touched) < 0.1 * (bb + fb)   # A = B up to the lot rounding
    assert opp.premium == pytest.approx(q * 1000) and opp.margin > 0 and opp.capital > opp.cost_bet
    assert opp.legs[1].side == "sell" and opp.min_profit > 0


def test_matches_and_no_edge():
    c, o = _pair()
    assert mirror.matches(c, o, NOW)
    assert not mirror.matches(c, option(strike=69000.0, bid=1000, days=6, opt_type="call"), NOW)   # before H
    assert not mirror.matches(c, option(strike=70000.0, bid=1000, days=8, opt_type="call"), NOW)   # outlives bet
    assert not mirror.matches(c, option(strike=70000.0, bid=1000, days=6, opt_type="put"), NOW)    # wrong type
    assert mirror.top_edge(c, o, NOW, 1.25) > 0
    assert _opp(yes_ask=0.60) is None                                      # YES dearer than the premium kept


def test_scan_keeps_mirror_apart(tmp_path):
    c, o = _pair()
    v = FakeVenues([c], [o], {c.key: ([Level(0.81, 500)], [Level(0.20, 500)])}, {o.key: [Level(1050.0, 5)]})
    from crypto_arb.engine import scan  # noqa: PLC0415

    res = scan(cfg(min_profit_usd=0, min_apr=0, min_capital_usd=0), v, NOW)
    assert len(res.mirror) == 1 and res.mirror[0].strategy == "mirror_hedge" and not res.opportunities
    db = storage.connect(tmp_path / "m.db")
    storage.save_run(db, res)
    from crypto_arb import nav  # noqa: PLC0415

    assert nav.counts(db)["deals"] == 0 and "id=sec-mirror" not in render(db)   # not on the deals tab
    assert storage.history(db, 30)[0]["n"] in (0, None)                    # nor in the deal counts
    page = sim.page(db, NOW)
    assert "id=sec-mirror" in page and o.instrument in page and "Сценарії закриття" in page
    assert sim.auto_open(db, res.mirror, NOW, Settings()) and sim.auto_open(db, res.mirror, NOW, Settings()) == []
    off = Config(coins={"BTC": {}}, venues={}, filters=F0, mirror_enabled=False)
    assert scan(off, v, NOW).mirror == []


def _sim(tmp_path, opp):
    db = storage.connect(tmp_path / "s.db")
    pid = storage.insert_position(db, opp.key, plan_of(opp, opp.capital), NOW, "open", source="sim")
    return db, pid


def _res(contracts, options, spot=60000.0):
    return SimpleNamespace(contracts=contracts, options=options, spots={"BTC": spot})


def test_monitor_touched_buys_the_option_back(tmp_path):
    opp = _opp()
    db, pid = _sim(tmp_path, opp)
    c, o = _pair()
    c = contract(kind=TOUCH_UP, level=70000.0, yes_bid=0.99, yes_ask=1.0, days=7)
    o2 = option(strike=70000.0, ask=2000.0, bid=1900.0, days=6, opt_type="call")
    ex = PaperExecutor(db, early_close=False)
    ex.monitor(_res([c], [o2], 70100.0), FakeVenues([], [], {}, {}), NOW + timedelta(hours=1))
    r = storage.get_position(db, pid)
    p = json.loads(r["plan"])
    yes = p["legs"][0]["est_cost_usd"] + p["legs"][0]["est_fee_usd"]
    kept = p["q"] * 1000 - p["legs"][1]["est_fee_usd"]
    back = p["q"] * (2000 + min(0.0003 * 70100, 0.125 * 2000))
    assert r["status"] == "touched" and r["pnl"] == pytest.approx(p["n"] - yes + kept - back)
    assert ex.sim and "ТОРКНУЛОСЬ" in ex.sim[0]
    v = verify.verify(r, p, SimpleNamespace(status=lambda *_: {"closed": True, "yes_won": True},
                                            path=lambda *_: None), NOW + timedelta(days=8))
    assert v["final"] and v["pnl_check"] == pytest.approx(r["pnl"])


def test_monitor_not_touched_keeps_the_premium(tmp_path):
    opp = _opp()
    db, pid = _sim(tmp_path, opp)
    st = {opp.contract.market_id: {"closed": True, "yes_won": False}}
    PaperExecutor(db, early_close=False).monitor(_res([], []), FakeVenues([], [], {}, {}, st),
                                                 NOW + timedelta(days=7, hours=1))
    r = storage.get_position(db, pid)
    assert r["status"] == "not_touched" and r["pnl"] == pytest.approx(opp.profit_not_touched)
    assert "option expired" in r["events"]


def test_early_close_when_closing_now_beats_the_plan(tmp_path):
    opp = _opp()
    db, pid = _sim(tmp_path, opp)
    p = json.loads(storage.get_position(db, pid)["plan"])
    rich = contract(kind=TOUCH_UP, level=70000.0, yes_bid=0.90, yes_ask=0.91, days=7)
    cheap = option(strike=70000.0, ask=50.0, bid=40.0, days=6, opt_type="call")
    flat = option(strike=70000.0, ask=1050.0, bid=1000.0, days=6, opt_type="call")
    ex = PaperExecutor(db)
    ex.monitor(_res([_pair()[0]], [flat]), FakeVenues([], [], {}, {}), NOW + timedelta(hours=1))
    assert storage.get_position(db, pid)["status"] == "open"              # now worse than the plan: hold
    ex.monitor(_res([rich], [cheap], 69000.0), FakeVenues([], [], {}, {}), NOW + timedelta(hours=2))
    assert storage.get_position(db, pid)["status"] == "open"   # one scan is not enough: the one before was below
    ex.monitor(_res([rich], [cheap], 69000.0), FakeVenues([], [], {}, {}), NOW + timedelta(hours=2, minutes=5))
    r = storage.get_position(db, pid)
    fees = sum(lg["est_fee_usd"] for lg in p["legs"])
    slip = 0.01 * (r["mtm"] + p["capital"])                              # EXIT_SLIPPAGE of the legs' value
    assert r["status"] == "early" and r["pnl"] == pytest.approx(r["mtm"] - fees - slip) and r["pnl"] > opp.min_profit
    assert "достроково" in ex.sim[0]
    s = sim.summary(storage.sim_positions(db, 10))
    assert s["early"] == 1 and s["closed"] == 1
    assert not verify.due(r, NOW + timedelta(days=1))                     # nothing to check against the venue
    assert "закрито достроково" in sim.page(db, NOW)


def test_mirror_rules_and_scenarios():
    d = _opp().to_dict()
    rows = scenarios.of(d)
    assert [r["icon"] for r in rows] == ["✅", "⚠️", "💰", "❌"]
    assert rows[1]["hi"] == pytest.approx(d["profit_not_touched"] + d["n_contracts"], abs=0.01)
    ids = {x["id"]: x["lvl"] for x in rules.check(d, now=NOW)}
    assert ids["model"] == "risk" and ids["strike"] == "ok" and ids["cover"] == "ok" and ids["margin"] == "warn"


def test_implausible_quotes_are_no_deal():
    """Live #78: a Binance XRP call quoted per 100-coin contract (0.22) was read as $0.22 per XRP, ten times the
    worst buyback at the barrier (0.021): a $44k 'profit'. A bid above the buyback, a crossed book or a bid of
    unknown size is a data error, never an edge."""
    c, o = _pair()
    bb = mirror.buyback(c, o, NOW, 1.25)
    assert mirror.implausible(c, o, NOW, 1.25) is None
    rich = replace(o, bid=bb * 1.01, ask=bb * 1.05)
    assert mirror.implausible(c, rich, NOW, 1.25) == "bid above the buyback at the barrier"
    assert mirror.top_edge(c, rich, NOW, 1.25) is None
    assert mirror.price(c, rich, [Level(0.05, 500)], 60000.0, NOW, 1.25, 1e9) is None
    nosize = replace(o, bid_size=None)
    assert mirror.implausible(c, nosize, NOW, 1.25) == "no bid size" and mirror.top_edge(c, nosize, NOW, 1.25) is None
    small = mirror.price(c, replace(o, bid_size=0.1), [Level(0.20, 500)], 60000.0, NOW, 1.25, 1e9)
    assert small is None or small.option_qty <= 0.1 + 1e-9                  # the short never exceeds the bid
