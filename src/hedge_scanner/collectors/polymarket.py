"""Polymarket collectors (public, no auth): Gamma (events/markets) and CLOB (book, history).

Verified against real responses captured 2026-12-03 (tests/fixtures/real_pm_*.json):
  GET https://gamma-api.polymarket.com/events?slug=<event-slug>          -> list[event]
  GET https://gamma-api.polymarket.com/public-search?q=<text>&events_status=active
  GET https://clob.polymarket.com/book?token_id=<token>                  -> {bids, asks, tick_size...}
  GET https://clob.polymarket.com/prices-history?market=<token>&interval=max&fidelity=<min>

Gamma market fields used: groupItemTitle, question, bestBid (may be absent), bestAsk, lastTradePrice,
outcomePrices / clobTokenIds (JSON strings, index 0 = YES, 1 = NO), liquidityNum, closed, active,
endDate, feesEnabled, feeSchedule {rate, takerOnly}. Numbers can be floats or strings.
CLOB book: bids ascending by price (best bid = last), asks descending (best ask = last).
"""

from __future__ import annotations

import json
import re
from datetime import datetime

from ..models import OutrightMarket, Quote, Venue
from .http import HttpClient

GAMMA = "https://gamma-api.polymarket.com"
CLOB = "https://clob.polymarket.com"
_WILL_WIN = re.compile(r"^Will (?:the )?(?P<name>.+?) win (?:the )?(?P<tournament>.+?)\??$", re.IGNORECASE)


def _f(x) -> float | None:
    if x in (None, ""):
        return None
    try:
        return float(x)
    except (TypeError, ValueError):
        return None


def _json_list(x) -> list:
    if isinstance(x, list):
        return x
    if not x:
        return []
    try:
        return json.loads(x)
    except (TypeError, ValueError):
        return []


def _participant(market: dict) -> str:
    title = (market.get("groupItemTitle") or "").strip()
    if title:
        return title
    m = _WILL_WIN.match(market.get("question", ""))
    return m.group("name") if m else market.get("question", "?")


def _fee_rate(m: dict) -> float:
    if not m.get("feesEnabled"):
        return 0.0
    sched = m.get("feeSchedule") or {}
    return _f(sched.get("rate")) or 0.0


def _dt(s: str | None) -> datetime | None:
    return datetime.fromisoformat(s.replace("Z", "+00:00")) if s else None


def parse_event_outrights(event: dict, venue: Venue = Venue.POLYMARKET) -> list[OutrightMarket]:
    """Turn a Gamma event (with nested markets) into OutrightMarket rows (open markets only)."""
    out: list[OutrightMarket] = []
    tournament = event.get("title", "")
    slug = event.get("slug", "")
    for m in event.get("markets", []):
        if m.get("closed") or m.get("active") is False:
            continue
        bid, ask = _f(m.get("bestBid")), _f(m.get("bestAsk"))
        last = _f(m.get("lastTradePrice"))
        if last is None:
            prices = _json_list(m.get("outcomePrices"))
            last = _f(prices[0]) if prices else None
        tokens = _json_list(m.get("clobTokenIds"))
        out.append(
            OutrightMarket(
                venue=venue,
                tournament=tournament,
                participant=_participant(m),
                quote=Quote(bid=bid if bid else None, ask=ask, last=last,
                            liquidity_usd=_f(m.get("liquidityNum") or m.get("liquidity"))),
                market_id=str(m.get("id") or m.get("conditionId") or ""),
                url=f"https://polymarket.com/event/{slug}" if slug else None,
                closes_at=_dt(m.get("endDate") or event.get("endDate")),
                token_yes=str(tokens[0]) if len(tokens) > 0 else None,
                token_no=str(tokens[1]) if len(tokens) > 1 else None,
                taker_fee_rate=_fee_rate(m),
            )
        )
    return out


# ---------------------------------------------------------------- settlements

def _closed_ts(s: str | None) -> str | None:
    """Gamma closedTime '2025-12-17 08:05:40+00' -> ISO-8601 '2025-12-17T08:05:40+00:00'."""
    if not s:
        return None
    s = s.strip().replace(" ", "T").replace("Z", "+00:00")
    if len(s) >= 3 and s[-3] in "+-" and s[-2:].isdigit():
        s += ":00"
    try:
        return datetime.fromisoformat(s).isoformat()
    except ValueError:
        return None


def _yes_no_prices(m: dict) -> tuple[float, float] | None:
    """(YES price, NO price) in the order of `outcomes` (default Yes, No); None if not Yes/No."""
    prices = [_f(x) for x in _json_list(m.get("outcomePrices"))]
    if len(prices) < 2 or None in prices[:2]:
        return None
    outcomes = [str(x).strip().lower() for x in _json_list(m.get("outcomes"))]
    if outcomes[:2] == ["no", "yes"]:
        return prices[1], prices[0]
    if outcomes and outcomes[:2] != ["yes", "no"]:
        return None
    return prices[0], prices[1]


