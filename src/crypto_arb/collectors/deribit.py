"""Deribit options: inverse BTC/ETH (premium in the coin) and linear <COIN>_USDC (premium in USDC).

All prices are converted to USD per 1 coin; amounts are coin units (inverse: 1 contract = 1 coin;
linear: amounts are already in coin units, e.g. SOL_USDC min 10 SOL). European, settle 08:00 UTC.
"""

from __future__ import annotations

from ..fees import OPTION_FEES
from ..http import Http
from ..models import Level, OptionQuote
from . import fnum, ts_ms

API = "https://www.deribit.com/api/v2/public"


def _currency(family: str) -> str:
    return "USDC" if family.endswith("_USDC") else family


def fetch(http: Http, coin: str, families: list[str], cache: dict) -> list[OptionQuote]:
    out = []
    for fam in families:
        cur = _currency(fam)
        if cur not in cache:
            inst = http.get(f"{API}/get_instruments", params={"currency": cur, "kind": "option",
                                                              "expired": "false"})["result"]
            summ = http.get(f"{API}/get_book_summary_by_currency", params={"currency": cur,
                                                                            "kind": "option"})["result"]
            cache[cur] = (inst, summ)
        inst, summ = cache[cur]
        out += parse(coin, fam, inst, summ)
    return out


def parse(coin: str, family: str, instruments: list[dict], summaries: list[dict]) -> list[OptionQuote]:
    meta = {i["instrument_name"]: i for i in instruments}
    rate, cap = OPTION_FEES["deribit"]
    out = []
    for s in summaries:
        name = s["instrument_name"]
        if not name.startswith(family + "-"):
            continue
        i = meta.get(name)
        if not i:
            continue
        inverse = i.get("instrument_type") == "reversed" or i.get("settlement_currency") == coin
        index = fnum(s.get("estimated_delivery_price")) or fnum(s.get("underlying_price")) or 0.0
        if index <= 0:
            continue
        mult = index if inverse else 1.0
        bid, ask = fnum(s.get("bid_price")), fnum(s.get("ask_price"))
        iv = fnum(s.get("mark_iv"))
        out.append(OptionQuote(
            venue="deribit", coin=coin, instrument=name,
            opt_type="put" if i["option_type"] == "put" else "call", strike=float(i["strike"]),
            expiry=ts_ms(i["expiration_timestamp"]), bid=bid * mult if bid else None,
            ask=ask * mult if ask else None, bid_size=None, ask_size=None,
            mark_iv=iv / 100.0 if iv else None, index=index, min_qty=float(i["min_trade_amount"]),
            qty_step=float(i["min_trade_amount"]), settlement="inverse" if inverse else "linear",
            fee_rate=float(i.get("taker_commission", rate)), fee_cap=cap,
            tick=_tick(i, bid) * mult, maker_fee_rate=fnum(i.get("maker_commission")),
        ))
    return out


def _tick(i: dict, price: float | None) -> float:
    """Deribit tick: tick_size, larger above the tick_size_steps thresholds (price in venue units)."""
    t = float(i.get("tick_size") or 0.0)
    for step in i.get("tick_size_steps") or []:
        if price is not None and price > float(step["above_price"]):
            t = float(step["tick_size"])
    return t


def asks(http: Http, q: OptionQuote) -> list[Level]:
    return book(http, q)[0]


def book(http: Http, q: OptionQuote) -> tuple[list[Level], list[Level]]:
    """(asks, bids) in USD per coin and coin units, best first."""
    d = http.get(f"{API}/get_order_book", params={"instrument_name": q.instrument, "depth": 20})["result"]
    mult = q.index if q.settlement == "inverse" else 1.0
    return ([Level(float(p) * mult, float(a)) for p, a in d.get("asks") or []],
            [Level(float(p) * mult, float(a)) for p, a in d.get("bids") or []])


def index_price(http: Http, index_name: str) -> float | None:
    d = http.get(f"{API}/get_index_price", params={"index_name": index_name})
    return fnum(d["result"].get("index_price"))
