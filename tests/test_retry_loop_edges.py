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
CONFLICT = json.dumps({"status": "idempotency_key_in_progress", "message": "busy"}).encode()
SEARCH_ID = "9J1VrsN0ku2E6xW8M5Xh3zylpfZgIcba"
HTTP_DATE_RETRY_AFTER = "Tue, 01 Dec 2026 12:00:10 GMT"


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


def _async(
    handler: Callable[[httpx2.Request], httpx2.Response], max_retries: int = 2
) -> alsoasked.AsyncAlsoAskedClient:
    http = httpx2.AsyncClient(transport=httpx2.MockTransport(handler))
    return alsoasked.AsyncAlsoAskedClient(
        KEY, base_url=BASE, http_client=http, max_retries=max_retries
    )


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


def _failing_poll(request: httpx2.Request) -> httpx2.Response:
    if request.method == "POST":
        return httpx2.Response(200, content=_search("running"), headers=JSON)
    return httpx2.Response(500, content=INTERNAL, headers=JSON)


_SEARCH_KNOWN = (
    f"Search {SEARCH_ID} was created. To keep waiting for it, "
    f'call wait_for_search("{SEARCH_ID}"); don\'t perform it again.'
)


def _check_search_known(error: alsoasked.AlsoAskedError) -> None:
    assert not error.retryable
    assert error.search_id == SEARCH_ID
    first, _, last = error.message.partition(_SEARCH_KNOWN)
    assert first.endswith(" ")
    assert last.startswith(" No request ID; last response at ")


def test_a_poll_error_of_perform_search_is_not_retryable_and_says_the_search_exists() -> None:
    client = _sync(_failing_poll)
    _ = _seam(client, [0.0])
    with pytest.raises(alsoasked.ServerError) as performed:
        _ = client.perform_search(["beans", "peas"])
    _check_search_known(performed.value)
    with pytest.raises(alsoasked.ServerError) as waited:
        _ = client.wait_for_search(SEARCH_ID)
    assert waited.value.retryable
    assert "was created" not in waited.value.message


@pytest.mark.anyio
async def test_the_async_poll_error_of_perform_search_is_not_retryable_either() -> None:
    client = _async(_failing_poll)
    _ = _seam(client, [0.0])
    with pytest.raises(alsoasked.ServerError) as performed:
        _ = await client.perform_search(["beans", "peas"])
    _check_search_known(performed.value)
    with pytest.raises(alsoasked.ServerError) as waited:
        _ = await client.wait_for_search(SEARCH_ID)
    assert waited.value.retryable


def _gone_poll(typed: bool) -> Callable[[httpx2.Request], httpx2.Response]:
    body = json.dumps({"status": "not_found", "message": "gone"}).encode() if typed else b"{}"

    def handler(request: httpx2.Request) -> httpx2.Response:
        if request.method == "POST":
            return httpx2.Response(200, content=_search("running"), headers=JSON)
        return httpx2.Response(404, content=body, headers=JSON)

    return handler


def test_a_typed_not_found_poll_of_perform_search_has_no_search_known_sentence() -> None:
    client = _sync(_gone_poll(typed=True))
    _ = _seam(client, [0.0])
    with pytest.raises(alsoasked.NotFoundError) as typed:
        _ = client.perform_search(["beans", "peas"])
    assert not typed.value.retryable
    assert "was created" not in typed.value.message
    client = _sync(_gone_poll(typed=False))
    _ = _seam(client, [0.0])
    with pytest.raises(alsoasked.APIError) as untyped:
        _ = client.perform_search(["beans", "peas"])
    _check_search_known(untyped.value)


@pytest.mark.anyio
async def test_the_async_typed_not_found_poll_has_no_search_known_sentence_either() -> None:
    client = _async(_gone_poll(typed=True))
    _ = _seam(client, [0.0])
    with pytest.raises(alsoasked.NotFoundError) as typed:
        _ = await client.perform_search(["beans", "peas"])
    assert not typed.value.retryable
    assert "was created" not in typed.value.message


def test_poll_failure_after_a_retried_post_is_the_polls_own_error() -> None:
    replies = iter(
        [
            httpx2.Response(502, text="bad gateway", headers={"Content-Type": "text/html"}),
            httpx2.Response(200, content=_search("running"), headers=JSON),
            httpx2.Response(
                404,
                json={"status": "not_found", "message": "gone"},
                headers={**JSON, "X-Request-Id": "req_1", "CF-Ray": "8f01-LHR"},
            ),
        ]
    )
    client = _sync(lambda _request: next(replies))
    _ = _seam(client, [0.0])
    with pytest.raises(alsoasked.NotFoundError):
        _ = client.perform_search(["a", "b"])


