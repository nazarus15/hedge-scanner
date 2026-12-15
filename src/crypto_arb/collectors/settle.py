"""Facts for checking how a position settled: the coin's price path over the bet window and the price
an option was settled at. Read-only public endpoints (OKX, Deribit) reachable from the US runner.

Polymarket settles on Binance {COIN}/USDT 1-minute candles, which a US server cannot read; OKX
{COIN}-USDT spot candles stand in for them (the same market, other venue: a few dollars apart on BTC).
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from ..http import Http
from . import fnum

OKX = "https://www.okx.com/api/v5"
DERIBIT = "https://www.deribit.com/api/v2/public"
BARS = (("1Dutc", 86400), ("1H", 3600), ("1m", 60))    # coarse to fine; edges are refined
MAX_PAGES = 6


def _ms(d: datetime) -> int:
    return int(d.timestamp() * 1000)


def _dt(ms: int) -> datetime:
    return datetime.fromtimestamp(ms / 1000, UTC)


def parse_candles(d: dict) -> list[tuple[int, float, float, float]]:
    """OKX candles -> [(open ms, high, low, close)] oldest first."""
    rows = [(int(r[0]), float(r[2]), float(r[3]), float(r[4])) for r in d.get("data") or []]
    return sorted(rows)


def candles(http: Http, inst: str, bar: str, sec: int, start: datetime, end: datetime) -> list:
    """Bars of `bar` whose span overlaps [start, end), oldest first."""
    s, e = _ms(start) - sec * 1000, _ms(end)
    out: dict[int, tuple] = {}
    after = e
    for _ in range(MAX_PAGES):
        d = http.get(f"{OKX}/market/history-candles",
                     params={"instId": inst, "bar": bar, "after": str(after), "limit": "100"})
        rows = parse_candles(d)
        if not rows:
            break
        for r in rows:
            if r[0] + sec * 1000 > _ms(start) and r[0] < e:
                out[r[0]] = r
        after = rows[0][0]
        if after <= s:
            break
    return [out[k] for k in sorted(out)]


class Path:
    """High / low of the coin over a window and the first minute that crossed a level."""

    def __init__(self, http: Http, inst: str):
        self.http, self.inst = http, inst

    def _level_index(self, start: datetime, end: datetime) -> int:
        span = (end - start).total_seconds()
        return 0 if span > 3 * 86400 else 1 if span > 3 * 3600 else 2

    def scan(self, start: datetime, end: datetime, level: float, down: bool) -> dict:
        """High/low with their bar times, the first touch (minute, price), last close, source."""
        st = {"high": None, "high_ts": None, "low": None, "low_ts": None, "touch_ts": None, "touch_px": None,
              "last": None}
        self._walk(start, end, self._level_index(start, end), level, down, st)
        st["source"] = f"OKX {self.inst} (проксі Binance)"
        return st

    def _walk(self, s: datetime, e: datetime, i: int, level: float, down: bool,  # noqa: PLR0917
              st: dict) -> None:
        bar, sec = BARS[i]
        for t, h, lo, c in candles(self.http, self.inst, bar, sec, s, e):
            bs, be = _dt(t), _dt(t + sec * 1000)
            whole = bs >= s and be <= e
            if not whole and i < len(BARS) - 1:
                self._walk(max(bs, s), min(be, e), i + 1, level, down, st)
                continue
            if st["high"] is None or h > st["high"]:
                st["high"], st["high_ts"] = h, bs
            if st["low"] is None or lo < st["low"]:
                st["low"], st["low_ts"] = lo, bs
            st["last"] = c
            crossed = lo <= level if down else h >= level
            if crossed and st["touch_ts"] is None:
                if i < len(BARS) - 1:           # find the minute inside this bar
                    sub = {"high": None, "high_ts": None, "low": None, "low_ts": None, "touch_ts": None,
                           "touch_px": None, "last": None}
                    self._walk(bs, be, i + 1, level, down, sub)
                    st["touch_ts"], st["touch_px"] = sub["touch_ts"], sub["touch_px"]
                else:
                    st["touch_ts"], st["touch_px"] = bs, (lo if down else h)


def price_at(http: Http, coin: str, when: datetime) -> float | None:
    """OKX {COIN}-USDT 1-minute close at `when` (an estimate of an index settlement)."""
    rows = candles(http, f"{coin}-USDT", "1m", 60, when - timedelta(minutes=3), when)
    rows = [r for r in rows if r[0] < _ms(when)]       # the minute that ends at `when`
    return rows[-1][3] if rows else None


def parse_delivery(d: dict) -> dict[str, float]:
    return {r["date"]: float(r["delivery_price"]) for r in (d.get("result") or {}).get("data") or []}


def deribit_delivery(http: Http, instrument: str, expiry: datetime) -> float | None:
    """Deribit's settlement price of the expiry day (index name from the instrument: BTC-… / SOL_USDC-…)."""
    base = instrument.split("-", maxsplit=1)[0].lower()
    index = base if "_" in base else f"{base}_usd"
    days = max(1, int((datetime.now(UTC) - expiry).total_seconds() // 86400) + 2)
    d = http.get(f"{DERIBIT}/get_delivery_prices", params={"index_name": index, "count": min(days, 1000)})
    return parse_delivery(d).get(expiry.strftime("%Y-%m-%d"))


def parse_exercise(d: dict, instrument: str) -> float | None:
    for rec in d.get("data") or []:
        for x in rec.get("details") or []:
            if x.get("insId") == instrument:
                return fnum(x.get("px"))
    return None


def okx_exercise(http: Http, instrument: str) -> float | None:
    family = "-".join(instrument.split("-")[:2])
    d = http.get(f"{OKX}/public/delivery-exercise-history",
                 params={"instType": "OPTION", "instFamily": family, "limit": "100"})
    return parse_exercise(d, instrument)


class Sources:
    """What verify.py needs from the network, in one object (a fake one in tests)."""

    def __init__(self, http: Http, venues):
        self.http, self.venues = http, venues

    def status(self, venue: str, market_id: str) -> dict:
        return self.venues.status(venue, market_id)

    def path(self, coin: str, start: datetime, end: datetime, level: float, down: bool) -> dict:
        return Path(self.http, f"{coin}-USDT").scan(start, end, level, down)

    def settle(self, opt: dict, coin: str) -> tuple[float | None, str, bool]:
        """(price, source, is_estimate) of an expired option."""
        exp = datetime.fromisoformat(opt["expiry"])
        venue, inst = opt.get("venue"), opt.get("instrument", "")
        try:
            if venue == "deribit":
                px = deribit_delivery(self.http, inst, exp)
                if px:
                    return px, "Deribit: ціна поставки (delivery price)", False
            elif venue == "okx":
                px = okx_exercise(self.http, inst)
                if px:
                    return px, "OKX: ціна виконання (exercise)", False
        except Exception:  # noqa: BLE001 - fall back to the spot estimate
            pass
        px = price_at(self.http, coin, exp)
        return px, f"оцінка: OKX {coin}-USDT 1 хв о {exp:%H:%M} UTC", True
