"""Settlement parsers (real-shaped fixtures), Kalshi historical fallback and settle_markets. Offline."""

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx

from hedge_scanner import storage
from hedge_scanner.collectors.http import HttpClient
from hedge_scanner.collectors.kalshi import KalshiClient, parse_settlement
from hedge_scanner.collectors.polymarket import parse_event_settlements, parse_market_settlement
from hedge_scanner.history import settle_markets
from hedge_scanner.models import Quote

FX = Path(__file__).parent / "fixtures"
NOW = datetime(2026, 12, 4, 12, 0, tzinfo=UTC)


def load(name):
    return json.loads((FX / name).read_text(encoding="utf-8"))


def test_kalshi_parse_settlement_live_and_historical():
    d = load("real_kalshi_settled.json")
    assert parse_settlement(d["historical"]) == ("yes", "2026-01-02T00:20:46.207975Z")
    results = [parse_settlement(x)[0] for x in d["live_settled"]]
    assert results == ["no", "yes"]
    assert parse_settlement({"market": {"status": "active", "result": ""}}) is None
    assert parse_settlement(None) is None


def test_pm_parse_settlements_real_closed_event():
    ev = load("real_pm_closed_event.json")[0]
    res = parse_event_settlements(ev)
    assert res["643428"] == ("yes", "2025-12-17T08:05:40+00:00")    # New York Knicks won the NBA Cup
    assert res["643409"][0] == "no"
    assert parse_market_settlement({"closed": False, "outcomePrices": '["1","0"]'}) is None
    assert parse_market_settlement({"closed": True, "outcomePrices": '["0.5","0.5"]'})[0] == "void"
    assert parse_market_settlement({"closed": True, "outcomePrices": '["0.7","0.3"]'}) is None


def _ks(routes: dict[str, tuple[int, dict]]) -> KalshiClient:
    calls = []

    def handler(req: httpx.Request) -> httpx.Response:
        calls.append(req.url.path)
        code, body = routes.get(req.url.path, (404, {"error": {"code": "not_found"}}))
        return httpx.Response(code, json=body)

    c = KalshiClient(HttpClient("https://k.test/trade-api/v2", transport=httpx.MockTransport(handler),
                                sleep=lambda s: None))
    c.calls = calls
    return c


def test_kalshi_market_falls_back_to_historical():
    d = load("real_kalshi_settled.json")
    t = "KXNCAAFGAME-26JAN01ALAIND-IND"
    ks = _ks({f"/trade-api/v2/historical/markets/{t}": (200, d["historical"])})
    assert ks.market(t)["result"] == "yes"
    assert ks.calls == [f"/trade-api/v2/markets/{t}", f"/trade-api/v2/historical/markets/{t}"]
    live = d["live_settled"][0]
    lt = live["market"]["ticker"]
    ks2 = _ks({f"/trade-api/v2/markets/{lt}": (200, live)})
    assert ks2.market(lt)["result"] == "no" and len(ks2.calls) == 1
    assert _ks({}).market("NOPE") is None


class FakeKs:
    def __init__(self, by_ticker):
        self.by_ticker, self.asked = by_ticker, []

    def market(self, t):
        self.asked.append(t)
        return self.by_ticker.get(t)


class FakePm:
    def __init__(self, event):
        self.event, self.asked = event, []

    def event_by_slug(self, slug):
        self.asked.append(slug)
        return self.event

    def market(self, mid):
        raise AssertionError("slug known: no per-market calls")


def test_settle_markets_writes_results_once(tmp_path):
    con = storage.connect(tmp_path / "s.db")
    tid = storage.upsert_tournament(con, {"name": "NBA Cup 2025", "pm_slug": "nba-cup-winner-164"})
    q = Quote(0.5, 0.52)
    storage.save_snapshot(con, "polymarket", "643428", "outright", None, q, NOW, tournament_id=tid)
    storage.save_snapshot(con, "polymarket", "643409", "outright", None, q, NOW, tournament_id=tid)
    storage.save_snapshot(con, "polymarket", "999", "outright", None, q, NOW, tournament_id=tid)  # still open
    storage.save_snapshot(con, "kalshi", "KX-OLD", "match", None, q, NOW, starts_at=NOW - timedelta(days=300))
    storage.save_snapshot(con, "kalshi", "KX-FUT", "match", None, q, NOW, starts_at=NOW + timedelta(days=1))
    d = load("real_kalshi_settled.json")
    ks = FakeKs({"KX-OLD": d["historical"]["market"]})
    pm = FakePm(load("real_pm_closed_event.json")[0])
    counts = settle_markets(con, pm, ks, now=NOW)
    assert counts["kalshi"] == 1 and counts["polymarket"] == 2
    assert ks.asked == ["KX-OLD"]              # future match not queried
    assert pm.asked == ["nba-cup-winner-164"]  # one event call for the tournament
    rows = dict(con.execute("SELECT m.market_id, r.result FROM market_results r "
                            "JOIN markets m ON m.id = r.market_pk").fetchall())
    assert rows == {"643428": "yes", "643409": "no", "KX-OLD": "yes"}
    ks.asked.clear()
    settle_markets(con, pm, ks, now=NOW)
    assert ks.asked == []                      # settled markets are not asked again


def test_pm_settlement_reads_outcome_order_and_resolution_status():
    # review L4: outcomes order and closed-but-unresolved markets
    swapped = {"closed": True, "outcomes": '["No","Yes"]', "outcomePrices": '["1","0"]'}
    assert parse_market_settlement(swapped)[0] == "no"
    assert parse_market_settlement({"closed": True, "outcomes": '["Up","Down"]',
                                    "outcomePrices": '["1","0"]'}) is None
    assert parse_market_settlement({"closed": True, "outcomePrices": '["0.995","0.005"]'}) is None
    assert parse_market_settlement({"closed": True, "umaResolutionStatus": "proposed",
                                    "outcomePrices": '["1","0"]'}) is None
    assert parse_market_settlement({"closed": True, "umaResolutionStatus": "resolved",
                                    "outcomes": '["Yes","No"]', "outcomePrices": '["1","0"]'})[0] == "yes"
