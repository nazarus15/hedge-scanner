"""crypto_arb: deal conditions (rules.py), settlement facts (collectors/settle.py), the settlement check
(verify.py) and the short-expiry simulation (sim.py)."""

import json
import math
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest
from test_crypto_arb import F0, NOW, FakeVenues, Level, contract, option, price_pair

from crypto_arb import nav, rules, sim, storage, trade, verify
from crypto_arb.collectors import settle
from crypto_arb.execution import PaperExecutor, plan_of
from crypto_arb.export import render
from crypto_arb.models import SRC_CF_TRIMMED, TOUCH_DOWN, TOUCH_UP
from crypto_arb.simcfg import Settings


def fx(name):
    return json.loads((Path(__file__).parent / "fixtures" / "arb" / name).read_text(encoding="utf-8"))


def _opp(days=30, opt_days=31):
    c, o = contract(days=days), option(days=opt_days)
    opp, why = price_pair(c, o, [Level(0.87, 2000)], [Level(900.0, 50)], 60000.0, F0, NOW)
    assert why == "ok"
    return opp


def by_id(checks):
    return {c["id"]: c for c in checks}


# ---------- rules: the venue's own text ----------

def test_rules_text_polymarket_live_fixture_matches():
    m = fx("pm_rules.json")   # "Will Bitcoin reach $62,000 December 14-20?" — High >= level on Binance 1m
    c = {"venue": "polymarket", "kind": TOUCH_UP, "level": 62000.0, "title": m["question"]}
    assert rules.text_check(c, m["description"])["lvl"] == "ok"
    bad = rules.text_check(dict(c, level=63000.0), m["description"])
    assert bad["lvl"] == "risk" and "63,000" in bad["text"]
    down = rules.text_check(dict(c, kind=TOUCH_DOWN), m["description"])   # the text says High / greater
    assert down["lvl"] == "risk" and "Low" in down["text"]


def test_rules_text_polymarket_dip_wording():
    # the yearly "dip to" markets word it differently: "1 minute" (no hyphen), "equal to or lower than"
    text = ('This market will resolve to "Yes" if any Binance 1 minute candle for Ethereum (ETH/USDT) '
            "between the creation of this market through 11:59 PM ET on the last day of the year specified "
            "in the title has a final “Low” price equal to or lower than the price specified in the title.")
    c = {"venue": "polymarket", "kind": TOUCH_DOWN, "level": 500.0,
         "title": "Will Ethereum dip to $500 by December 31, 2026?"}
    assert rules.text_check(c, text)["lvl"] == "ok"
    assert rules.text_check(dict(c, kind=TOUCH_UP), text)["lvl"] == "risk"


def test_rules_infer_source_of_older_plans():
    c = {"venue": "kalshi", "kind": TOUCH_DOWN, "level": 1.0, "window_end": storage.iso(NOW)}
    assert "CF Benchmarks" in rules._bet(c, "ETH")["text"]


def test_rules_text_kalshi_live_fixture_matches():
    m = fx("kalshi_rules.json")   # "... is ever below $17500.00 ...", CF BRTI trimmed mean
    text = m["rules_primary"] + "\n" + m["rules_secondary"]
    c = {"venue": "kalshi", "kind": TOUCH_DOWN, "level": 17500.0, "title": m["title"]}
    assert rules.text_check(c, text)["lvl"] == "ok"
    assert rules.text_check(dict(c, kind=TOUCH_UP), text)["lvl"] == "risk"
    assert rules.text_check(c, "")["lvl"] == "warn"                       # no text: read it by hand


# ---------- rules: the whole deal ----------

def test_rules_reverse_hedge_plan():
    p = plan_of(_opp(), 1000)
    ch = by_id(rules.check(p, None, 60000.0, NOW))
    assert ch["direction"]["lvl"] == "ok"                    # touch down + put
    assert ch["cover"]["lvl"] == "ok" and "24 год" in ch["cover"]["text"]   # option 1 day after the window
    # K 65000 >= H 55000: in the money by 10,000 at the touch
    assert ch["strike"]["lvl"] == "ok" and "10,000" in ch["strike"]["text"]
    assert ch["settle_ccy"]["lvl"] == "warn"                 # the test option is inverse
    assert ch["rules_text"]["lvl"] == "warn"                 # the test contract carries no text
    assert ch["distance"]["lvl"] == "info" and "9.09%" in ch["distance"]["text"]   # (60000-55000)/55000
    assert ch["execution"]["lvl"] in ("warn", "info")