def test_poll_decode_failure_keeps_the_posts_key_and_retry_after() -> None:
    key = "1f3b3bb6-1b7b-4b2d-9a4d-1bb5f7f0c0f1"
    replies = iter(
        [
            httpx2.Response(200, content=_search("running")),
            httpx2.Response(200, content=b"not json", headers={"Retry-After": "7"}),
        ]
    )
    client = _sync(lambda _request: next(replies))
    _ = _seam(client, [0.0])
    with pytest.raises(alsoasked.UnexpectedResponseError) as caught:
        _ = client.perform_search(["beans", "peas"], idempotency_key=key)
    assert caught.value.idempotency_key == key
    assert caught.value.retry_after == 7.0


def test_a_late_409_sleep_ends_start_search_at_the_conflict_budget() -> None:
    sent: list[str] = []

    def conflict(request: httpx2.Request) -> httpx2.Response:
        sent.append(request.method)
        return httpx2.Response(409, content=CONFLICT, headers={**JSON, "Retry-After": "14"})

    client = _sync(conflict)
    clock = _seam(client, [0.999], overrun=0.005)
    with pytest.raises(alsoasked.SearchOutcomeUnknownError) as caught:
        _ = client.start_search("beans")
    error = caught.value
    assert sent == ["POST"]
    assert error.attempts == 1
    assert error.retry_after == 14.0
    assert "another request is still using the idempotency key" in str(error)
    assert "6 minutes" in str(error)
    assert clock.sleeps == [pytest.approx(15.004)]
    assert clock.monotonic() == pytest.approx(15.004)


