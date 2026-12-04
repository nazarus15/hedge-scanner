"""HttpClient: retries/backoff on 429/5xx and the 5 req/s limiter, with a fake clock (no network)."""

import httpx
import pytest

from hedge_scanner.collectors.http import USER_AGENT, HttpClient, RateLimiter


class FakeClock:
    """time.monotonic/time.sleep pair: sleeping advances the clock and is recorded."""

    def __init__(self):
        self.now = 1000.0
        self.sleeps: list[float] = []

    def __call__(self) -> float:
        return self.now

    def sleep(self, s: float) -> None:
        self.sleeps.append(s)
        self.now += s


def client(handler, clock: FakeClock, **kw) -> HttpClient:
    return HttpClient("https://example.test", transport=httpx.MockTransport(handler),
                      sleep=clock.sleep, clock=clock, **kw)


def test_429_then_200_respects_retry_after():
    calls = []

    def handler(req: httpx.Request) -> httpx.Response:
        calls.append(req)
        if len(calls) == 1:
            return httpx.Response(429, headers={"Retry-After": "3"})
        return httpx.Response(200, json={"ok": True})

    clock = FakeClock()
    assert client(handler, clock).get_json("/x", {"a": 1}) == {"ok": True}
    assert len(calls) == 2
    assert calls[0].method == "GET" and calls[0].url.params["a"] == "1"
    assert calls[0].headers["User-Agent"] == USER_AGENT
    assert clock.sleeps == [3.0]  # Retry-After honoured; the limiter needed no extra wait


def test_429_without_retry_after_uses_exponential_backoff():
    n = 0

    def handler(req):
        nonlocal n
        n += 1
        return httpx.Response(429) if n <= 2 else httpx.Response(200, json=[1])

    clock = FakeClock()
    assert client(handler, clock, backoff=0.5).get_json("/x") == [1]
    assert clock.sleeps == [0.5, 1.0]


def test_5xx_exhaustion_raises():
    n = 0

    def handler(req):
        nonlocal n
        n += 1
        return httpx.Response(503)

    clock = FakeClock()
    with pytest.raises(httpx.HTTPStatusError):
        client(handler, clock, retries=3, backoff=1.0).get_json("/x")
    assert n == 4  # first try + 3 retries
    assert clock.sleeps == [1.0, 2.0, 4.0]


def test_404_is_not_retried():
    n = 0

    def handler(req):
        nonlocal n
        n += 1
        return httpx.Response(404)

    with pytest.raises(httpx.HTTPStatusError):
        client(handler, FakeClock()).get_json("/x")
    assert n == 1


def test_transport_error_retried_then_ok():
    n = 0

    def handler(req):
        nonlocal n
        n += 1
        if n == 1:
            raise httpx.ConnectError("boom", request=req)
        return httpx.Response(200, json={})

    clock = FakeClock()
    assert client(handler, clock).get_json("/x") == {}
    assert clock.sleeps == [1.0]


def test_rate_limiter_spacing_fake_clock():
    clock = FakeClock()
    lim = RateLimiter(5.0, clock=clock, sleep=clock.sleep)
    stamps = []
    for _ in range(6):
        lim.wait()
        stamps.append(clock.now)
    gaps = [b - a for a, b in zip(stamps, stamps[1:], strict=False)]
    assert gaps == pytest.approx([0.2] * 5)
    # after an idle period no wait is needed
    clock.now += 10
    n_sleeps = len(clock.sleeps)
    lim.wait()
    assert len(clock.sleeps) == n_sleeps


def test_client_requests_are_spaced_5_per_second():
    seen = []
    clock = FakeClock()

    def handler(req):
        seen.append(clock.now)
        return httpx.Response(200, json={})

    c = client(handler, clock)
    for _ in range(5):
        c.get_json("/x")
    assert seen[-1] - seen[0] == pytest.approx(0.8)
