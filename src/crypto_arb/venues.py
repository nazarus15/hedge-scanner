"""Live adapter over the collectors: one place that knows which venue serves what, caches books for
one scan, and records venue health instead of failing the scan."""

from __future__ import annotations

import logging

from .collectors import binance, bybit, deribit, kalshi, okx, polymarket
from .config import Config
from .http import Http, VenueUnavailable
from .models import Contract, Level, OptionQuote

log = logging.getLogger(__name__)
OPTION_ASKS = {"deribit": deribit.asks, "okx": okx.asks, "bybit": bybit.asks, "binance": binance.asks}


class LiveVenues:
    def __init__(self, cfg: Config, http: Http | None = None):
        self.cfg = cfg
        self.http = http or Http()
        self._books: dict[str, tuple[list[Level], list[Level]]] = {}
        self._opt: dict[str, list[Level]] = {}
        self._cache: dict = {}
        self.blocked: set[str] = set()

    def _run(self, venue: str, health: dict, fn, *args):
        if not self.cfg.enabled(venue) or venue in self.blocked:
            return []
        h = health.setdefault(venue, {"ok": True, "n": 0, "error": ""})
        try:
            out = fn(*args)
            h["n"] += len(out)
            return out
        except VenueUnavailable as e:
            self.blocked.add(venue)          # geo-block: do not retry for the other coins
            h.update(ok=False, error=str(e))
        except Exception as e:  # noqa: BLE001 - one venue must not stop the scan
            log.warning("%s: %s", venue, e)
            h.update(ok=False, error=f"{type(e).__name__}: {e}"[:200])
        return []

    def contracts(self, coin: str, spec: dict, health: dict) -> list[Contract]:
        out = []
        if spec.get("pm"):
            out += self._run("polymarket", health, polymarket.discover, self.http, coin, spec["pm"])
        if spec.get("kalshi"):
            out += self._run("kalshi", health, kalshi.discover, self.http, coin, spec["kalshi"])
        return out

    def options(self, coin: str, spec: dict, health: dict) -> list[OptionQuote]:
        out = []
        if spec.get("deribit"):
            out += self._run("deribit", health, deribit.fetch, self.http, coin, spec["deribit"], self._cache)
        if spec.get("okx"):
            out += self._run("okx", health, okx.fetch, self.http, coin, spec["okx"])
        if spec.get("bybit"):
            out += self._run("bybit", health, bybit.fetch, self.http, coin, spec["bybit"])
        if spec.get("binance"):
            out += self._run("binance", health, binance.fetch, self.http, coin, spec["binance"], self._cache)
        return out

    def spots(self, coins: list[str]) -> dict[str, float]:
        try:
            return okx.spot_usdt(self.http, coins)
        except Exception as e:  # noqa: BLE001 - fall back to option index prices
            log.warning("spot: %s", e)
            return {}

    def book(self, c: Contract) -> tuple[list[Level], list[Level]]:
        if c.key not in self._books:
            mod = polymarket if c.venue == "polymarket" else kalshi
            self._books[c.key] = mod.book(self.http, c)
        return self._books[c.key]

    def opt_asks(self, o: OptionQuote) -> list[Level]:
        if o.key not in self._opt:
            self._opt[o.key] = OPTION_ASKS[o.venue](self.http, o)
        return self._opt[o.key]

    def status(self, venue: str, market_id: str) -> dict:
        mod = polymarket if venue == "polymarket" else kalshi
        return mod.status(self.http, market_id)
