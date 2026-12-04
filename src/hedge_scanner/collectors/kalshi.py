"""Kalshi Trade API v2 collector (public market data needs no auth). Read-only.

Base: https://api.elections.kalshi.com/trade-api/v2
Verified against real responses captured 2026-12-03 (tests/fixtures/real_kalshi_*.json):
  GET /series?category=Sports
  GET /events?series_ticker=<SERIES>&status=open
  GET /markets?series_ticker=<SERIES>&status=open        (outrights, e.g. KXNCAAF, KXNBACUP)
  GET /markets?event_ticker=<EVENT>                      (one match, one market per side)
  GET /markets/<ticker>   (404 -> /historical/markets/<ticker>)  -> {"market": {status, result}}
  GET /markets/<ticker>/orderbook                       -> {"orderbook_fp": {"yes_dollars", "no_dollars"}}
  GET /series/<S>/markets/<T>/candlesticks?start_ts&end_ts&period_interval=1|60|1440

Tournament -> series (checked 2026-12-03):
  CFP:      outright KXNCAAF,    matches KXNCAAFGAME
  NBA Cup:  outright KXNBACUP,   matches KXNBAGAME
  AO men:   outright KXAOMEN,    matches KXATPMATCH   (no open markets before the draw)
  AO women: outright KXAOWOMEN,  matches KXWTAMATCH
  PDC WC:   outright KXPDCDARTS, matches KXDARTSMATCH

Prices: new API returns dollar strings (`yes_bid_dollars`), older one integer cents (`yes_bid`).
`_price` handles both and returns a probability. Orderbook arrays are [price, size] ascending:
best YES bid = last of yes_dollars; best YES ask = 1 - last of no_dollars.
"""

from __future__ import annotations

from datetime import datetime

import httpx

from ..models import MatchMarket, OutrightMarket, Quote, Venue
from .http import HttpClient
from .polymarket import fillable_shares

BASE = "https://api.elections.kalshi.com/trade-api/v2"


def _price(m: dict, field: str) -> float | None:
    dollars = m.get(f"{field}_dollars")
    if dollars not in (None, ""):
        v = float(dollars)
        return v if v > 0 else None
    raw = m.get(field)
    if raw in (None, ""):
        return None
    v = float(raw)
    if v > 1:  # cents
        v /= 100.0
    return v if v > 0 else None


def parse_quote(m: dict) -> Quote:
    liq = m.get("liquidity_dollars") or m.get("liquidity")
    return Quote(
        bid=_price(m, "yes_bid"),
        ask=_price(m, "yes_ask"),
        last=_price(m, "last_price"),
        liquidity_usd=float(liq) if liq not in (None, "") else None,
    )


def _side(m: dict) -> str:
    return (m.get("yes_sub_title") or m.get("subtitle") or m.get("title") or m.get("ticker", "")).strip()


def _active(m: dict) -> bool:
    return m.get("status", "active") in ("active", "open", "initialized")


def parse_outrights(markets: list[dict], tournament: str) -> list[OutrightMarket]:
    return [
        OutrightMarket(
            venue=Venue.KALSHI,
            tournament=tournament,
            participant=_side(m),
            quote=parse_quote(m),
            market_id=m.get("ticker", ""),
            url=f"https://kalshi.com/markets/{m.get('event_ticker', '').split('-')[0].lower()}",
            closes_at=_dt(m.get("close_time")),
        )
        for m in markets
        if _active(m)
    ]


def parse_match(markets: list[dict], title: str | None = None) -> list[MatchMarket]:
    """A head-to-head event has one market per side; pair them to fill `opponent`."""
    sides = [_side(m) for m in markets]
    out = []
    for m, side in zip(markets, sides, strict=True):
        opp = next((s for s in sides if s != side), None)
        out.append(
            MatchMarket(
                venue=Venue.KALSHI,
                event_id=m.get("event_ticker", ""),
                market_id=m.get("ticker", ""),
                participant=side,
                opponent=opp,
                quote=parse_quote(m),
                starts_at=_dt(m.get("occurrence_datetime") or m.get("expected_expiration_time")),
                title=title,
            )
        )
    return out


def group_matches(markets: list[dict]) -> list[list[MatchMarket]]:
    """Group a flat /markets?series_ticker=<match series> list into per-event pairs."""
    by_event: dict[str, list[dict]] = {}
    for m in markets:
        if _active(m):
            by_event.setdefault(m.get("event_ticker", ""), []).append(m)
    return [parse_match(ms) for ms in by_event.values() if len(ms) >= 2]


