"""PC feed for Bybit/Binance: contracts handoff, collection, git push, and the cloud scan reading it."""

import json
import subprocess
from dataclasses import asdict
from datetime import timedelta

import pytest
from test_crypto_arb import NOW, contract, option

from crypto_arb import feed as feedmod
from crypto_arb.config import Config, Filters
from crypto_arb.engine import scan
from crypto_arb.feed import Feed, collect, contracts_doc, load_contracts, push, write_contracts
from crypto_arb.http import VenueUnavailable
from crypto_arb.models import Level, contract_from_dict, option_from_dict
from crypto_arb.venues import LiveVenues


def cfg(**kw):
    return Config(coins={"BTC": {"bybit": "BTC", "binance": "BTC"}}, venues={}, filters=Filters(**kw),
                  execution="taker")


def test_models_roundtrip_through_json():
    c, o = contract(), option(venue="bybit")
    c2 = contract_from_dict(json.loads(json.dumps(asdict(c), default=str)))
    o2 = option_from_dict(json.loads(json.dumps(asdict(o), default=str)))
    assert c2 == c and o2 == o


def test_contracts_file_roundtrip(tmp_path):
    p = tmp_path / "contracts.json"
    write_contracts(p, [contract()], {"BTC": 60000.0}, NOW)
    cs, spots = load_contracts(None, str(p))
    assert cs == [contract()] and spots == {"BTC": 60000.0}
    assert contracts_doc([], {}, NOW)["contracts"] == []


def test_collect_keeps_hedging_options_and_books_candidates(monkeypatch):
    good, far = option(venue="bybit"), option(venue="bybit", strike=200000)
    monkeypatch.setitem(feedmod.FETCH, "bybit", lambda h, coin, spec, cache: [good, far])

    def blocked(h, coin, spec, cache):
        raise VenueUnavailable("eapi.binance.com: HTTP 451")

    monkeypatch.setitem(feedmod.FETCH, "binance", blocked)
    monkeypatch.setitem(feedmod.ASKS, "bybit", lambda h, o: [Level(900.0, 5.0)])
    doc = collect(cfg(), None, [contract()], {"BTC": 60000.0}, NOW)
    assert [o["instrument"] for o in doc["options"]] == [good.instrument]   # strike 200k is filtered out
    assert doc["books"] == {good.key: [[900.0, 5.0]]}
    assert doc["health"]["bybit"]["ok"] and not doc["health"]["binance"]["ok"]


def test_push_to_local_bare_repo(tmp_path):
    bare = tmp_path / "remote.git"
    subprocess.run(["git", "init", "-q", "--bare", str(bare)], check=True)
    push({"ts": NOW.isoformat(), "options": [], "books": {}}, str(bare))
    push({"ts": (NOW + timedelta(minutes=10)).isoformat(), "options": [], "books": {}}, str(bare))
    out = subprocess.run(["git", "--git-dir", str(bare), "show", "feed:feed.json"], capture_output=True,
                         text=True, check=True).stdout
    assert json.loads(out)["ts"].startswith("2026-12-14T12:10")
    log = subprocess.run(["git", "--git-dir", str(bare), "rev-list", "--count", "feed"], capture_output=True,
                         text=True, check=True).stdout
    assert log.strip() == "1"            # force-pushed single commit: the branch never grows


def _feed_doc(minutes_old):
    o = option(venue="bybit")
    return {"ts": (NOW - timedelta(minutes=minutes_old)).isoformat(),
            "health": {"bybit": {"ok": True, "n": 1, "error": ""}},
            "options": [json.loads(json.dumps(asdict(o), default=str))],
            "books": {o.key: [[900.0, 50.0]]}}


class NoHttp:
    calls = 0

    def get(self, *a, **k):
        raise AssertionError("no network in this test")


