"""Kalshi one-touch crypto series (KX<COIN>MINMON / MAXMON / MINY / MAXY / weekly / daily, and dated:
KXBTCPRICE "below/above X by <date>" up to ~7 months, KXBTCHITBY "exceed X before <date>" up to a year+).

Rules (spec §2.1): touch = the per-minute trimmed mean of the CF Benchmarks RTI (top/bottom 20 % removed),
counted from the strike's open_time; short wicks on one exchange do not count. No CF data -> "No".
"""

from __future__ import annotations

import re
from dataclasses import replace
from datetime import datetime

from ..http import Http
from ..models import SRC_CF_TRIMMED, TOUCH_DOWN, TOUCH_UP, Contract, Level
from . import fnum, iso

API = "https://api.elections.kalshi.com/trade-api/v2"

FAMILY = {"MINMON": "monthly", "MAXMON": "monthly", "MINY": "yearly", "MAXY": "yearly",
          "MINW": "weekly", "MAXW": "weekly", "MAXD": "daily", "MIND": "daily",
          "PRICE": "dated", "HITBY": "dated"}   # one-touch by a date: weeks to a year+ ahead


def family_of(series: str) -> str:
    for suffix, fam in FAMILY.items():
        if series.endswith(suffix):
            return fam
    return "dated"


# one-touch wording in the rules; price-at-a-moment markets (KXBTCD "... at 5 PM") have none of these
TOUCH_WORDS = ("starting", "after issuance", "is ever above", "is ever below")
# "If the price of Dogecoin is above 0.99999999 before Jan 1, 2027": a touch only if it starts with the price
# itself (not "the simple average ... before 5 PM") and the secondary rules read ANY sixty-second period
BY_DATE = re.compile(r"if the (?:spot )?price of [a-z]+(?: in u\.s\. dollars)? is (?:above|below) "
                     r"\$?[\d,.]*\d (?:by|before) [a-z]{3,9} \d")


def one_touch_rules(text: str, secondary: str = "") -> bool:
    t = (text or "").strip().lower()
    return any(w in t for w in TOUCH_WORDS) or bool(
        BY_DATE.match(t) and "any sixty second period" in (secondary or "").lower())


def series_candidates(series: list[dict], coin: str) -> list[str]:
    """Crypto series of a coin whose ticker looks like a barrier series (MAX/MIN/PRICE/HIT/ABOVE...BY);
    markets are kept only if their rules read as one-touch (`discover(..., check_rules=True)`)."""
    pat = re.compile(rf"^KX{coin}((MAX|MIN|PRICE|HIT|ABOVE)[A-Z0-9]*|\d+VS\d+|20\d\d\d{{2,}})$")
    return sorted({s["ticker"] for s in series if pat.match(s.get("ticker", ""))})


def list_series(http: Http) -> list[dict]:
    return http.get(f"{API}/series", params={"category": "Crypto"}).get("series") or []


def _vol_usd(m: dict) -> float | None:
    """24 h volume in USD: contracts x the YES mid (each contract trades YES at p against NO at 1 - p;
    the smaller side bounds what a resting order on either side can catch)."""
    n = fnum(m.get("volume_24h_fp"))
    yb, ya = _px(m, "yes_bid"), _px(m, "yes_ask")
    if n is None:
        return None
    mid = ((yb or 0.0) + (ya or 1.0)) / 2.0
    return n * min(mid, 1.0 - mid) if mid else 0.0


def parse_market(m: dict, coin: str, series: str) -> Contract | None:
    st = m.get("strike_type")
    if st in ("less", "less_or_equal") and m.get("cap_strike") is not None:
        kind, level = TOUCH_DOWN, float(m["cap_strike"])
    elif st in ("greater", "greater_or_equal") and m.get("floor_strike") is not None:
        kind, level = TOUCH_UP, float(m["floor_strike"])
    else:
        return None
    end = iso(m.get("close_time"))
    if not end or m.get("status") not in (None, "active", "open"):
        return None
    yb, ya = _px(m, "yes_bid"), _px(m, "yes_ask")
    return Contract(
        venue="kalshi", coin=coin, kind=kind, level=level, window_start=iso(m.get("open_time")) or end,
        window_end=end, source=SRC_CF_TRIMMED, market_id=m["ticker"], title=m.get("title", ""),
        url=f"https://kalshi.com/markets/{series.lower()}", yes_bid=yb if yb else None,
        yes_ask=ya if ya and ya < 1 else None, family=family_of(series),
        liquidity=fnum(m.get("open_interest_fp")),
        volume_24h_usd=_vol_usd(m),
        tick=0.001 if "deci" in (m.get("price_level_structure") or "") else 0.01,
        rules=f"{m.get('rules_primary') or ''}\n{m.get('rules_secondary') or ''}".strip()[:2000],
    )