def parse_orderbook(data: dict) -> tuple[list[tuple[float, float]], list[tuple[float, float]]]:
    """Return (yes_bids, yes_asks) as [(price, size)] best-first, prices as probabilities."""
    ob = data.get("orderbook_fp") or data.get("orderbook") or {}

    def levels(key_dollars: str, key_cents: str) -> list[tuple[float, float]]:
        if ob.get(key_dollars):
            return [(float(p), float(s)) for p, s in ob[key_dollars]]
        return [(float(p) / 100.0, float(s)) for p, s in (ob.get(key_cents) or [])]

    yes = levels("yes_dollars", "yes")
    no = levels("no_dollars", "no")
    yes_bids = sorted(yes, reverse=True)
    yes_asks = sorted((round(1.0 - p, 6), s) for p, s in no)
    return yes_bids, yes_asks


def yes_ask_depth(yes_asks: list[tuple[float, float]], slippage: float = 0.01) -> tuple[float, float]:
    """YES contracts buyable within `slippage` of the best YES ask (a match bet), and avg price.

    `yes_asks` best-first as returned by parse_orderbook()[1]. Fees are not included.
    """
    return fillable_shares(yes_asks, slippage)


def parse_candles(data: dict) -> list[dict]:
    """Flatten candlesticks into {ts, bid, ask, price} with probabilities (None if empty)."""
    out = []
    for c in data.get("candlesticks", []):
        def g(block: str, field: str = "close", c: dict = c) -> float | None:
            v = (c.get(block) or {}).get(f"{field}_dollars")
            return float(v) if v not in (None, "") else None
        out.append({"ts": int(c["end_period_ts"]), "bid": g("yes_bid"), "ask": g("yes_ask"),
                    "price": g("price", "mean") or g("price")})
    return out


SETTLED_STATUSES = ("settled", "finalized", "determined")


def parse_settlement(data: dict | None) -> tuple[str, str | None] | None:
    """(result, settled_at) of a settled market, else None.

    Accepts GET /markets/{ticker} or /historical/markets/{ticker} ({"market": {...}}) or the market
    itself. result is 'yes'/'no' (or 'void' if Kalshi reports it); settled_at is settlement_ts.
    """
    m = (data or {}).get("market", data) or {}
    result = (m.get("result") or "").lower()
    if m.get("status") not in SETTLED_STATUSES or result not in ("yes", "no", "void"):
        return None
    return result, m.get("settlement_ts") or m.get("close_time")


def _dt(s: str | None) -> datetime | None:
    return datetime.fromisoformat(s.replace("Z", "+00:00")) if s else None


class KalshiClient:
    def __init__(self, http: HttpClient | None = None):
        self._http = http or HttpClient(BASE)

    def _paged(self, path: str, key: str, params: dict, max_pages: int = 20) -> list[dict]:
        items, cursor = [], None
        for _ in range(max_pages):
            p = dict(params, limit=200, **({"cursor": cursor} if cursor else {}))
            data = self._http.get_json(path, p)
            items += data.get(key, []) or []
            cursor = data.get("cursor")
            if not cursor:
                break
        return items

    def markets(self, *, series_ticker: str | None = None, event_ticker: str | None = None,
                status: str | None = "open") -> list[dict]:
        params = {k: v for k, v in {"series_ticker": series_ticker, "event_ticker": event_ticker,
                                    "status": status}.items() if v}
        return self._paged("/markets", "markets", params)

    def events(self, series_ticker: str, status: str | None = "open") -> list[dict]:
        params = {"series_ticker": series_ticker}
        if status:
            params["status"] = status
        return self._paged("/events", "events", params)

    def series(self, category: str = "Sports") -> list[dict]:
        return self._http.get_json("/series", {"category": category}).get("series", [])

    def outrights(self, series_ticker: str, tournament: str) -> list[OutrightMarket]:
        return parse_outrights(self.markets(series_ticker=series_ticker), tournament)

    def match(self, event_ticker: str) -> list[MatchMarket]:
        return parse_match(self.markets(event_ticker=event_ticker, status=None))

    def open_matches(self, series_ticker: str) -> list[list[MatchMarket]]:
        return group_matches(self.markets(series_ticker=series_ticker))

    def market(self, ticker: str) -> dict | None:
        """One market by ticker; markets settled before Kalshi's archive cutoff (~2026-10) are only
        under /historical/markets/{ticker} (the live endpoint answers 404)."""
        try:
            return self._http.get_json(f"/markets/{ticker}").get("market")
        except httpx.HTTPStatusError as e:
            if e.response.status_code != 404:
                raise
        try:
            return self._http.get_json(f"/historical/markets/{ticker}").get("market")
        except httpx.HTTPStatusError as e:
            if e.response.status_code == 404:
                return None
            raise

    def orderbook(self, ticker: str):
        return parse_orderbook(self._http.get_json(f"/markets/{ticker}/orderbook"))

    def candles(self, series_ticker: str, ticker: str, start_ts: int, end_ts: int,
                period: int = 60) -> list[dict]:
        data = self._http.get_json(f"/series/{series_ticker}/markets/{ticker}/candlesticks",
                                   {"start_ts": start_ts, "end_ts": end_ts, "period_interval": period})
        return parse_candles(data)