def test_rules_reverse_hedge_problems_are_risks():
    p = plan_of(_opp(), 1000)
    p["option"] = dict(p["option"], expiry=storage.iso(NOW + timedelta(days=29)), opt_type="call",
                       min_qty=1000.0)
    checks = rules.check(p, None, 54000.0, NOW)
    ch = by_id(checks)
    assert ch["cover"]["lvl"] == "risk" and "24 год без покриття" in ch["cover"]["text"]
    assert ch["direction"]["lvl"] == "risk"
    assert ch["lots"]["lvl"] == "risk"
    assert ch["distance"]["lvl"] == "risk"                   # spot already below the barrier
    assert checks[0]["lvl"] == "risk"                        # worst first
    s = rules.summary(checks)
    assert s["worst"] == "risk" and s["risk"] == 4 and s["icon"] == "⛔"   # no rules text is a warning only


def test_rules_pairs_direction_and_digital_timing():
    end = storage.iso(NOW + timedelta(days=5))
    base = {"coin": "BTC", "n": 100, "q": 0, "legs": [], "execution": "taker",
            "contract": {"venue": "polymarket", "kind": TOUCH_DOWN, "level": 55000.0, "window_end": end,
                         "source": "binance_usdt_1m", "title": "BTC 55000", "market_id": "a"}}
    other = {"venue": "kalshi", "kind": TOUCH_DOWN, "level": 55000.0, "window_end": end,
             "source": SRC_CF_TRIMMED, "title": "k", "market_id": "b"}
    safe = by_id(rules.check(dict(base, strategy="cross_venue", other=other), now=NOW))
    assert safe["two_sources"]["lvl"] == "warn" and safe["deadlines"]["lvl"] == "ok"
    # NO closing an hour after YES: a touch in that hour loses both legs (was only "info")
    no_later = dict(other, window_end=storage.iso(NOW + timedelta(days=5, hours=1)))
    def gap(o):
        return by_id(rules.check(dict(base, strategy="cross_venue", other=o), now=NOW))["deadlines"]["lvl"]

    assert gap(no_later) == "risk"
    yes_later = dict(other, window_end=storage.iso(NOW + timedelta(days=4, hours=23)))
    assert gap(yes_later) == "info"
    risky = dict(base, strategy="cross_venue", other=dict(base["contract"], market_id="b"),
                 contract=dict(other, market_id="a"))
    assert by_id(rules.check(risky, now=NOW))["two_sources"]["lvl"] == "risk"
    dig = dict(base, strategy="digital_spread",
               contract=dict(other, venue="kalshi", source="cf_brti_60s_avg", kind=TOUCH_UP),
               option={"venue": "deribit", "opt_type": "call", "strike": 54000,
                       "expiry": storage.iso(NOW + timedelta(days=5, hours=2))},
               short={"venue": "deribit", "opt_type": "call", "strike": 56000, "instrument": "X"})
    ch = by_id(rules.check(dig, now=NOW))
    assert ch["timing"]["lvl"] == "risk" and "120 хв" in ch["timing"]["text"]
    assert ch["margin"]["lvl"] == "warn"


# ---------- settlement facts: fixtures ----------

def test_settle_parsers_on_live_fixtures():
    rows = settle.parse_candles(fx("okx_candles_1h.json"))
    assert len(rows) == 24 and rows == sorted(rows) and all(h >= lo for _, h, lo, _ in rows)
    assert settle.parse_delivery(fx("deribit_delivery.json"))["2026-12-15"] == pytest.approx(44234.57)
    px = settle.parse_exercise(fx("okx_exercise.json"), "BTC-USD-261215-36000-C")
    assert px == pytest.approx(44237.73, abs=0.01)
    assert settle.parse_exercise(fx("okx_exercise.json"), "nope") is None


