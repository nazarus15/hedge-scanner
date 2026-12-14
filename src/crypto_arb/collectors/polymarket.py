"""Polymarket one-touch crypto markets ("What price will <coin> hit ...").

Rules (checked 14.12.2026, spec §2.1): "↑ X" pays YES if any Binance <COIN>/USDT 1-minute candle has
High ≥ X inside the window, "↓ X" if Low ≤ X. Window: day / week / month / year (ET). A level can be listed
again later; each listing only counts touches after its own startDate, so the key is the market id.
"""

from __future__ import annotations

import json
import re

from ..http import Http
from ..models import SRC_BINANCE_1M, TOUCH_DOWN, TOUCH_UP, Contract, Level
from . import fnum, iso

GAMMA = "https://gamma-api.polymarket.com"
CLOB = "https://clob.polymarket.com"


def family_of(slug: str, name: str) -> str | None:
    """daily | weekly | monthly | yearly for a hit-price event slug of coin `name`, else None."""
    base = f"what-price-will-{name}-hit-"
    if not slug.startswith(base):
        return None
    rest = slug[len(base):]
    if re.fullmatch(r"on-[a-z]+-\d{1,2}-\d{4}", rest):
        return "daily"
    if re.fullmatch(r"in-[a-z]+-\d{4}", rest):
        return "monthly"
    if re.fullmatch(r"(before|in)-\d{4}", rest):
        return "yearly"
    if re.fullmatch(r"[a-z]+-\d{1,2}-(?:[a-z]+-)?\d{1,2}-\d{4}", rest):
        return "weekly"
    return None


def parse_level(title: str) -> tuple[str, float] | None:
    """'↑ 100,000' -> (TOUCH_UP, 100000.0); '↓ 0.45' -> (TOUCH_DOWN, 0.45)."""
    m = re.match(r"\s*([↑↓])\s*\$?([\d,]+(?:\.\d+)?)\s*$", title or "")
    if not m:
        return None
    return (TOUCH_UP if m.group(1) == "↑" else TOUCH_DOWN), float(m.group(2).replace(",", ""))


def parse_event(ev: dict, coin: str, family: str) -> list[Contract]:
    out = []
    url = f"https://polymarket.com/event/{ev['slug']}"
    for m in ev.get("markets") or []:
        if m.get("closed") or not m.get("active", True) or m.get("acceptingOrders") is False:
            continue
        lv = parse_level(m.get("groupItemTitle", ""))
        if not lv:
            continue
        tokens = json.loads(m.get("clobTokenIds") or "[]")
        outcomes = json.loads(m.get("outcomes") or '["Yes", "No"]')
        no_token = tokens[outcomes.index("No")] if len(tokens) == 2 and "No" in outcomes else None
        start = iso(m.get("startDate") or ev.get("startDate"))
        end = iso(m.get("endDate") or ev.get("endDate"))
        if not end:
            continue
        fs = m.get("feeSchedule") or {}
        rate = float(fs.get("rate", 0.0)) if m.get("feesEnabled") else 0.0
        out.append(Contract(
            venue="polymarket", coin=coin, kind=lv[0], level=lv[1], window_start=start or end,
            window_end=end, source=SRC_BINANCE_1M, market_id=str(m.get("conditionId") or m.get("id")),
            title=m.get("question", ""), url=url, yes_bid=fnum(m.get("bestBid")) or None,
            yes_ask=fnum(m.get("bestAsk")), no_token=no_token, family=family, fee_rate=rate,
            fee_exponent=float(fs.get("exponent", 1.0)), liquidity=fnum(m.get("liquidityNum")),
            tick=float(m.get("orderPriceMinTickSize") or 0.01),
        ))
    return out


def discover(http: Http, coin: str, name: str) -> list[Contract]:
    """All open one-touch contracts of a coin, found through the public search."""
    d = http.get(f"{GAMMA}/public-search", params={"q": f"what price will {name} hit",
                                                     "events_status": "active", "limit_per_type": 50})
    out = []
    for stub in d.get("events") or []:
        fam = family_of(stub.get("slug", ""), name)
        if not fam:
            continue
        evs = http.get(f"{GAMMA}/events", params={"slug": stub["slug"]})
        for ev in evs or []:
            out += parse_event(ev, coin, fam)
    return out


def no_asks(http: Http, c: Contract) -> list[Level]:
    """Ask side of the NO token, best (cheapest) first."""
    if not c.no_token:
        return []
    book = http.get(f"{CLOB}/book", params={"token_id": c.no_token})
    return parse_book_asks(book)


def parse_book_asks(book: dict) -> list[Level]:
    lv = [Level(float(a["price"]), float(a["size"])) for a in book.get("asks") or []]
    return sorted(lv, key=lambda x: x.price)


def parse_book_yes_asks(book: dict) -> list[Level]:
    """YES asks from the NO token's bids: buying YES at 1 - b equals selling NO at b (complementary book)."""
    lv = [Level(round(1.0 - float(b["price"]), 6), float(b["size"])) for b in book.get("bids") or []]
    return sorted(lv, key=lambda x: x.price)


def book(http: Http, c: Contract) -> tuple[list[Level], list[Level]]:
    """(NO asks, YES asks), best first."""
    if not c.no_token:
        return [], []
    b = http.get(f"{CLOB}/book", params={"token_id": c.no_token})
    return parse_book_asks(b), parse_book_yes_asks(b)


def status(http: Http, condition_id: str) -> dict:
    """{'closed', 'yes_won', 'yes_bid'} of one market (paper monitor)."""
    ms = http.get(f"{GAMMA}/markets", params={"condition_ids": condition_id})
    return parse_status(ms[0] if ms else {})


def parse_status(m: dict) -> dict:
    yes_won = None
    if m.get("closed"):
        try:
            prices = [float(x) for x in json.loads(m.get("outcomePrices") or "[]")]
            outcomes = json.loads(m.get("outcomes") or '["Yes", "No"]')
            yi = outcomes.index("Yes")
            if prices and max(prices) >= 0.99:
                yes_won = prices[yi] >= 0.99
        except (ValueError, IndexError):
            pass
    return {"closed": bool(m.get("closed")), "yes_won": yes_won, "yes_bid": fnum(m.get("bestBid"))}
