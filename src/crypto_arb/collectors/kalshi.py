"""Kalshi one-touch crypto series (KX<COIN>MINMON / MAXMON / MINY / MAXY / weekly / daily, and dated:
KXBTCPRICE "below/above X by <date>" up to ~7 months, KXBTCHITBY "exceed X before <date>" up to a year+).

Rules (spec §2.1): touch = the per-minute trimmed mean of the CF Benchmarks RTI (top/bottom 20 % removed),
counted from the strike's open_time; short wicks on one exchange do not count. No CF data -> "No".
"""

from __future__ import annotations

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
    return ""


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
    yb, ya = fnum(m.get("yes_bid_dollars")), fnum(m.get("yes_ask_dollars"))
    return Contract(
        venue="kalshi", coin=coin, kind=kind, level=level, window_start=iso(m.get("open_time")) or end,
        window_end=end, source=SRC_CF_TRIMMED, market_id=m["ticker"], title=m.get("title", ""),
        url=f"https://kalshi.com/markets/{series.lower()}", yes_bid=yb if yb else None,
        yes_ask=ya if ya and ya < 1 else None, family=family_of(series),
        liquidity=fnum(m.get("open_interest_fp")),
        tick=0.001 if "deci" in (m.get("price_level_structure") or "") else 0.01,
    )


def discover(http: Http, coin: str, series_list: list[str]) -> list[Contract]:
    out = []
    for s in series_list:
        d = http.get(f"{API}/markets", params={"series_ticker": s, "status": "open", "limit": 200})
        for m in d.get("markets") or []:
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


def parse_status(m: dict) -> dict:
    result = (m.get("result") or "").lower()
    closed = m.get("status") not in (None, "active", "open")
    return {"closed": closed, "yes_won": {"yes": True, "no": False}.get(result),
            "yes_bid": fnum(m.get("yes_bid_dollars"))}