class FakeOkx:
    """OKX history-candles over a synthetic minute series: any bar, paging by `after`, newest first."""
    T0 = datetime(2026, 12, 10, tzinfo=UTC)

    def __init__(self, minutes: int, dip_at: int, dip: float):
        self.m = []
        for i in range(minutes):
            p = 50000 + 1000 * math.sin(i / 500)
            lo = dip if i == dip_at else p - 5
            self.m.append((int((self.T0 + timedelta(minutes=i)).timestamp() * 1000), p + 5, lo, p))
        self.calls = 0

    def get(self, url, params=None):
        self.calls += 1
        sec = {"1Dutc": 86400, "1H": 3600, "1m": 60}[params["bar"]]
        bars: dict[int, list] = {}
        for t, h, lo, c in self.m:
            k = t - t % (sec * 1000)
            b = bars.setdefault(k, [k, h, lo, c])
            b[1], b[2], b[3] = max(b[1], h), min(b[2], lo), c
        after = int(params["after"])
        out = sorted((b for k, b in bars.items() if k < after), reverse=True)[: int(params["limit"])]
        return {"data": [[str(b[0]), "0", str(b[1]), str(b[2]), str(b[3])] for b in out]}


def test_path_scan_equals_brute_force_over_minutes():
    okx = FakeOkx(6 * 1440, dip_at=3000, dip=47000.0)
    start = FakeOkx.T0 + timedelta(hours=5, minutes=17)
    end = FakeOkx.T0 + timedelta(days=4, hours=3, minutes=41)
    st = settle.Path(okx, "BTC-USDT").scan(start, end, 47500.0, down=True)
    s_ms, e_ms = start.timestamp() * 1000, end.timestamp() * 1000
    inside = [x for x in okx.m if x[0] >= s_ms and x[0] + 60000 <= e_ms]
    assert st["high"] == pytest.approx(max(x[1] for x in inside))
    assert st["low"] == pytest.approx(47000.0)
    assert st["touch_ts"] == FakeOkx.T0 + timedelta(minutes=3000) and st["touch_px"] == 47000.0
    assert okx.calls <= 12                                  # days, then edge hours and minutes only
    none = settle.Path(okx, "BTC-USDT").scan(start, end, 40000.0, down=True)
    assert none["touch_ts"] is None and none["low"] == pytest.approx(47000.0)
    up = settle.Path(okx, "BTC-USDT").scan(start, end, 51000.0, down=False)
    first = next(x for x in inside if x[1] >= 51000.0)
    assert up["touch_ts"].timestamp() * 1000 == first[0]


# ---------- the settlement check ----------

class Src:
    def __init__(self, statuses, path=None, price=None, estimate=False):
        self.st, self.p, self.px, self.est = statuses, path, price, estimate

    def status(self, venue, market_id):
        return self.st[market_id]

    def path(self, coin, start, end, level, down):
        return self.p

    def settle(self, opt, coin):
        return self.px, "Deribit: ціна поставки", self.est


def _closed(db, status, pnl, *, source="auto", opt_days=29, closed=NOW + timedelta(days=30)):
    opp = _opp(opt_days=opt_days)
    plan = plan_of(opp, 1000)
    pid = storage.insert_position(db, opp.key, plan, NOW, "open", source=source)
    storage.update_position(db, pid, status=status, pnl=pnl, now=closed)
    return storage.get_position(db, pid), plan


NO_TOUCH = {"high": 70000.0, "low": 56000.0, "touch_ts": None, "touch_px": None, "source": "OKX BTC-USDT"}


def test_verify_option_expired_before_resolution_pays_its_intrinsic(tmp_path):
    db = storage.connect(tmp_path / "v.db")
    row, plan = _closed(db, "not_touched", None)
    eng = plan["n"] - plan["capital"]                        # the monitor values an expired option at 0
    storage.update_position(db, row["id"], pnl=eng)
    row = storage.get_position(db, row["id"])
    src = Src({plan["contract"]["market_id"]: {"closed": True, "yes_won": False}}, NO_TOUCH, 60000.0)
    v = verify.verify(row, plan, src, NOW + timedelta(days=31))
    # put 65000 settled at 60000: pays q * 5000 — the plan's "not touched" branch understated it
    assert v["pnl_check"] == pytest.approx(plan["n"] + plan["q"] * 5000 - plan["capital"])
    assert v["final"] and v["agree"] is True and v["lvl"] == "ok"
    assert v["path"]["gap"] == pytest.approx((56000 - 55000) / 55000)
    assert any("виплата" in x for x in v["lines"])
    log = verify.run(db, src, NOW + timedelta(days=31))
    assert log and "підтверджено" in log[0]
    r = storage.get_position(db, row["id"])
    assert r["pnl"] == pytest.approx(v["pnl_check"]) and json.loads(r["verify"])["final"]
    assert "перевірка: P&L" in json.loads(r["events"])[-1]["event"]
    assert verify.run(db, src, NOW + timedelta(days=32)) == []           # final: not checked again