def parse_versus(m: dict, coin: str, series: str) -> Contract | None:
    """"Will BTC hit $25,000 before $100,000 by Dec 31, 2027?" -> a NO-only one-touch of the first level.

    YES pays only if the first level comes first; the other level first, or neither by the deadline: NO. So
    NO pays whenever "never touches the first level" does (and also if the other level came first): as the
    bet leg of a hedge it is never worse than a plain NO. Its YES is weaker than "touches", so not used."""
    q = re.search(r"hit \$([\d,.]*\d) before \$([\d,.]*\d)", m.get("title") or "")
    rules = f"{m.get('rules_primary') or ''} {m.get('rules_secondary') or ''}".lower()
    end = iso(m.get("close_time"))
    if not q or not end or m.get("status") not in (None, "active", "open"):
        return None
    if not re.search(r"neither threshold is reached by the deadline, the market resolves to no\b", rules):
        return None                       # the neither case must pay NO, in so many words
    first, second = (float(x.replace(",", "")) for x in q.groups())
    if first == second:
        return None
    yb, ya = _px(m, "yes_bid"), _px(m, "yes_ask")
    return Contract(
        venue="kalshi", coin=coin, kind=TOUCH_DOWN if first < second else TOUCH_UP, level=first,
        window_start=iso(m.get("open_time")) or end, window_end=end, source=SRC_CF_TRIMMED,
        market_id=m["ticker"], title=m.get("title", ""), url=f"https://kalshi.com/markets/{series.lower()}",
        yes_bid=yb if yb else None, yes_ask=ya if ya and ya < 1 else None, family="first",
        liquidity=fnum(m.get("open_interest_fp")), volume_24h_usd=_vol_usd(m),
        tick=0.001 if "deci" in (m.get("price_level_structure") or "") else 0.01,
        rules=f"{m.get('rules_primary') or ''}\n{m.get('rules_secondary') or ''}".strip()[:2000],
        no_only=True,
    )


MAX_PAGES = 5


def markets(http: Http, **params) -> list[dict]:
    """All markets of a query, following the cursor (a daily BTC event alone has ~190 strikes)."""
    out: list[dict] = []
    cursor = None
    for _ in range(MAX_PAGES):
        page = {**params, "limit": 200} | ({"cursor": cursor} if cursor else {})
        d = http.get(f"{API}/markets", params=page)
        out += d.get("markets") or []
        cursor = d.get("cursor")
        if not cursor:
            break
    return out


def discover(http: Http, coin: str, series_list: list[str], extra: list[str] = ()) -> list[Contract]:
    """Configured series, plus auto-found ones (`extra`) whose markets must read as one-touch."""
    out = []
    for s in [*series_list, *[x for x in extra if x not in series_list]]:
        versus = re.search(r"\dVS\d", s) is not None
        for m in markets(http, series_ticker=s, status="open"):
            if versus:
                out += [c for c in [parse_versus(m, coin, s)] if c]
                continue
            if s not in series_list and not one_touch_rules(
                    m.get("rules_primary", ""), m.get("rules_secondary", "")):
                continue
            c = parse_market(m, coin, s)
            if c:
                out.append(c)
    return out


def no_asks(http: Http, c: Contract) -> list[Level]:
    """Buying NO = hitting YES bids: NO ask = 1 - YES bid, best first."""
    d = http.get(f"{API}/markets/{c.market_id}/orderbook", params={"depth": 20})
    return parse_book_no_asks(d)


def parse_book_no_asks(d: dict) -> list[Level]:
    ob = d.get("orderbook_fp") or d.get("orderbook") or {}
    yes = ob.get("yes_dollars") or []
    lv = [Level(round(1.0 - float(p), 6), float(s)) for p, s in yes]
    return sorted(lv, key=lambda x: x.price)


def parse_book_yes_asks(d: dict) -> list[Level]:
    """Buying YES = hitting NO bids: YES ask = 1 - NO bid, best first."""
    ob = d.get("orderbook_fp") or d.get("orderbook") or {}
    lv = [Level(round(1.0 - float(p), 6), float(s)) for p, s in ob.get("no_dollars") or []]
    return sorted(lv, key=lambda x: x.price)


def book(http: Http, c: Contract) -> tuple[list[Level], list[Level]]:
    """(NO asks, YES asks) of a market, best first."""
    d = http.get(f"{API}/markets/{c.market_id}/orderbook", params={"depth": 20})
    return parse_book_no_asks(d), parse_book_yes_asks(d)


def status(http: Http, ticker: str) -> dict:
    """{'closed': bool, 'yes_won': bool | None, 'yes_bid': float | None} of one market (paper monitor)."""
    m = http.get(f"{API}/markets/{ticker}").get("market") or {}
    return parse_status(m)


def _px(m: dict, k: str) -> float | None:
    """A price in dollars (`<k>_dollars`) or, in older responses, in cents (`<k>`)."""
    if m.get(k + "_dollars") is not None:
        return fnum(m.get(k + "_dollars"))
    c = fnum(m.get(k))
    return c / 100.0 if c is not None else None


def parse_status(m: dict) -> dict:
    result = (m.get("result") or "").lower()
    closed = m.get("status") not in (None, "active", "open")
    return {"closed": closed, "yes_won": {"yes": True, "no": False}.get(result),
            "yes_bid": _px(m, "yes_bid")}


def discover_digital(http: Http, coin: str, close: datetime) -> list[Contract]:
    """R2: KX<COIN>D "above X at <time>" markets that close exactly at `close` (an option expiry).

    Settles on the 60-second average of the CF Benchmarks BRTI before the close time, not on a touch:
    `kind` stays TOUCH_UP (strike_type greater) and `family` is "digital"."""
    ts = int(close.timestamp())
    out = []
    for m in markets(http, series_ticker=f"KX{coin}D", status="open", min_close_ts=ts - 60,
                     max_close_ts=ts + 60):
        c = parse_market(m, coin, f"KX{coin}D")
        if c and c.kind == TOUCH_UP and abs((c.window_end - close).total_seconds()) <= 60:
            out.append(replace(c, family="digital", source="cf_brti_60s_avg"))
    return out
