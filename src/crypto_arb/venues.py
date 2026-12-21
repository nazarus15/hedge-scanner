"""Live adapter over the collectors: one place that knows which venue serves what, caches books for
one scan, and records venue health instead of failing the scan."""

from __future__ import annotations

import logging
import time

from .collectors import binance, bybit, deribit, kalshi, okx, polymarket
from .config import Config
from .feed import FEED_VENUES, Feed
from .http import Http, VenueUnavailable
from .models import Contract, Level, OptionQuote

log = logging.getLogger(__name__)
OPTION_BOOKS = {"deribit": deribit.book, "okx": okx.book}   # both sides: R2 sells a leg
OPTION_ASKS = {"deribit": deribit.asks, "okx": okx.asks, "bybit": bybit.asks, "binance": binance.asks}


class LiveVenues:
    def __init__(self, cfg: Config, http: Http | None = None, feed: Feed | None = None,
                 direct_feed_venues: bool = True):
        self.cfg = cfg
        self.direct_feed_venues = direct_feed_venues   # False on US runners: those venues geo-block them
        self.feed = feed if feed and -10.0 <= feed.age_min <= cfg.feed_max_age_min else None
        self.stale_feed = feed if feed and not self.feed else None
        self.http = http or Http()
        self._books: dict[str, tuple[list[Level], list[Level]]] = {}
        self._opt: dict[str, list[Level]] = {}
        self._cache: dict = {}
        self._kalshi_series: list[dict] | None = None
        self.blocked: set[str] = set()
        self.via: dict[str, str] = {}      # bybit / binance: "direct" (or relay) | "feed", per scan

    def _run(self, venue: str, health: dict, fn, *args):
        if not self.cfg.enabled(venue) or venue in self.blocked:
            return []
        h = health.setdefault(venue, {"ok": True, "n": 0, "error": ""})
        t0 = time.monotonic()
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
        finally:
            h["sec"] = round(h.get("sec", 0.0) + time.monotonic() - t0, 1)
        return []

    def contracts(self, coin: str, spec: dict, health: dict) -> list[Contract]:
        out = []
        if spec.get("pm"):
            out += self._run("polymarket", health, polymarket.discover, self.http, coin, spec["pm"])
        if spec.get("kalshi"):
            if self._kalshi_series is None:      # one /series call per scan: new one-touch series appear
                try:
                    self._kalshi_series = kalshi.list_series(self.http)
                except Exception as e:  # noqa: BLE001
                    log.warning("kalshi series: %s", e)
                    self._kalshi_series = []
            extra = kalshi.series_candidates(self._kalshi_series, coin)
            out += self._run("kalshi", health, kalshi.discover, self.http, coin, spec["kalshi"], extra)
        return out

    def options(self, coin: str, spec: dict, health: dict) -> list[OptionQuote]:
        out = []
        if spec.get("deribit"):
            out += self._run("deribit", health, deribit.fetch, self.http, coin, spec["deribit"], self._cache)
        if spec.get("okx"):
            out += self._run("okx", health, okx.fetch, self.http, coin, spec["okx"])
        for v in FEED_VENUES:
            if spec.get(v) and self.cfg.enabled(v):
                out += self._feed_or_direct(v, coin, spec, health)
        return out

    def _feed_or_direct(self, v: str, coin: str, spec: dict, health: dict) -> list[OptionQuote]:
        """Bybit/Binance: live (directly outside the US, through the EU relay on GitHub's runners), the PC
        feed while fresh as the fallback."""
        if self.direct_feed_venues and v not in self.blocked and self.via.get(v) != "feed":
            if v == "bybit":
                got = self._run(v, health, bybit.fetch, self.http, coin, spec[v])
            else:
                got = self._run(v, health, binance.fetch, self.http, coin, spec[v], self._cache)
            if v not in self.blocked:
                self.via[v] = "direct"
                health[v]["via"] = "relay" if self.http.via_relay(bybit.HOST if v == "bybit"
                                                                    else binance.HOST) else "direct"
                return got
            if not self.feed:
                return got
            health.pop(v, None)
        if self.feed:
            self.via[v] = "feed"
            got = [o for o in self.feed.options if o.venue == v and o.coin == coin]
            fh = self.feed.health.get(v, {})
            h = health.setdefault(v, {"ok": bool(fh.get("ok", False)), "n": 0,
                                      "error": fh.get("error", "" if fh else "немає у фіді з ПК"),
                                      "via": "pc-feed"})
            h["n"] += len(got)
            h["age_min"] = round(self.feed.age_min, 1)
            return got
        if v in self.blocked and v in health:          # refused already this scan: keep the venue's own error
            return []
        health[v] = {"ok": False, "n": 0, "error": (
            (f"фід з ПК датований майбутнім ({-self.stale_feed.age_min:.0f} хв): годинник ПК поспішає"
             if self.stale_feed.age_min < 0 else f"фід з ПК застарів ({self.stale_feed.age_min:.0f} хв)")
            + ", ретранслятор не налаштований (RELAY_URL)"
            if self.stale_feed else "немає ні ретранслятора (RELAY_URL), ні фіду з ПК")}
        return []

    def quote_note(self, o: OptionQuote) -> str | None:
        if self.via.get(o.venue) == "feed":
            return f"котирування {o.venue} з ПК, {self.feed.age_min:.0f} хв тому — перевір перед входом"
        return None

    def spots(self, coins: list[str]) -> dict[str, float]:
        try:
            return okx.spot_usdt(self.http, coins)
        except Exception as e:  # noqa: BLE001 - fall back to option index prices
            log.warning("spot: %s", e)
            return {}

    def perp(self, coin: str) -> dict | None:
        """OKX USDT perpetual (price, 8 h funding) for the futures hedge; cached for the scan."""
        k = "perp:" + coin
        if k not in self._cache:
            try:
                self._cache[k] = okx.perp(self.http, coin)
            except Exception as e:  # noqa: BLE001 - no perp: no futures hedge for the coin
                log.warning("perp %s: %s", coin, e)
                self._cache[k] = None
        return self._cache[k]

    def book(self, c: Contract) -> tuple[list[Level], list[Level]]:
        if c.key not in self._books:
            mod = polymarket if c.venue == "polymarket" else kalshi
            self._books[c.key] = mod.book(self.http, c)
        return self._books[c.key]

    def opt_asks(self, o: OptionQuote) -> list[Level]:
        if self.feed and self.via.get(o.venue) == "feed":
            book = self.feed.books.get(o.key)
            if book:
                return [Level(p, s) for p, s in book]
            # the PC fetched books only for its own candidates: fall back to the quote's best ask
            return [Level(o.ask, o.ask_size)] if o.ask and o.ask_size else []
        if o.key not in self._opt:
            self._opt[o.key] = OPTION_ASKS[o.venue](self.http, o)
        return self._opt[o.key]

    def opt_book(self, o: OptionQuote) -> tuple[list[Level], list[Level]]:
        """(asks, bids) of a Deribit/OKX option, cached for the scan."""
        k = "book:" + o.key
        if k not in self._cache:
            self._cache[k] = OPTION_BOOKS[o.venue](self.http, o)
        return self._cache[k]

    def digitals(self, coin: str, close, health: dict) -> list[Contract]:
        """Kalshi "above X at <close>" markets (R2)."""
        return self._run("kalshi", health, kalshi.discover_digital, self.http, coin, close)

    def status(self, venue: str, market_id: str) -> dict:
        mod = polymarket if venue == "polymarket" else kalshi
        return mod.status(self.http, market_id)
