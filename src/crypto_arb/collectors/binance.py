"""Binance European options (USDT, 08:00 UTC).

Prices are quoted per contract of `unit` coins (XRP 100, DOGE 1000, BTC 1): converted to USD per 1 coin
and coin units, as every other venue (a 0.22 bid on an XRP contract is $0.0022 per XRP).

UNVERIFIED against live responses: Binance returns HTTP 451 to US IPs (GitHub Actions, the dev container).
Field names follow the public eapi v1 docs; run on an EU server and capture fixtures.
"""

from __future__ import annotations

from ..fees import OPTION_FEES
from ..http import Http
from ..models import Level, OptionQuote
from . import fnum, ts_ms

API = "https://eapi.binance.com/eapi/v1"
HOST = "eapi.binance.com"


def fetch(http: Http, coin: str, base: str, cache: dict) -> list[OptionQuote]:
    if "info" not in cache:
        cache["info"] = http.get(f"{API}/exchangeInfo")
        cache["ticker"] = http.get(f"{API}/ticker")
        cache["mark"] = http.get(f"{API}/mark")
    idx = http.get(f"{API}/index", params={"underlying": f"{base}USDT"})
    index = fnum(idx.get("indexPrice")) or 0.0
    return parse(coin, base, cache["info"], cache["ticker"], cache["mark"], index)


def parse(coin: str, base: str, info: dict, tickers: list[dict], marks: list[dict],
          index: float) -> list[OptionQuote]:
    if index <= 0:
        return []
    meta = {s["symbol"]: s for s in info.get("optionSymbols") or [] if s.get("underlying") == f"{base}USDT"}
    iv = {m["symbol"]: fnum(m.get("markIV")) for m in marks}
    rate, cap = OPTION_FEES["binance"]
    out = []
    for t in tickers:
        s = meta.get(t.get("symbol"))
        if not s:
            continue
        unit = float(s.get("unit") or 1)
        bid, ask = fnum(t.get("bidPrice")), fnum(t.get("askPrice"))
        bid, ask = (bid / unit if bid else None), (ask / unit if ask else None)
        out.append(OptionQuote(
            venue="binance", coin=coin, instrument=s["symbol"],
            opt_type="put" if s["side"] == "PUT" else "call",
            strike=float(s["strikePrice"]), expiry=ts_ms(s["expiryDate"]), bid=bid or None, ask=ask or None,
            bid_size=None, ask_size=None, mark_iv=iv.get(s["symbol"]), index=index,
            min_qty=float(s.get("minQty") or 0.01) * unit, qty_step=float(s.get("minQty") or 0.01) * unit,
            settlement="linear", fee_rate=rate, fee_cap=cap, tick=_tick(s) / unit,
            contract_unit=unit,
        ))
    return out


def _tick(s: dict) -> float:
    for flt in s.get("filters") or []:
        if flt.get("filterType") == "PRICE_FILTER":
            return float(flt.get("tickSize") or 0)
    return 0.0


def asks(http: Http, q: OptionQuote) -> list[Level]:
    d = http.get(f"{API}/depth", params={"symbol": q.instrument, "limit": 20})
    unit = q.contract_unit or 1.0
    return [Level(float(p) / unit, float(s) * unit) for p, s in d.get("asks") or []]