def test_a_late_409_sleep_past_the_wait_timeout_keeps_the_conflict_message() -> None:
    def conflict(_request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(409, content=CONFLICT, headers={**JSON, "Retry-After": "14"})

    client = _sync(conflict)
    clock = _seam(client, [0.0], overrun=0.005)
    with pytest.raises(alsoasked.SearchOutcomeUnknownError) as caught:
        _ = client.perform_search("beans", wait_timeout=14.002)
    error = caught.value
    assert error.attempts == 1
    assert error.retry_after == 14.0
    assert "another request is still using the idempotency key" in str(error)
    assert clock.sleeps == [pytest.approx(14.005)]


def test_a_late_409_sleep_past_the_deadline_keeps_the_conflict_message() -> None:
    sent: list[str] = []

    def conflict(request: httpx2.Request) -> httpx2.Response:
        sent.append(request.method)
        return httpx2.Response(409, content=CONFLICT, headers={**JSON, "Retry-After": "14"})

    client = _sync(conflict)
    clock = _seam(client, [0.0], overrun=0.005)
    with pytest.raises(alsoasked.SearchOutcomeUnknownError) as caught:
        _ = client.perform_search("beans", deadline=14.002)
    error = caught.value
    assert sent == ["POST"]
    assert error.attempts == 1
    assert error.retry_after == 14.0
    assert "another request is still using the idempotency key" in str(error)
    assert "6 minutes" in str(error)
    assert clock.sleeps == [pytest.approx(14.005)]


def test_a_typed_409_then_a_lost_response_keeps_the_conflict_message() -> None:
    sent: list[str] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        sent.append(request.method)
        if len(sent) == 1:
            return httpx2.Response(409, content=CONFLICT, headers={**JSON, "Retry-After": "1"})
        raise httpx2.ReadError("reset", request=request)

    client = _sync(handler, max_retries=0)
    clock = _seam(client, [0.0])
    with pytest.raises(alsoasked.SearchOutcomeUnknownError) as caught:
        _ = client.start_search("beans")
    error = caught.value
    assert sent == ["POST", "POST"]
    assert error.attempts == 2
    assert "another request is still using the idempotency key" in str(error)
    assert "6 minutes" in str(error)
    assert clock.sleeps == [1.0]


@pytest.mark.anyio
async def test_the_async_typed_409_then_a_lost_response_keeps_the_conflict_message() -> None:
    sent: list[str] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        sent.append(request.method)
        if len(sent) == 1:
            return httpx2.Response(409, content=CONFLICT, headers={**JSON, "Retry-After": "1"})
        raise httpx2.ReadError("reset", request=request)

    client = _async(handler, max_retries=0)
    _ = _seam(client, [0.0])
    with pytest.raises(alsoasked.SearchOutcomeUnknownError) as caught:
        _ = await client.start_search("beans")
    error = caught.value
    assert sent == ["POST", "POST"]
    assert error.attempts == 2
    assert "another request is still using the idempotency key" in str(error)
    assert "6 minutes" in str(error)


def test_a_typed_409_followed_by_a_500_uses_the_generic_message() -> None:
    replies = iter(
        [
            httpx2.Response(409, content=CONFLICT, headers={**JSON, "Retry-After": "1"}),
            httpx2.Response(500, content=INTERNAL, headers=JSON),
        ]
    )
    client = _sync(lambda _request: next(replies), max_retries=0)
    _ = _seam(client, [0.0])
    with pytest.raises(alsoasked.SearchOutcomeUnknownError) as caught:
        _ = client.start_search("beans")
    assert "another request is still using the idempotency key" not in str(caught.value)
    assert "To get it without paying twice, call" in str(caught.value)
    assert caught.value.attempts == 2


def test_wait_for_search_with_a_passed_deadline_sends_nothing_and_ends_with_not_sent() -> None:
    sent: list[str] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        sent.append(request.method)
        return httpx2.Response(200, content=_search("success"), headers=JSON)

    client = _sync(handler)
    _ = _seam(client, [0.0])
    with pytest.raises(alsoasked.SearchWaitTimeoutError) as caught:
        _ = client.wait_for_search(SEARCH_ID, deadline=0)
    error = caught.value
    assert sent == []
    assert error.search_id == SEARCH_ID
    assert error.last_search is None
    assert error.idempotency_key is None
    assert error.request_id is None
    assert error.ray_id is None
    assert error.credits is None
    assert error.rate_limit is None
    assert error.retry_after is None
    assert error.message.endswith(f"No request was sent, GET /search/{SEARCH_ID}.")
    assert "last attempt sent" not in error.message


def _rate_limited_headers() -> dict[str, str]:
    return {
        **JSON,
        "Retry-After": "0",
        "X-Request-Id": "req_1",
        "CF-Ray": "ray-1",
        "X-AlsoAsked-Credits": "9",
        "X-RateLimit-Limit": "10",
        "X-RateLimit-Remaining": "9",
        "X-RateLimit-Reset": "1796126700",
    }


def test_a_deadline_after_a_reset_is_a_timeout_carrying_the_earlier_429_metadata() -> None:
    sent = 0

    def handler(request: httpx2.Request) -> httpx2.Response:
        nonlocal sent
        sent += 1
        if sent == 1:
            return httpx2.Response(429, content=RATE_LIMITED, headers=_rate_limited_headers())
        raise httpx2.ConnectError("reset", request=request)

    client = _sync(handler, max_retries=2)
    clock = _seam(client, [0.0, 0.0], overrun=0.005)
    with pytest.raises(alsoasked.APITimeoutError) as caught:
        _ = client.get_account(deadline=1.002)
    error = caught.value
    assert sent == 2
    assert error.attempts == 2
    assert error.retry_after == 0.0
    assert (error.request_id, error.ray_id, error.credits) == ("req_1", "ray-1", 9)
    assert error.rate_limit is not None
    assert error.rate_limit.limit == 10
    assert "deadline passed before a response arrived" in str(error)
    assert clock.sleeps == [pytest.approx(1.005)]


def test_a_deadline_ending_a_retry_attempt_after_a_429_is_a_timeout() -> None:
    sent = 0
    holder: dict[str, VirtualClock] = {}

    def handler(request: httpx2.Request) -> httpx2.Response:
        nonlocal sent
        sent += 1
        if sent == 1:
            return httpx2.Response(429, content=RATE_LIMITED, headers=_rate_limited_headers())
        holder["clock"].sleep(1.0)
        raise httpx2.ConnectTimeout("timed out", request=request)

    client = _sync(handler, max_retries=2)
    holder["clock"] = _seam(client, [0.0, 0.0])
    with pytest.raises(alsoasked.APITimeoutError) as caught:
        _ = client.get_account(deadline=0.5)
    error = caught.value
    assert sent == 2
    assert error.attempts == 2
    assert error.request_id == "req_1"
    assert error.ray_id == "ray-1"
    assert error.credits == 9
    assert error.retry_after == 0.0


def test_a_cut_429_sleep_reports_http_date_retry_after_from_arrival() -> None:
    def limited(_request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(
            429,
            content=RATE_LIMITED,
            headers={**JSON, "Retry-After": HTTP_DATE_RETRY_AFTER},
        )

    client = _sync(limited)
    clock = _seam(client, [0.0])
    with pytest.raises(alsoasked.RateLimitError) as caught:
        _ = client.perform_search("beans", wait_timeout=5)
    assert caught.value.retry_after == 10.0
    assert clock.sleeps == [5.0]


def test_a_cut_poll_429_sleep_reports_http_date_retry_after_from_arrival() -> None:
    def limited(_request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(
            429,
            content=RATE_LIMITED,
            headers={**JSON, "Retry-After": HTTP_DATE_RETRY_AFTER},
        )

    client = _sync(limited)
    clock = _seam(client, [0.0])
    with pytest.raises(alsoasked.SearchWaitTimeoutError) as caught:
        _ = client.wait_for_search(SEARCH_ID, wait_timeout=5)
    assert caught.value.retry_after == 10.0
    assert clock.sleeps == [5.0]