def test_live_venues_serve_fresh_feed_and_scan_prices_it(monkeypatch):
    c = contract()
    v = LiveVenues(cfg(), http=NoHttp(), feed=Feed(_feed_doc(5), NOW), direct_feed_venues=False)
    monkeypatch.setattr(v, "contracts", lambda coin, spec, health: [c])
    monkeypatch.setattr(v, "spots", lambda coins: {"BTC": 60000.0})
    monkeypatch.setattr(v, "book", lambda contract_: ([Level(0.87, 2000)], []))
    res = scan(cfg(), v, NOW)
    assert res.health["bybit"]["via"] == "pc-feed" and res.health["bybit"]["n"] == 1
    assert not res.health["binance"]["ok"]
    (opp,) = res.opportunities
    assert opp.option.venue == "bybit"
    assert any("з ПК, 5 хв" in n for n in opp.notes)


@pytest.mark.parametrize(("feed", "msg"), [(None, "ні фіду з ПК"), (60, "застарів (60 хв)"),
                                         (-120, "майбутнім (120 хв)")])   # PC clock 2 h fast: not fresh
def test_stale_or_missing_feed_reported_without_calling_blocked_api(feed, msg):
    f = Feed(_feed_doc(feed), NOW) if feed else None
    v = LiveVenues(cfg(), http=NoHttp(), feed=f, direct_feed_venues=False)
    health = {}
    assert v.options("BTC", {"bybit": "BTC"}, health) == []
    assert msg in health["bybit"]["error"]


def test_feed_load_missing_or_broken(tmp_path):
    assert Feed.load(tmp_path / "none.json") is None
    (tmp_path / "bad.json").write_text("{not json")
    assert Feed.load(tmp_path / "bad.json") is None


def test_relay_carries_only_bybit_and_binance():
    """GitHub's US runners reach Bybit/Binance public market data through the EU relay (relay/): the full
    URL goes in ?u=, the shared token in a header; every other venue is called directly."""
    import httpx  # noqa: PLC0415

    from crypto_arb.http import Http, VenueUnavailable  # noqa: PLC0415

    seen = []

    def handler(req):
        seen.append((req.url.host, dict(req.url.params), req.headers.get("x-relay-token")))
        return httpx.Response(200, json={"ok": 1})

    h = Http(min_interval=0, relay="https://relay.example/api/get", relay_token="t")
    h.client = httpx.Client(transport=httpx.MockTransport(handler))
    h.get("https://api.bybit.com/v5/market/tickers", {"category": "option", "baseCoin": "BTC"})
    h.get("https://www.deribit.com/api/v2/public/x")
    want = "https://api.bybit.com/v5/market/tickers?category=option&baseCoin=BTC"
    assert seen[0] == ("relay.example", {"u": want}, "t")
    assert seen[1][0] == "www.deribit.com" and seen[1][2] is None
    h.get("https://eapi.binance.com/eapi/v1/depth?symbol=X", {"limit": 5})     # a query already in the URL
    assert seen[2][1] == {"u": "https://eapi.binance.com/eapi/v1/depth?symbol=X&limit=5"}
    refused = httpx.MockTransport(lambda req: httpx.Response(400, text="not allowed"))
    h.client = httpx.Client(transport=refused)
    with pytest.raises(VenueUnavailable, match="via relay: HTTP 400"):
        h.get("https://api.bybit.com/v5/market/x")


def test_live_bybit_first_then_the_pc_feed():
    calls = []

    class Blocked(NoHttp):
        relay = "https://relay.example"

        def via_relay(self, host):
            return True

        def get(self, url, params=None):
            calls.append(url)
            from crypto_arb.http import VenueUnavailable  # noqa: PLC0415

            raise VenueUnavailable("api.bybit.com via relay: HTTP 403")

    f = Feed(_feed_doc(5), NOW)
    v = LiveVenues(cfg(), http=Blocked(), feed=f, direct_feed_venues=True)
    health = {}
    got = v.options("BTC", {"bybit": "BTC"}, health)
    assert calls and got and health["bybit"]["via"] == "pc-feed"     # relay refused: the fresh feed is used
