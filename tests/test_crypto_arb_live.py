"""Live re-pricing in the page (live.py): the JavaScript gives the scan's own numbers on the same books."""

import json
import shutil
import subprocess
from dataclasses import replace
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
from test_crypto_arb import NOW, contract, option

from crypto_arb import export, live, nav, storage
from crypto_arb.config import Config, Filters
from crypto_arb.cross import price_cross
from crypto_arb.engine import price_pair
from crypto_arb.export import render
from crypto_arb.models import Level

node = pytest.mark.skipif(not shutil.which("node"), reason="node is not installed")
F = Filters(min_profit_usd=0, min_apr=0, min_capital_usd=0)


def js(spec, x, y):
    args = ",".join(json.dumps(v) for v in (spec, x, y))
    code = live.MATH + f"console.log(JSON.stringify(LV.price({args})))"
    return json.loads(subprocess.run(["node", "-e", code], capture_output=True, text=True, check=True).stdout)


def rows(levels):
    return [[lv.price, lv.size] for lv in levels]


@node
@pytest.mark.parametrize("venue", ["polymarket", "kalshi"])
@pytest.mark.parametrize("mode", ["taker", "maker"])
def test_hedge_matches_the_scan(venue, mode):
    c = contract(venue=venue, yes_bid=0.13, yes_ask=0.14)
    c.volume_24h_usd = 50_000.0
    o = option(ask=400, bid=380)
    no, oa = [Level(0.87, 900), Level(0.88, 4000)], [Level(400.0, 0.3), Level(420.0, 5.0)]
    opp, why = price_pair(c, o, no, oa, 70000.0, F, NOW, mode)
    assert opp, why
    s = live.spec(opp.to_dict())
    got = js(s, rows(no), rows(oa))["full"]
    assert got["n"] == pytest.approx(opp.n_contracts) and got["cap"] == pytest.approx(opp.capital, abs=0.01)
    assert got["A"] == pytest.approx(opp.profit_not_touched, abs=0.01)
    assert got["B"] == pytest.approx(opp.profit_touched, abs=0.01)
    assert got["g"] == pytest.approx(opp.min_profit, abs=0.01)
    assert got["rest"] is (mode == "maker")
    worse = js(s, rows(no), [[a[0] + 100, a[1]] for a in rows(oa)])["full"]          # the option got dearer
    assert worse["g"] == pytest.approx(opp.min_profit - 100 * opp.option_qty, rel=0.05)


@node
def test_pair_matches_the_scan_and_a_thin_book_offers_a_smaller_size():
    pm, ks = contract(venue="polymarket", yes_bid=0.29, yes_ask=0.30), contract(venue="kalshi", yes_bid=0.36,
                                                                                yes_ask=0.38)
    cfg = Config(coins={}, venues={}, filters=F, execution="taker")
    ya, na = [Level(0.30, 500), Level(0.31, 300)], [Level(0.64, 400), Level(0.65, 600)]
    opp = price_cross(pm, ks, ya, na, cfg, NOW)
    s = live.spec(opp.to_dict())
    got = js(s, rows(ya), rows(na))
    assert got["full"]["g"] == pytest.approx(opp.min_profit, abs=0.01)
    thin = js(s, [[0.30, 100]], rows(na))
    assert thin["full"] is None and thin["best"]["n"] == 100 and thin["best"]["g"] > 0
    gone = js(s, [[0.40, 5000]], rows(na))
    assert gone["best"]["g"] < 0                                     # "not profitable now"


@node
def test_a_smaller_order_can_guarantee_more_than_the_plan():
    """29.12 (HYPE): 440 options up to .35 earned $5; the first level alone earned the same on a quarter."""
    c, o = contract(venue="kalshi", yes_bid=0.13, yes_ask=0.14), option(ask=400, bid=380)
    no, oa = [Level(0.87, 9000)], [Level(400.0, 0.3), Level(420.0, 5.0)]
    opp, _ = price_pair(c, o, no, oa, 70000.0, F, NOW, "taker")
    s = live.spec(opp.to_dict())
    r = js(s, rows(no), [[400.0, 0.3], [3000.0, 5.0]])
    assert r["best"]["q"] == pytest.approx(0.3) and r["best"]["g"] > r["full"]["g"]


def test_page_embeds_live_data_safely(tmp_path, monkeypatch):
    monkeypatch.delenv("RELAY_URL", raising=False)
    c, o = contract(), option(ask=400, bid=380)
    c = replace(c, no_token="</script>1")
    opp, _ = price_pair(c, o, [Level(0.87, 900)], [Level(400.0, 5.0)], 70000.0, F, NOW, "taker")
    db = storage.connect(tmp_path / "a.db")
    storage.save_run(db, SimpleNamespace(started=datetime.now(UTC), stats={}, health={}, spots={},
                                         opportunities=[opp], cross=[], rejected=[]))
    page = render(db)
    data = page.split("id=livedata data-relay=''>")[1].split("</script>")[0]
    assert json.loads(data)[0]["id"] == opp.anchor and "\\u003c/script>1" in data
    assert "id=livebar" in page and "Адреса для Kalshi" in page


def test_only_the_relay_host_reaches_the_page(monkeypatch):
    monkeypatch.setenv("RELAY_URL", "https://u:secret@relay.example.app/api/get?token=secret")
    monkeypatch.setenv("RELAY_TOKEN", "secret")
    html = live.block([]) + live.status() + live.script()
    assert "data-relay='https://relay.example.app'" in html and "secret" not in html
    assert "<button" not in live.status()                       # nothing left to enter
    monkeypatch.setenv("RELAY_URL", "http://relay.example.app")
    assert live.relay_origin() == "" and "<button" in live.status()


def test_the_published_relay_beats_an_address_kept_in_the_browser():
    """29.12: "Kalshi не відповідає", the relay answered 200: an address kept in the browser went first,
    and the button to correct it was gone."""
    line = next(x for x in live.PAGE.splitlines() if "relay=()=>" in x)
    assert line.index("dataset.relay") < line.index("localStorage.getItem(KEY)")


def test_page_is_never_reloaded_on_a_timer():
    """29.12 (owner): the numbers and the list change in place; the one reload is for a new page code."""
    assert "location.reload" not in export.JS and "300000" not in export.JS
    assert live.PAGE.count("location.reload") == 1 and "dataset.v!==" in live.PAGE
    assert "window.secSpy" in nav.JS
    assert live.version("a") != live.version("b")


def test_an_opened_deal_keeps_to_the_frame():
    """29.12 (owner): order books ran out of their boxes; on a phone their rows had wrong labels."""
    assert ".detin{width:calc(100cqw - 32px)" in export.CSS and "container-type:inline-size" in export.CSS
    row = export._row("<td>x</td>", "BOOKS", 1)
    assert "<div class=detin>BOOKS</div></td></tr>" in row
    assert "r.closest('table')!==t" in nav.JS and ".mob .detin{width:auto" in nav.CSS
