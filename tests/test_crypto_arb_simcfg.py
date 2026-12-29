"""Settings of the simulation (simcfg), the action that changes them, and the page parts built on them."""

import json
import re
from dataclasses import asdict, replace
from datetime import timedelta

import pytest
from test_crypto_arb import NOW, FakeVenues, contract
from test_crypto_arb_futures import _fopp
from test_crypto_arb_verify import _opp

from crypto_arb import guide, manage, scenarios, sim, simcfg, storage
from crypto_arb.config import Config, Filters, load
from crypto_arb.engine import scan
from crypto_arb.pricing import branches, cover
from crypto_arb.simcfg import Settings, refuse
from crypto_arb.strategies import STRATEGIES


def _two():
    """Two different deals: other market, level and deadline."""
    a, b = _opp(days=30, opt_days=31), _opp(days=40, opt_days=41)
    b.contract = replace(b.contract, market_id="other")
    return [a, b]


def test_defaults_search_up_to_400_days():
    cfg = load("config/arb.yaml")
    st = simcfg.defaults(cfg)
    assert st.days_max == 400 and cfg.filters.max_days_left == 400 and cfg.futures_max_days == 400
    assert st.on and st.types == list(simcfg.TYPES) and st.size == 0


def test_scan_drops_bets_beyond_the_horizon():
    near, far = contract(days=399), replace(contract(days=401), market_id="far")
    cfg = Config(coins={"BTC": {}}, venues={}, filters=Filters())
    res = scan(cfg, FakeVenues([near, far], [], {}, {}), NOW)
    assert [c.market_id for c in res.contracts] == [near.market_id]


@pytest.mark.parametrize(("change", "ok"), [
    ({}, True), ({"on": False}, False), ({"types": ["ladder"]}, False), ({"coins": ["ETH"]}, False),
    ({"coins": ["BTC"]}, True), ({"bets": ["kalshi"]}, False), ({"options": ["okx"]}, False),
    ({"days_max": 29}, False), ({"days_min": 31}, False), ({"days_min": 29, "days_max": 31}, True),
    ({"cap_min": 1e6}, False), ({"cap_max": 1}, False), ({"profit_min": 1e5}, False), ({"roi_min": 900}, False),
    ({"apr_min": 90000}, False), ({"dist_min": 50}, False), ({"loss_max": 1}, True)])
def test_each_setting_filters(change, ok):
    o = _opp(days=30, opt_days=31)
    assert (refuse(replace(Settings(), **change), o, NOW) is None) is ok


def test_risky_types_ignore_profit_and_obey_loss_limit():
    o = _fopp()
    assert o.min_profit < 0 and refuse(Settings(profit_min=100, apr_min=50), o, NOW) is None
    assert refuse(Settings(loss_max=1), o, NOW)
    assert refuse(Settings(loss_max=-o.min_profit + 1), o, NOW) is None
    # the loss is that of the size opened
    assert refuse(Settings(loss_max=-o.min_profit / 2 + 1, size=o.capital / 2), o, NOW) is None


def test_fixed_size_and_limits_on_open_positions(tmp_path):
    db = storage.connect(tmp_path / "a.db")
    a, b = _two()
    assert sim.auto_open(db, [a, b], NOW, Settings(size=100, max_open=1)) and len(storage.sim_positions(db)) == 1
    assert json.loads(storage.sim_positions(db)[0]["plan"])["capital"] == pytest.approx(100)
    assert sim.auto_open(db, [a, b], NOW, Settings(size=100, max_total=150)) == []
    assert len(sim.auto_open(db, [a, b], NOW, Settings(size=100, max_total=200))) == 1


def test_page_action_stores_settings_and_refuses_bad_ones(tmp_path):
    db = storage.connect(tmp_path / "a.db")
    cfg = load("config/arb.yaml")
    good = asdict(Settings(days_max=30, size=500, types=["reverse_hedge"], max_open=5))
    acts = [{"id": "1", "ts": "1", "kind": "sim_settings", "settings": good}]
    bad = [{"days_max": 401}, {"size": "x"}, {"size": float("nan")}, {"types": ["poker"]}, {"on": "yes"},
           {"days_min": 9, "days_max": 3}, {"cap_min": 9, "cap_max": 3}, {"coins": ["<b>"]}, {"max_level": 0}, []]
    acts += [{"id": f"b{i}", "ts": "2", "kind": "sim_settings", "settings": x} for i, x in enumerate(bad)]
    res = manage.apply(db, acts, NOW)
    assert [ok for _, ok, _ in res] == [True] + [False] * len(bad)
    assert simcfg.load(db, cfg) == Settings(**good)
    storage.meta_set(db, simcfg.KEY, "{broken")
    assert simcfg.load(db, cfg) == simcfg.defaults(cfg)