def test_verify_false_touch_and_manual_and_waiting(tmp_path):
    db = storage.connect(tmp_path / "v.db")
    row, plan = _closed(db, "touched", -100.0, opt_days=31)
    mid = plan["contract"]["market_id"]
    said_no = Src({mid: {"closed": True, "yes_won": False}}, NO_TOUCH)
    later = NOW + timedelta(days=31)
    v = verify.verify(row, plan, said_no, later)
    assert v["pnl_check"] == pytest.approx(-100.0 + plan["n"])            # NO paid $1 after all
    assert any("розрахувала No" in x for x in v["notes"])

    row2, _ = _closed(db, "closed", 12.5, source="manual", opt_days=31)
    v2 = verify.verify(row2, plan, said_no, later)
    assert v2["pnl_check"] is None and any("Твій" in x for x in v2["lines"])

    wait = Src({mid: {"closed": False, "yes_won": None}}, NO_TOUCH)
    v3 = verify.verify(row, plan, wait, NOW + timedelta(days=30, hours=1))
    assert not v3["final"] and v3["verdict"].startswith("⏳")
    storage.set_verify(db, row["id"], v3)
    r = storage.get_position(db, row["id"])
    assert not verify.due(r, NOW + timedelta(days=30, hours=1, minutes=10))
    assert verify.due(r, NOW + timedelta(days=30, hours=1, minutes=31))
    assert not verify.due(r, NOW + timedelta(days=61))                    # older than 30 days: left alone


def test_verify_touch_lag_and_kalshi_trimmed_mean(tmp_path):
    db = storage.connect(tmp_path / "v.db")
    closed = NOW + timedelta(days=3)
    row, plan = _closed(db, "touched", 40.0, opt_days=31, closed=closed)
    mid = plan["contract"]["market_id"]
    hit = {"high": 60000.0, "low": 54900.0, "touch_ts": closed - timedelta(minutes=10), "touch_px": 54990.0,
           "source": "OKX"}
    t = NOW + timedelta(days=3, hours=1)
    yes, no = {mid: {"closed": True, "yes_won": True}}, {mid: {"closed": True, "yes_won": False}}
    v = verify.verify(row, plan, Src(yes, hit), t)
    assert v["agree"] is True and v["pnl_check"] == pytest.approx(40.0) and v["final"]
    assert any("через 10 хв" in x for x in v["lines"])
    kp = json.loads(json.dumps(plan))
    kp["contract"]["source"] = SRC_CF_TRIMMED
    v2 = verify.verify(row, kp, Src(no, hit), t)
    assert v2["agree"] is None and any("обрізане" in x for x in v2["notes"]) and v2["lvl"] == "ok"
    far = dict(hit, low=50000.0)
    v3 = verify.verify(row, plan, Src(no, far), t)
    assert v3["agree"] is False and v3["lvl"] == "warn"                   # a real mismatch: check by hand


def test_verify_cross_and_digital():
    now = NOW + timedelta(days=6)
    base = {"coin": "BTC", "n": 100.0, "q": 0.01, "capital": 95.0, "min_profit": 5.0, "legs": [],
            "contract": {"venue": "polymarket", "kind": TOUCH_DOWN, "level": 55000.0, "market_id": "a",
                         "window_start": storage.iso(NOW),
                         "window_end": storage.iso(NOW + timedelta(days=5))}}
    row = {"status": "closed", "pnl": 5.0, "opened": storage.iso(NOW), "closed": storage.iso(now),
           "source": "sim", "verify": None}

    class Row(dict):
        def keys(self):
            return super().keys()

    cross = dict(base, strategy="cross_venue", other={"venue": "kalshi", "market_id": "b"})
    src = Src({"a": {"closed": True, "yes_won": True}, "b": {"closed": True, "yes_won": False}}, None)
    v = verify.verify(Row(row), cross, src, now)
    assert v["pnl_check"] == pytest.approx(100 + 100 - 95)               # both legs won: Yes here, No there
    dig = dict(base, strategy="digital_spread", legs=[{"outcome": "NO"}],
               contract=dict(base["contract"], venue="kalshi", kind=TOUCH_UP),
               option={"venue": "deribit", "instrument": "L", "opt_type": "call", "strike": 54000.0,
                       "expiry": storage.iso(NOW + timedelta(days=5))},
               short={"opt_type": "call", "strike": 56000.0})
    v2 = verify.verify(Row(row), dig, Src({"a": {"closed": True, "yes_won": False}}, None, 55500.0), now)
    # NO won: n; the call spread 54000/56000 at 55500 pays q * 1500
    assert v2["pnl_check"] == pytest.approx(100 + 0.01 * 1500 - 95) and v2["final"]


