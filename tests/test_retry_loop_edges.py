"""Edges of the retry loop: a late 429 sleep, jitter draws, and a zero wait timeout."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

import httpx2
import pytest
from conformance_support.inprocess import VirtualClock

import alsoasked

if TYPE_CHECKING:
    from collections.abc import Callable

KEY = "aa-sandbox-" + "0" * 32
BASE = "http://127.0.0.1:9/v1.1"
JSON = {"Content-Type": "application/json"}
RATE_LIMITED = json.dumps({"status": "rate_limit_exceeded", "message": "slow down"}).encode()
INTERNAL = json.dumps({"status": "internal_server", "message": "x"}).encode()
SEARCH_ID = "9J1VrsN0ku2E6xW8M5Xh3zylpfZgIcba"


def _search(status: str) -> bytes:
    return json.dumps({"id": SEARCH_ID, "status": status, "queries": []}).encode()


def _seam(
    client: alsoasked.AlsoAskedClient | alsoasked.AsyncAlsoAskedClient,
    draws: list[float],
    overrun: float = 0.0,
) -> VirtualClock:
    clock = VirtualClock(1_796_126_400.0, sleep_overrun=overrun)
    transport = client._transport  # pyright: ignore[reportPrivateUsage]
    transport.clock.now, transport.clock.monotonic = clock.now, clock.monotonic
    transport.clock.sleep = clock.sleep
    remaining = iter(draws)
    transport.random = lambda: next(remaining, draws[-1])
    transport._async_sleep_seam = lambda seconds: _async_sleep(clock, seconds)  # pyright: ignore[reportPrivateUsage]
    return clock


async def _async_sleep(clock: VirtualClock, seconds: float) -> None:
    clock.sleep(seconds)


def _sync(
    handler: Callable[[httpx2.Request], httpx2.Response], max_retries: int = 2
) -> alsoasked.AlsoAskedClient:
    http = httpx2.Client(transport=httpx2.MockTransport(handler))
    return alsoasked.AlsoAskedClient(KEY, base_url=BASE, http_client=http, max_retries=max_retries)


def _async(handler: Callable[[httpx2.Request], httpx2.Response]) -> alsoasked.AsyncAlsoAskedClient:
    http = httpx2.AsyncClient(transport=httpx2.MockTransport(handler))
    return alsoasked.AsyncAlsoAskedClient(KEY, base_url=BASE, http_client=http)


def _rate_limited(_request: httpx2.Request) -> httpx2.Response:
    return httpx2.Response(
        429, content=RATE_LIMITED, headers={**JSON, "Retry-After": "10", "Request-Id": "req_1"}
    )


def test_a_429_sleep_returning_late_past_the_wait_timeout_raises_the_rate_limit_error() -> None:
    sent: list[str] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        sent.append(request.method)
        return _rate_limited(request)

    client = _sync(handler)
    clock = _seam(client, [0.5], overrun=0.005)
    with pytest.raises(alsoasked.RateLimitError) as caught:
        _ = client.perform_search("beans", wait_timeout=10.502)
    assert caught.value.attempts == 1
    assert sent == ["POST"]
    assert clock.sleeps == [10.505]


@pytest.mark.anyio
async def test_the_async_late_429_sleep_raises_the_rate_limit_error_too() -> None:
    client = _async(_rate_limited)
    _ = _seam(client, [0.5], overrun=0.005)
    with pytest.raises(alsoasked.RateLimitError) as caught:
        _ = await client.perform_search("beans", wait_timeout=10.502)
    assert caught.value.attempts == 1


def _long_retry_after_then_accepted() -> Callable[[httpx2.Request], httpx2.Response]:
    replies = iter(
        [
            httpx2.Response(429, content=RATE_LIMITED, headers={**JSON, "Retry-After": "1500"}),
            httpx2.Response(202, content=_search("running"), headers=JSON),
        ]
    )
    return lambda _request: next(replies)


def test_start_search_waits_out_a_retry_after_longer_than_the_wait_timeout() -> None:
    http = httpx2.Client(transport=httpx2.MockTransport(_long_retry_after_then_accepted()))
    client = alsoasked.AlsoAskedClient(KEY, base_url=BASE, http_client=http, max_retry_wait=3600.0)
    clock = _seam(client, [0.0])
    assert client.start_search("beans").id == SEARCH_ID
    assert clock.sleeps == [1500.0]


@pytest.mark.anyio
async def test_the_async_start_search_waits_out_a_long_retry_after_too() -> None:
    http = httpx2.AsyncClient(transport=httpx2.MockTransport(_long_retry_after_then_accepted()))
    client = alsoasked.AsyncAlsoAskedClient(
        KEY, base_url=BASE, http_client=http, max_retry_wait=3600.0
    )
    clock = _seam(client, [0.0])
    assert (await client.start_search("beans")).id == SEARCH_ID
    assert clock.sleeps == [1500.0]


def test_an_attempt_that_ends_the_call_draws_no_jitter() -> None:
    replies = iter(
        [
            httpx2.Response(429, content=RATE_LIMITED, headers={**JSON, "Retry-After": "1"}),
            httpx2.Response(429, content=RATE_LIMITED, headers={**JSON, "Retry-After": "2"}),
            httpx2.Response(500, content=INTERNAL, headers=JSON),
            httpx2.Response(500, content=INTERNAL, headers=JSON),
        ]
    )
    client = _sync(lambda _request: next(replies), max_retries=1)
    clock = _seam(client, [0.0, 0.0, 0.5])
    with pytest.raises(alsoasked.RateLimitError):
        _ = client.get_account()
    with pytest.raises(alsoasked.ServerError):
        _ = client.get_account()
    assert clock.sleeps == [1.0, 0.5]


def _poll_handler(status: str, sent: list[str]) -> Callable[[httpx2.Request], httpx2.Response]:
    def handler(request: httpx2.Request) -> httpx2.Response:
        sent.append(request.method)
        return httpx2.Response(200, content=_search(status), headers=JSON)

    return handler


def test_a_zero_wait_timeout_sends_one_get_and_returns_a_complete_search() -> None:
    sent: list[str] = []
    client = _sync(_poll_handler("success", sent))
    _ = _seam(client, [0.0])
    assert client.wait_for_search(SEARCH_ID, wait_timeout=0).id == SEARCH_ID
    assert sent == ["GET"]


def test_a_zero_wait_timeout_raises_with_the_last_search_when_it_is_still_running() -> None:
    sent: list[str] = []
    client = _sync(_poll_handler("running", sent))
    _ = _seam(client, [0.0])
    with pytest.raises(alsoasked.SearchWaitTimeoutError) as caught:
        _ = client.wait_for_search(SEARCH_ID, wait_timeout=0)
    assert sent == ["GET"]
    assert caught.value.last_search is not None


@pytest.mark.anyio
async def test_the_async_zero_wait_timeout_sends_one_get() -> None:
    sent: list[str] = []
    client = _async(_poll_handler("running", sent))
    _ = _seam(client, [0.0])
    with pytest.raises(alsoasked.SearchWaitTimeoutError):
        _ = await client.wait_for_search(SEARCH_ID, wait_timeout=0)
    assert sent == ["GET"]


def test_a_polls_429_backoff_restarts_after_another_response() -> None:
    replies = iter(
        [
            httpx2.Response(429, content=RATE_LIMITED, headers=JSON),
            httpx2.Response(500, content=INTERNAL, headers=JSON),
            httpx2.Response(429, content=RATE_LIMITED, headers=JSON),
            httpx2.Response(200, content=_search("success"), headers=JSON),
        ]
    )
    client = _sync(lambda _request: next(replies))
    clock = _seam(client, [0.0])
    assert client.wait_for_search(SEARCH_ID).id == SEARCH_ID
    assert clock.sleeps == [0.5, 0.5, 0.5]