def test_page_has_settings_filters_and_close_columns(tmp_path):
    db = storage.connect(tmp_path / "a.db")
    ids = sim.auto_open(db, _two(), NOW, Settings())
    storage.update_position(db, ids[0], status="early", pnl=-5.0, now=NOW + timedelta(days=1), event="x")
    storage.set_verify(db, ids[0], {"final": True, "agree": True, "lvl": "ok", "verdict": "ок", "lines": []})
    html = sim.page(db, NOW + timedelta(days=2))
    assert "ПнЛ закриття" in html and "P&L зараз" in html and "P&L / зараз" not in html
    assert "id=sec-closed class=wide" in html and "Налаштувати" in html
    rows = [json.loads(x.replace("&quot;", '"').replace("&#x27;", "'")) for x in re.findall(r"data-f='([^']*)'", html)]
    done = next(r for r in rows if r["id"] == ids[0])
    assert (done["sign"], done["ver"], done["vd"], done["pnl"]) == ("мінус", "підтверджена", 1, -5.0)
    blob = json.loads(re.search(r"id=simdata type=application/json>(.*?)</script>", html).group(1))
    for t, cols in (("open", sim.OPEN_COLS), ("closed", sim.CLOSED_COLS)):       # every column can be filtered
        keys = {c["k"] for c in blob["cols"][t]} | {"id"}                         # "#": found by the text search
        assert {k for _, k in cols} <= keys
    assert {c["k"] for c in blob["cols"]["closed"]} <= set(done)


def test_guide_covers_every_venue(tmp_path):
    html = guide.page(storage.connect(tmp_path / "a.db"))
    for v in (*simcfg.BETS, *simcfg.OPTIONS):
        assert f"id=sec-{v}" in html
    links = [u for v in guide.BETS + guide.OPTIONS for _, u in [*v["links"], ("", v["url"])]]
    assert all(u.startswith("https://") for u in links) and "вручну" in html
    assert all(f"id=st-{t}" in html for t in simcfg.TYPES)


def test_strategy_examples_agree_with_the_scanner_formulas():
    """The guide's round numbers (no fees) give what pricing / scenarios give for the same deal."""
    st = {s.key: s for s in STRATEGIES}
    assert set(st) == set(simcfg.TYPES)
    res = {k: [round(s.profit(c), 2) for c in s.cases] for k, s in st.items()}
    q = 1000 / cover("put", 47_000, 45_000)
    assert q == 0.5 and res["reverse_hedge"] == list(branches(1000, 800, 0, q, 150, 0, 2000, 0, 0))
    assert res["cross_venue"] == [50, 50] and res["ladder"] == [50, 1050, 50]
    d = {"contract": {"kind": "touch_down", "level": 45_000, "venue": "polymarket"}, "n": 1000, "q": 0,
         "capital": 950, "profit_not_touched": 50, "profit_touched": 50, "strategy": "ladder",
         "other": {"level": 40_000, "venue": "polymarket"}}
    assert sorted(res["ladder"]) == sorted(x["pnl"] for x in scenarios.of(d))
    d |= {"strategy": "digital_spread", "q": 1, "option": {"strike": 50_000, "opt_type": "call"},
          "short": {"strike": 51_000}, "contract": {"kind": "above", "level": 52_000, "venue": "kalshi"}}
    below, above, both = scenarios.of(d)
    assert res["digital_spread"] == [below["pnl"], both["hi"], above["pnl"]] == [50, 1050, 50]
    assert res["mirror_hedge"] == [50, 350, -150] and res["futures_hedge"] == [150, 0, -400]
    # an arbitrage never loses in any outcome shown; each risky one shows a loss
    for s in STRATEGIES:
        assert (min(s.profit(c) for c in s.cases) < 0) is s.risky
