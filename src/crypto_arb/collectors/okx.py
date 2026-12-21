"""OKX options (coin-margined <COIN>-USD, inverse): price in the coin per 1 coin, size in contracts of
ctVal * ctMult coin (BTC: 0.01). Converted to USD per coin and coin units."""

from __future__ import annotations

from ..fees import OPTION_FEES
from ..http import Http
from ..models import Level, OptionQuote
from . import fnum, ts_ms

API = "https://www.okx.com/api/v5"


def fetch(http: Http, coin: str, family: str) -> list[OptionQuote]:
    inst = http.get(f"{API}/public/instruments", params={"instType": "OPTION", "instFamily": family})["data"]
    tick = http.get(f"{API}/market/tickers", params={"instType": "OPTION", "instFamily": family})["data"]
    summ = http.get(f"{API}/public/opt-summary", params={"instFamily": family})["data"]
    idx = http.get(f"{API}/market/index-tickers", params={"instId": family.split("_", maxsplit=1)[0]})["data"]
    index = fnum(idx[0]["idxPx"]) if idx else None
    return parse(coin, inst, tick, summ, index or 0.0)


def parse(coin: str, instruments: list[dict], tickers: list[dict], summary: list[dict],
          index: float) -> list[OptionQuote]:
    if index <= 0:
        return []
    meta = {i["instId"]: i for i in instruments}
    vol = {s["instId"]: fnum(s.get("markVol")) for s in summary}
    rate, cap = OPTION_FEES["okx"]
    out = []
    for t in tickers:
        i = meta.get(t["instId"])
        if not i or i.get("state") != "live":
            continue
        unit = float(i.get("ctVal") or 1) * float(i.get("ctMult") or 1)   # coin per contract
        inverse = i.get("ctType") == "inverse" or i.get("settleCcy") == coin
        mult = index if inverse else 1.0
        bid, ask = fnum(t.get("bidPx")), fnum(t.get("askPx"))
        bsz, asz = fnum(t.get("bidSz")), fnum(t.get("askSz"))
        out.append(OptionQuote(
            venue="okx", coin=coin, instrument=t["instId"], opt_type="put" if i["optType"] == "P" else "call",
            strike=float(i["stk"]), expiry=ts_ms(i["expTime"]), bid=bid * mult if bid else None,
            ask=ask * mult if ask else None, bid_size=bsz * unit if bsz else None,
            ask_size=asz * unit if asz else None, mark_iv=vol.get(t["instId"]), index=index,
            min_qty=float(i.get("minSz") or 1) * unit, qty_step=float(i.get("lotSz") or 1) * unit,
            settlement="inverse" if inverse else "linear", fee_rate=rate, fee_cap=cap, contract_unit=unit,
            tick=float(i.get("tickSz") or 0) * mult,
        ))
    return out


def asks(http: Http, q: OptionQuote) -> list[Level]:
    return book(http, q)[0]


def book(http: Http, q: OptionQuote) -> tuple[list[Level], list[Level]]:
    """(asks, bids) in USD per coin and coin units, best first."""
    d = http.get(f"{API}/market/books", params={"instId": q.instrument, "sz": 20})["data"][0]
    unit = q.contract_unit
    mult = q.index if q.settlement == "inverse" else 1.0
    side = lambda k: [Level(float(a[0]) * mult, float(a[1]) * unit) for a in d.get(k) or []]  # noqa: E731
    return side("asks"), side("bids")


def spot_usdt(http: Http, coins: list[str]) -> dict[str, float]:
    """Last <COIN>-USDT spot prices (proxy of Binance <COIN>/USDT, Polymarket's settlement source)."""
    d = http.get(f"{API}/market/tickers", params={"instType": "SPOT"})["data"]
    want = {f"{c}-USDT": c for c in coins}
    return {want[t["instId"]]: float(t["last"]) for t in d if t["instId"] in want and fnum(t.get("last"))}


def perp(http: Http, coin: str) -> dict | None:
    """USDT perpetual of the coin: {'inst', 'price' (last), 'funding' (8 h rate; longs pay if > 0)}."""
    inst = f"{coin}-USDT-SWAP"
    t = (http.get(f"{API}/market/ticker", params={"instId": inst}).get("data") or [{}])[0]
    fr = (http.get(f"{API}/public/funding-rate", params={"instId": inst}).get("data") or [{}])[0]
    return parse_perp(inst, t, fr)


def parse_perp(inst: str, ticker: dict, funding: dict) -> dict | None:
    px = float(ticker.get("last") or 0)
    if px <= 0:
        return None
    return {"inst": inst, "price": px, "funding": float(funding.get("fundingRate") or 0.0)}