# ---------- the simulation ----------

def test_sim_opens_short_deals_once_and_keeps_quiet(tmp_path):
    db = storage.connect(tmp_path / "s.db")
    long_deal, short_deal = _opp(days=30, opt_days=31), _opp(days=5, opt_days=6)
    assert sim.auto_open(db, [long_deal], NOW, Settings(days_max=7)) == []    # ends in 30 days
    ids = sim.auto_open(db, [short_deal], NOW, Settings(days_max=7))
    assert len(ids) == 1 and sim.auto_open(db, [short_deal], NOW, Settings(days_max=7)) == []
    row = storage.sim_positions(db)[0]
    plan = json.loads(row["plan"])
    assert plan["capital"] == pytest.approx(short_deal.capital)          # the whole signal
    assert storage.all_positions(db) == []                               # not mixed with the auto paper
    paper = PaperExecutor(db, capital=1000)

    class R:
        contracts, options, spots = [], [], {"BTC": 54000.0}

    v = FakeVenues([], [], {}, {}, {short_deal.contract.market_id: {"closed": True, "yes_won": True,
                                                                     "yes_bid": None}})
    assert paper.monitor(R, v, NOW + timedelta(days=1)) == []            # no Telegram alert
    assert paper.sim and "ТОРКНУЛОСЬ" in paper.sim[0]
    s = sim.summary(storage.sim_positions(db))
    assert s["closed"] == 1 and s["touched"] == 1 and s["by"]["reverse_hedge"]["n"] == 1
    html = sim.page(db, NOW + timedelta(days=1))
    assert "Умови угоди" in html and "Закриті" in html and "Рішення і виконання — вручну" in html


def test_pages_show_conditions_and_checks(tmp_path):
    db = storage.connect(tmp_path / "p.db")
    opp = _opp()
    res = SimpleNamespace(started=NOW, opportunities=[opp], cross=[], digital=[], ladder=[], rejected=[],
                          stats={}, health={}, spots={"BTC": 60000.0})
    storage.save_run(db, res)
    text = "Binance 1-minute candle Low equal to or less than 55,000"
    storage.save_rules(db, {opp.contract.key: text}, NOW)
    html = render(db)
    assert "sim.html" in html and "Умови і правила" in html
    assert "Текст правил збігається" in html                             # the stored text was found
    stored = storage.run_opportunities(db, storage.last_run(db)["id"])[0]
    assert "rules" not in stored["contract"]                             # not repeated in every run
    storage.cache_deals(db, [(opp.anchor, opp.key, plan_of(opp, opp.capital))], NOW)
    PaperExecutor(db).open_manual(plan_of(opp, opp.capital), opp.key, NOW, None, 500.0, "c1")
    ch = trade.checks(db, NOW)
    assert opp.anchor in ch and ch[opp.anchor]["checks"]
    pk = next(k for k in ch if k.startswith("p"))
    assert ch[pk]["verify"] is None and ch[pk]["checks"]
    assert "loadChecks" in trade.page(trade.data(db, NOW))


def test_navigation_is_shared_by_all_pages(tmp_path):
    db = storage.connect(tmp_path / "n.db")
    opp = _opp()
    res = SimpleNamespace(started=NOW, opportunities=[opp], cross=[], digital=[], ladder=[], rejected=[],
                          stats={}, health={}, spots={"BTC": 60000.0})
    storage.save_run(db, res)
    n = nav.counts(db)
    assert n == {"deals": 1, "mine": 0, "sim": 0}
    pages = {"deals": render(db), "mine": trade.page(trade.data(db, NOW)), "sim": sim.page(db, NOW)}
    for active, html in pages.items():
        assert html.count("class=topnav") == 1 and html.count("class=botnav") == 1
        on = [k for k, href, *_ in nav.TABS if f"class='t on' href='{href}'" in html]
        assert on == [active]                                             # exactly one tab is current
        assert "sim.html" in html and "trade.html" in html
    assert "<b class=cnt>1</b>" in pages["deals"]                         # the deals count
    assert "id=sec-hedge" in pages["deals"] and "href='#sec-hedge'" in pages["deals"]
    assert "href='#sec-open'" in pages["sim"]


