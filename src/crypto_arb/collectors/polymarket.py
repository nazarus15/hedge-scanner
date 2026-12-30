"""Polymarket one-touch crypto markets ("What price will <coin> hit ...").

Rules (checked 14.12.2026, spec §2.1): "↑ X" pays YES if any Binance <COIN>/USDT 1-minute candle has
High ≥ X inside the window, "↓ X" if Low ≤ X. Window: day / week / month / year (ET). A level can be listed
again later; each listing only counts touches after its own startDate, so the key is the market id.
"""

from __future__ import annotations

import json
import logging
import re

from ..http import Http
from ..models import SRC_BINANCE_1M, TOUCH_DOWN, TOUCH_UP, Contract, Level
from . import fnum, iso

log = logging.getLogger(__name__)

GAMMA = "https://gamma-api.polymarket.com"
CLOB = "https://clob.polymarket.com"


def family_of(slug: str, name: str) -> str | None:
    """daily | weekly | monthly | yearly | dated for a hit-price event slug of coin `name`, else None.
    dated = "when-will-<coin>-hit-<level>": one level, several deadlines (quarters up to a year+ ahead)."""
    if re.fullmatch(rf"when-will-{name}-hit-[0-9a-z]+", slug):
        return "dated"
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


def parse_dated_level(question: str, description: str) -> tuple[str, float] | None:
    """'Will Bitcoin hit $100k by June 30, 2027?' + rules ('High' ≥ / 'Low' ≤) -> (kind, level)."""
    m = re.search(r"\$([\d,]+(?:\.\d+)?)\s*([kKmM]?)\b", question or "")
    if not m:
        return None
    level = float(m.group(1).replace(",", "")) * {"k": 1e3, "m": 1e6}.get(m.group(2).lower(), 1.0)
    d = description or ""
    if '"Low"' in d or "less than or equal" in d:
        return TOUCH_DOWN, level
    if '"High"' in d or "greater than or equal" in d:
        return TOUCH_UP, level
    return None


def parse_event(ev: dict, coin: str, family: str) -> list[Contract]:
    out = []
    url = f"https://polymarket.com/event/{ev['slug']}"
    for m in ev.get("markets") or []:
        if m.get("closed") or not m.get("active", True) or m.get("acceptingOrders") is False:
            continue
        if family == "dated":
            lv = parse_dated_level(m.get("question", ""), m.get("description") or ev.get("description", ""))
        else:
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
            volume_24h_usd=fnum(m.get("volume24hr")),
            tick=float(m.get("orderPriceMinTickSize") or 0.01),
            rules=(m.get("description") or ev.get("description") or "")[:2000],
        ))
    return out


SEARCH_PAGES = 4
FIRST_MULT = 2.0      # a "which first" side pays 1 (own level first), 0.5 (neither by the deadline) or 0


def first_slug(slug: str, name: str) -> bool:
    """'will-ethereum-hit-1k-or-3k-first' (optionally with a numeric suffix)."""
    return bool(re.fullmatch(rf"will-{name}-hit-[0-9a-z.]+-or-[0-9a-z.]+-first(?:-\d+)?", slug))


def _money(label: str) -> float | None:
    m = re.fullmatch(r"\s*\$?([\d,]+(?:\.\d+)?)\s*([kKmM]?)\s*", label or "")
    if not m:
        return None
    return float(m.group(1).replace(",", "")) * {"k": 1e3, "m": 1e6}.get(m.group(2).lower(), 1.0)


