"""Shared HTTP layer for collectors: rate limit (≤5 req/s), retries with backoff on 429/5xx.

Read-only GET requests only. A transport can be injected (httpx.MockTransport) for tests.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable

import httpx

USER_AGENT = "hedge-scanner/0.2 (read-only market data)"
RETRY_STATUSES = {429, 500, 502, 503, 504}


class RateLimiter:
    """Minimal interval limiter: at most `rate` calls per second (shared by threads)."""

    def __init__(self, rate: float = 5.0, clock: Callable[[], float] = time.monotonic,
                 sleep: Callable[[float], None] = time.sleep):
        self.min_interval = 1.0 / rate
        self._clock, self._sleep = clock, sleep
        self._next = 0.0
        self._lock = threading.Lock()

    def wait(self) -> None:
        with self._lock:
            now = self._clock()
            if now < self._next:
                self._sleep(self._next - now)
                now = self._next
            self._next = now + self.min_interval


class HttpClient:
    """GET-only JSON client with rate limit and exponential backoff."""

    def __init__(self, base_url: str, *, rate: float = 5.0, retries: int = 4, backoff: float = 1.0,
                 timeout: float = 20.0, transport: httpx.BaseTransport | None = None,
                 sleep: Callable[[float], None] = time.sleep,
                 clock: Callable[[], float] = time.monotonic):
        self._http = httpx.Client(base_url=base_url, timeout=timeout, transport=transport,
                                  headers={"User-Agent": USER_AGENT, "Accept": "application/json"})
        self.limiter = RateLimiter(rate, clock=clock, sleep=sleep)
        self.retries, self.backoff, self._sleep = retries, backoff, sleep

    def get_json(self, path: str, params: dict | None = None):
        attempt = 0
        while True:
            self.limiter.wait()
            try:
                r = self._http.get(path, params=params)
            except httpx.TransportError:
                if attempt >= self.retries:
                    raise
                self._sleep(self._delay(attempt, None))
                attempt += 1
                continue
            if r.status_code in RETRY_STATUSES and attempt < self.retries:
                self._sleep(self._delay(attempt, r.headers.get("Retry-After")))
                attempt += 1
                continue
            r.raise_for_status()
            return r.json()

    def _delay(self, attempt: int, retry_after: str | None) -> float:
        if retry_after:
            try:
                return min(float(retry_after), 60.0)
            except ValueError:
                pass
        return min(self.backoff * 2**attempt, 30.0)

    def close(self) -> None:
        self._http.close()