def parse_market_settlement(m: dict | None) -> tuple[str, str | None] | None:
    """(result, settled_at) of a closed, resolved Gamma market: outcomePrices ["1","0"] -> yes,
    ["0","1"] -> no, 50/50 -> void, read in the order of `outcomes`. Open, not yet resolved
    (umaResolutionStatus other than resolved, or prices not exactly 1/0) -> None."""
    # not closed, or closed for trading with the outcome not final yet
    if not m or not m.get("closed") or (m.get("umaResolutionStatus") or "resolved").lower() != "resolved":
        return None
    yn = _yes_no_prices(m)
    if yn is None:
        return None
    yes, no = yn
    when = _closed_ts(m.get("closedTime")) or _closed_ts(m.get("endDate"))
    if yes >= 0.999 and no <= 0.001:
        return "yes", when
    if no >= 0.999 and yes <= 0.001:
        return "no", when
    if abs(yes - 0.5) < 1e-6 and abs(no - 0.5) < 1e-6:
        return "void", when
    return None


def parse_event_settlements(event: dict) -> dict[str, tuple[str, str | None]]:
    """market_id (same id as parse_event_outrights) -> (result, settled_at) for resolved markets."""
    out = {}
    for m in event.get("markets", []):
        r = parse_market_settlement(m)
        if r:
            out[str(m.get("id") or m.get("conditionId") or "")] = r
    return out


# ---------------------------------------------------------------- CLOB book / depth

def parse_book(book: dict) -> tuple[list[tuple[float, float]], list[tuple[float, float]]]:
    """Return (bids, asks) as [(price, size)] sorted best-first."""
    bids = sorted(((float(x["price"]), float(x["size"])) for x in book.get("bids", [])), reverse=True)
    asks = sorted((float(x["price"]), float(x["size"])) for x in book.get("asks", []))
    return bids, asks


def fillable_shares(asks: list[tuple[float, float]], max_slippage: float = 0.01) -> tuple[float, float]:
    """Shares buyable from best ask up to best ask + slippage. Returns (shares, avg_price)."""
    if not asks:
        return 0.0, 0.0
    limit = asks[0][0] + max_slippage + 1e-9
    shares = cost = 0.0
    for price, size in asks:
        if price > limit:
            break
        shares += size
        cost += price * size
    return shares, (cost / shares if shares else 0.0)


def max_no_budget(no_asks: list[tuple[float, float]], slippage: float = 0.01) -> tuple[float, float]:
    """Max NO budget B (shares) buyable within `slippage` of the best NO ask, and its avg price.

    `no_asks` best-first, e.g. parse_book(NO token)[1] or no_asks_from_yes_bids(YES bids).
    Feeds Signal.max_budget (rule 5: budget with slippage <= 1c).
    """
    return fillable_shares(no_asks, slippage)


def no_asks_from_yes_bids(bids: list[tuple[float, float]]) -> list[tuple[float, float]]:
    """In a binary book, selling YES at bid b == buying NO at 1-b. Used when only YES book is known."""
    return [(round(1.0 - p, 6), s) for p, s in bids]


def parse_price_history(data: dict) -> list[tuple[int, float]]:
    return [(int(x["t"]), float(x["p"])) for x in data.get("history", [])]


# ---------------------------------------------------------------- clients

class PolymarketClient:
    def __init__(self, http: HttpClient | None = None, clob: HttpClient | None = None):
        self._http = http or HttpClient(GAMMA)
        self._clob = clob or HttpClient(CLOB)

    def event_by_slug(self, slug: str) -> dict | None:
        data = self._http.get_json("/events", {"slug": slug})
        return data[0] if data else None

    def search_events(self, query: str, limit: int = 10, active: bool = True) -> list[dict]:
        params = {"q": query, "limit_per_type": limit}
        if active:
            params["events_status"] = "active"
        return self._http.get_json("/public-search", params).get("events", []) or []

    def outrights(self, slug: str) -> list[OutrightMarket]:
        ev = self.event_by_slug(slug)
        return parse_event_outrights(ev) if ev else []

    def market(self, market_id: str) -> dict | None:
        """One Gamma market by id (also closed ones)."""
        return self._http.get_json(f"/markets/{market_id}") or None

    def book(self, token_id: str) -> dict:
        return self._clob.get_json("/book", {"token_id": token_id})

    def no_depth(self, market: OutrightMarket, max_slippage: float = 0.01) -> float | None:
        """NO shares fillable within `max_slippage` of the best NO ask."""
        try:
            if market.token_no:
                _, asks = parse_book(self.book(market.token_no))
            elif market.token_yes:
                bids, _ = parse_book(self.book(market.token_yes))
                asks = no_asks_from_yes_bids(bids)
            else:
                return None
        except Exception:  # noqa: BLE001 - depth is optional information
            return None
        return fillable_shares(asks, max_slippage)[0]

    def price_history(self, token_id: str, *, interval: str = "max", fidelity: int = 60,
                      start_ts: int | None = None, end_ts: int | None = None) -> list[tuple[int, float]]:
        params: dict = {"market": token_id, "fidelity": fidelity}
        if start_ts or end_ts:
            params.update({k: v for k, v in {"startTs": start_ts, "endTs": end_ts}.items() if v})
        else:
            params["interval"] = interval
        return parse_price_history(self._clob.get_json("/prices-history", params))