def parse_first(ev: dict, coin: str, books: dict | None = None) -> list[Contract]:
    """"Will <coin> hit $L or $H first?" -> two synthetic one-touch contracts.

    The side H pays 1 if H is reached first, 0.5 if neither level is reached by the deadline, 0 if L is
    reached first. So FIRST_MULT = 2 shares of H pay at least what one NO on "touch L by the deadline" pays
    in every case (2 if H first, 1 if neither, 0 if L first; NO pays 1, 1, 0): a synthetic NO on touch L
    priced 2 x the H ask. Symmetrically 2 shares of L are a synthetic NO on touch H.
    `books`: {token: (best_bid, best_ask)}; else the market's own bestBid/bestAsk (side 0) are used."""
    out = []
    url = f"https://polymarket.com/event/{ev['slug']}"
    for m in ev.get("markets") or []:
        if m.get("closed") or not m.get("active", True) or m.get("acceptingOrders") is False:
            continue
        outcomes = json.loads(m.get("outcomes") or "[]")
        tokens = json.loads(m.get("clobTokenIds") or "[]")
        levels = [_money(x) for x in outcomes]
        if len(outcomes) != 2 or len(tokens) != 2 or None in levels or levels[0] == levels[1]:
            continue
        end = iso(m.get("endDate") or ev.get("endDate"))
        start = iso(m.get("startDate") or ev.get("startDate"))
        if not end:
            continue
        bb, ba = fnum(m.get("bestBid")), fnum(m.get("bestAsk"))
        quotes = {0: (bb, ba), 1: ((1.0 - ba) if ba else None, (1.0 - bb) if bb else None)}
        for side in (0, 1):
            other = 1 - side
            bid, ask = (books or {}).get(tokens[side], quotes[side])
            touch_up = levels[other] > levels[side]
            # buying `side` = synthetic NO on touching the other level: YES of the synthetic = 1 - 2 x price
            yes_bid = round(1.0 - FIRST_MULT * ask, 6) if ask else None
            yes_ask = round(1.0 - FIRST_MULT * bid, 6) if bid else None
            if yes_bid is not None and yes_bid < 0:
                yes_bid = None                     # the side costs more than 0.5: no synthetic NO below $1
            if yes_ask is not None and yes_ask < 0:
                yes_ask = None
            out.append(Contract(
                venue="polymarket", coin=coin, kind=TOUCH_UP if touch_up else TOUCH_DOWN, level=levels[other],
                window_start=start or end, window_end=end, source=SRC_BINANCE_1M,
                market_id=f"{m.get('conditionId') or m.get('id')}#{side}",
                title=f"{m.get('question', '')} → синтетичний NO на "
                      f"{'↑' if touch_up else '↓'}{outcomes[other]}: "
                      f"{FIRST_MULT:g} частки «{outcomes[side]}» за кожен",
                url=url, yes_bid=yes_bid, yes_ask=yes_ask, no_token=tokens[side], family="first",
                liquidity=fnum(m.get("liquidityNum")), volume_24h_usd=fnum(m.get("volume24hr")),
                tick=float(m.get("orderPriceMinTickSize") or 0.01) * FIRST_MULT,
                rules=(m.get("description") or ev.get("description") or "")[:2000],
                mult=FIRST_MULT, outcome=outcomes[side]))
    return out


def discover(http: Http, coin: str, name: str) -> list[Contract]:
    """All open one-touch contracts of a coin, found through the public search."""
    stubs = []
    for q in (f"what price will {name} hit", f"when will {name} hit", f"will {name} hit first"):
        for page in range(1, SEARCH_PAGES + 1):   # best first: read on while a page has the coin's bets
            params = {"q": q, "events_status": "active", "limit_per_type": 50}
            d = http.get(f"{GAMMA}/public-search", params=params | ({"page": page} if page > 1 else {}))
            got = d.get("events") or []
            stubs += [s for s in got if s.get("slug") not in {x.get("slug") for x in stubs}]
            slugs = [s.get("slug", "") for s in got]
            ours = any(first_slug(x, name) or family_of(x, name) for x in slugs)
            if not ours or not (d.get("pagination") or {}).get("hasMore"):
                break
    out = []
    for stub in stubs:
        if first_slug(stub.get("slug", ""), name):
            for ev in http.get(f"{GAMMA}/events", params={"slug": stub["slug"]}) or []:
                out += parse_first(ev, coin)
            continue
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


def parse_book_asks(book: dict, mult: float = 1.0) -> list[Level]:
    """Asks of the token; a synthetic contract of `mult` shares costs mult x the price, size / mult."""
    lv = [Level(round(float(a["price"]) * mult, 6), float(a["size"]) / mult) for a in book.get("asks") or []]
    return sorted(lv, key=lambda x: x.price)


def parse_book_yes_asks(book: dict, mult: float = 1.0) -> list[Level]:
    """YES asks from the NO token's bids: buying YES at 1 - b equals selling NO at b (complementary book)."""
    lv = [Level(round(1.0 - float(b["price"]) * mult, 6), float(b["size"]) / mult)
          for b in book.get("bids") or [] if float(b["price"]) * mult < 1.0]
    return sorted(lv, key=lambda x: x.price)


def book(http: Http, c: Contract) -> tuple[list[Level], list[Level]]:
    """(NO asks, YES asks), best first."""
    if not c.no_token:
        return [], []
    b = http.get(f"{CLOB}/book", params={"token_id": c.no_token})
    return parse_book_asks(b, c.mult), parse_book_yes_asks(b, c.mult)


def status(http: Http, condition_id: str) -> dict:
    """{'closed', 'yes_won', 'yes_bid'} of one market (paper monitor). 'cid#side': a "which first" side."""
    cid, _, side = condition_id.partition("#")
    # Gamma lists only open markets unless asked for closed ones: without the second query a resolved
    # market was "not found" and its positions never settled (none ever closed as "not touched")
    ms = http.get(f"{GAMMA}/markets", params={"condition_ids": cid}) or \
        http.get(f"{GAMMA}/markets", params={"condition_ids": cid, "closed": "true"})
    m = ms[0] if ms else {}
    return parse_first_status(m, int(side)) if side else parse_status(m)


def parse_first_status(m: dict, side: int) -> dict:
    """Synthetic NO on the other level: its YES 'won' only if the other level was reached first."""
    yes_won = None
    if m.get("closed"):
        try:
            prices = [float(x) for x in json.loads(m.get("outcomePrices") or "[]")]
            yes_won = prices[1 - side] >= 0.99
        except (ValueError, IndexError):
            pass
    return {"closed": bool(m.get("closed")), "yes_won": yes_won, "yes_bid": None}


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
