"""Bybit v5 options (USDC/USDT linear, European, 08:00 UTC).

UNVERIFIED against live responses: Bybit geo-blocks US IPs (this repo's GitHub Actions runners and the
development container). Field names follow the public v5 docs; run on an EU server and capture fixtures.
"""

from __future__ import annotations

from ..fees import OPTION_FEES
from ..http import Http
from ..models import Level, OptionQuote
from . import fnum, ts_ms

API = "https://api.bybit.com/v5"
HOST = "api.bybit.com"


def fetch(http: Http, coin: str, base: str) -> list[OptionQuote]:
    inst, cursor = [], ""
    for _ in range(10):
        d = http.get(f"{API}/market/instruments-info", params={"category": "option", "baseCoin": base,
                                                               "limit": 1000, "cursor": cursor})["result"]
        inst += d.get("list") or []
        cursor = d.get("nextPageCursor") or ""
        if not cursor:
            break
    tick = http.get(f"{API}/market/tickers",
                    params={"category": "option", "baseCoin": base})["result"]["list"]
    return parse(coin, inst, tick)


def parse(coin: str, instruments: list[dict], tickers: list[dict]) -> list[OptionQuote]:
    meta = {i["symbol"]: i for i in instruments}
    rate, cap = OPTION_FEES["bybit"]
    out = []
    for t in tickers:
        i = meta.get(t["symbol"])
        if not i:
            continue
        parts = t["symbol"].split("-")
        try:
            strike = float(parts[2])
        except (IndexError, ValueError):
            continue
        index = fnum(t.get("indexPrice")) or fnum(t.get("underlyingPrice")) or 0.0
        if index <= 0:
            continue
        lot = i.get("lotSizeFilter") or {}
        bid, ask = fnum(t.get("bid1Price")), fnum(t.get("ask1Price"))
        out.append(OptionQuote(
            venue="bybit", coin=coin, instrument=t["symbol"],
            opt_type="put" if str(i.get("optionsType", "")).lower().startswith("p") else "call",
            strike=strike, expiry=ts_ms(i["deliveryTime"]), bid=bid or None, ask=ask or None,
            bid_size=fnum(t.get("bid1Size")), ask_size=fnum(t.get("ask1Size")),
            mark_iv=fnum(t.get("markIv")), index=index, min_qty=float(lot.get("minOrderQty") or 0.01),
            qty_step=float(lot.get("qtyStep") or 0.01), settlement="linear", fee_rate=rate, fee_cap=cap,
            tick=float((i.get("priceFilter") or {}).get("tickSize") or 0),
        ))
    return out


def asks(http: Http, q: OptionQuote) -> list[Level]:
    d = http.get(f"{API}/market/orderbook", params={"category": "option", "symbol": q.instrument,
                                                    "limit": 25})["result"]
    return [Level(float(p), float(s)) for p, s in d.get("a") or []]