TOUCH = {"high": 70000.0, "low": 54000.0, "touch_ts": NOW + timedelta(days=28), "touch_px": 54900.0,
         "source": "OKX BTC-USDT"}


def test_verify_late_touch_after_option_expiry_counts_its_settlement(tmp_path):
    """#188, #189: the market left the scan, the touch was booked after the option had expired, at a 0
    bid. The option paid its settlement value: the checked P&L counts it (an older final check is redone)."""
    db = storage.connect(tmp_path / "v.db")
    row, plan = _closed(db, "touched", None)                 # option expires day 29, booked day 30
    storage.update_position(db, row["id"], pnl=-plan["capital"])
    storage.set_verify(db, row["id"], {"ts": storage.iso(NOW), "final": True, "verdict": "✅"})  # version 1
    src = Src({plan["contract"]["market_id"]: {"closed": True, "yes_won": True}}, TOUCH, 54000.0)
    log = verify.run(db, src, NOW + timedelta(days=31))
    assert log
    r = storage.get_position(db, row["id"])
    assert r["pnl"] == pytest.approx(plan["q"] * (65000 - 54000) - plan["capital"])
    assert json.loads(r["verify"])["ver"] == verify.VERSION


def test_verify_option_never_bought_is_not_paid(tmp_path):
    """One leg filled (the bet only): no option was held, so none pays at expiry."""
    db = storage.connect(tmp_path / "v.db")
    row, plan = _closed(db, "not_touched", None)
    plan["filled"] = {"bet": True, "opt": False}
    bet = plan["legs"][0]["est_cost_usd"] + plan["legs"][0]["est_fee_usd"]
    storage.update_plan(db, row["id"], plan)
    storage.update_position(db, row["id"], pnl=plan["n"] - bet)
    row = storage.get_position(db, row["id"])
    src = Src({plan["contract"]["market_id"]: {"closed": True, "yes_won": False}}, NO_TOUCH, 60000.0)
    v = verify.verify(row, plan, src, NOW + timedelta(days=31))
    assert v["pnl_check"] == pytest.approx(plan["n"] - bet)


def test_verify_again_gives_the_same_pnl(tmp_path):
    """A false touch adds $1 x n once: checking again starts from the screener's own P&L, not from the
    corrected one (a re-check of #88, #196 would have added it a second time)."""
    db = storage.connect(tmp_path / "v.db")
    row, plan = _closed(db, "touched", -300.0)
    src = Src({plan["contract"]["market_id"]: {"closed": True, "yes_won": False}}, NO_TOUCH, 60000.0)
    verify.run(db, src, NOW + timedelta(days=31))
    first = storage.get_position(db, row["id"])["pnl"]
    assert first == pytest.approx(-300.0 + plan["n"])
    v = json.loads(storage.get_position(db, row["id"])["verify"])
    storage.set_verify(db, row["id"], v | {"ver": 1})              # an older version: checked again
    verify.run(db, src, NOW + timedelta(days=32))
    assert storage.get_position(db, row["id"])["pnl"] == pytest.approx(first)


def test_failing_check_backs_off_and_frees_the_slots(tmp_path):
    """A check that raises waits RECHECK_MIN before it is tried again, so a few broken positions cannot
    take all `limit` slots of every scan while the others are never checked."""
    db = storage.connect(tmp_path / "f.db")
    (old, plan), (new, _) = (_closed(db, "not_touched", 50.0),
                             _closed(db, "not_touched", 50.0, closed=NOW + timedelta(days=30, hours=1)))

    class Boom(Src):
        def status(self, venue, market_id):
            raise RuntimeError("venue down")

    ok = Src({plan["contract"]["market_id"]: {"closed": True, "yes_won": False}}, NO_TOUCH, 60000.0)
    t = NOW + timedelta(days=31)
    assert verify.run(db, Boom({}), t, limit=1) == [f"#{new['id']}: перевірка не вдалась: venue down"]
    log = verify.run(db, ok, t + timedelta(minutes=5), limit=1)
    assert log[0].startswith(f"#{old['id']}:") and "не вдалась" not in log[0]   # the failed one waits
    log = verify.run(db, ok, t + timedelta(minutes=40), limit=1)
    assert log[0].startswith(f"#{new['id']}:")                                 # retried after RECHECK_MIN
