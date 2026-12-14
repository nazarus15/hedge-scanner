"""Shared HTTP client: gzip, retries with back-off on 429/5xx, a polite per-host rate limit."""

from __future__ import annotations

import time
from urllib.parse import urlparse

import httpx

USER_AGENT = "crypto-arb-scanner/0.1 (read-only)"


class VenueUnavailable(RuntimeError):
    """The venue refused us (geo-block 403/451) or is down: skip it for this run."""


class Http:
    def __init__(self, min_interval: float = 0.12, timeout: float = 30.0, retries: int = 4):
        self.client = httpx.Client(timeout=timeout, headers={"User-Agent": USER_AGENT,
                                                             "Accept-Encoding": "gzip"},
                                   follow_redirects=True)
        self.min_interval = min_interval
        self.retries = retries
        self._last: dict[str, float] = {}
        self.calls = 0

    def get(self, url: str, params: dict | None = None) -> dict | list:
        host = urlparse(url).netloc
        for attempt in range(self.retries + 1):
            wait = self.min_interval - (time.monotonic() - self._last.get(host, 0.0))
            if wait > 0:
                time.sleep(wait)
            self._last[host] = time.monotonic()
            self.calls += 1
            try:
                r = self.client.get(url, params=params)
            except httpx.HTTPError as e:
                if attempt == self.retries:
                    raise VenueUnavailable(f"{host}: {e}") from e
                time.sleep(1.5 * (attempt + 1))
                continue
            if r.status_code in (403, 451):
                raise VenueUnavailable(f"{host}: HTTP {r.status_code} (geo-blocked?)")
            if r.status_code == 429 or r.status_code >= 500:
                if attempt == self.retries:
                    raise VenueUnavailable(f"{host}: HTTP {r.status_code}")
                time.sleep(2.0 * (attempt + 1))
                continue
            r.raise_for_status()
            return r.json()
        raise VenueUnavailable(host)
