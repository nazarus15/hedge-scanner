"""Shared HTTP client: gzip, retries with back-off on 429/5xx, a polite per-host rate limit."""

from __future__ import annotations

import time
from urllib.parse import urlencode, urlparse

import httpx

USER_AGENT = "crypto-arb-scanner/0.1 (read-only)"
# Bybit and Binance refuse US addresses (GitHub's runners). A relay in an EU region (relay/, a free Vercel
# function) fetches their PUBLIC market data for the scan: GET <relay>?u=<url>, header x-relay-token.
RELAY_HOSTS = ("api.bybit.com", "eapi.binance.com")


class VenueUnavailable(RuntimeError):
    """The venue refused us (geo-block 403/451) or is down: skip it for this run."""


class Http:
    # CLAUDE.md: at most 5 requests a second to a host (a scan is ~550 calls over 7 hosts: ~+1 min at most)
    def __init__(self, min_interval: float = 0.2, timeout: float = 30.0, retries: int = 4,
                 relay: str | None = None, relay_token: str | None = None):
        self.client = httpx.Client(timeout=timeout, headers={"User-Agent": USER_AGENT,
                                                             "Accept-Encoding": "gzip"},
                                   follow_redirects=True)
        self.min_interval = min_interval
        self.retries = retries
        self._last: dict[str, float] = {}
        self.calls = 0
        self.relay, self.relay_token = relay, relay_token

    def via_relay(self, host: str) -> bool:
        return bool(self.relay) and host in RELAY_HOSTS

    def get(self, url: str, params: dict | None = None) -> dict | list:
        host = urlparse(url).netloc
        for attempt in range(self.retries + 1):
            wait = self.min_interval - (time.monotonic() - self._last.get(host, 0.0))
            if wait > 0:
                time.sleep(wait)
            self._last[host] = time.monotonic()
            self.calls += 1
            try:
                if self.via_relay(host):
                    full = url + (("&" if "?" in url else "?") + urlencode(params) if params else "")
                    r = self.client.get(self.relay, params={"u": full},
                                        headers={"x-relay-token": self.relay_token or ""})
                else:
                    r = self.client.get(url, params=params)
            except httpx.HTTPError as e:
                if attempt == self.retries:
                    raise VenueUnavailable(f"{host}: {e}") from e
                time.sleep(1.5 * (attempt + 1))
                continue
            if r.status_code in (401, 403, 451):
                via = " via relay" if self.via_relay(host) else ""
                raise VenueUnavailable(f"{host}{via}: HTTP {r.status_code} (geo-blocked?)")
            if r.status_code == 400 and self.via_relay(host):     # the relay refused the path (not allowed)
                raise VenueUnavailable(f"{host} via relay: HTTP 400 {r.text[:60]}")
            if r.status_code == 429 or r.status_code >= 500:
                if attempt == self.retries:
                    raise VenueUnavailable(f"{host}: HTTP {r.status_code}")
                time.sleep(2.0 * (attempt + 1))
                continue
            r.raise_for_status()
            return r.json()
        raise VenueUnavailable(host)
