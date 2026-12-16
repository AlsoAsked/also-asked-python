"""Focused transport tests for local validation, retry and deadline branches.

The conformance scenarios exercise the wire behaviour; these cover the defensive and injected-client
branches that the frozen scenario corpus does not reach.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import json
import time

import httpx2
import pytest
from transport_support import KEY, record_sleep, response, transport
from typing_extensions import override

import alsoasked
from alsoasked import AlsoAskedClient, AsyncAlsoAskedClient
from alsoasked._call import Call, Deadline, SearchState
from alsoasked._engine import Sent, Sleep, Slept
from alsoasked._enums import Environment
from alsoasked._errors import (
    APIConnectionError,
    APIError,
    APITimeoutError,
    SearchOutcomeUnknownError,
)
from alsoasked._models import SearchInputs
from alsoasked._policy import Retry


def test_deadline_expiry_paths() -> None:
    client = transport()
    engine = client._engine_for(Call(method="GET", path="/account"))
    with pytest.raises(APITimeoutError) as caught:
        engine._raise_deadline_expired(None)
    assert "deadline passed" in str(caught.value)
    with pytest.raises(alsoasked.RateLimitError):
        engine._raise_deadline_expired(response(429, headers={"Retry-After": "3"}))
    wait_engine = client._engine_for(Call(method="GET", path="/search/abc123", search_id="abc123"))
    with pytest.raises(alsoasked.SearchWaitTimeoutError) as caught_wait:
        wait_engine._raise_deadline_expired(response(200, body=b"{}"))
    assert caught_wait.value.search_id == "abc123"
    state = SearchState(
        idempotency_key=None,
        search_inputs=None,
        first_sent_at=dt.datetime(2026, 1, 1, tzinfo=dt.UTC),
        search_id="abc123",
        last_retry_after=3.0,
    )
    state_engine = client._engine_for(
        Call(method="GET", path="/search/abc123", search_id="abc123", search_state=state)
    )
    with pytest.raises(alsoasked.SearchWaitTimeoutError) as caught_state_wait:
        state_engine._raise_deadline_expired(None)
    assert caught_state_wait.value.retry_after == 3.0
    assert Deadline(None, lambda: 0).expired() is False
    assert Deadline(0, lambda: 0).expired() is True


def test_error_builders_parse_http_date_retry_after_at_response_arrival() -> None:
    client = transport()
    arrived = 1_796_126_400.0
    client.clock.now = lambda: arrived + 100.0
    headers = {"Retry-After": "Tue, 01 Dec 2026 12:00:10 GMT"}
    redirect = response(302, headers=headers)
    redirect.arrived_at = arrived
    error = client.errors.unexpected_error(
        redirect,
        method="GET",
        path="/account",
        attempts=1,
        request_ids=(),
        ray_ids=(),
        idempotency_key=None,
    )
    assert error.retry_after == 10.0
    last_response = response(429, headers=headers)
    last_response.arrived_at = arrived
    state = SearchState(
        idempotency_key="key",
        search_inputs=SearchInputs(
            terms=("x",),
            language=None,
            region=None,
            depth=None,
            fresh=None,
            notify_webhooks=None,
            coordinates=None,
        ),
        first_sent_at=dt.datetime.fromtimestamp(arrived, dt.UTC),
    )
    with pytest.raises(SearchOutcomeUnknownError) as caught_outcome:
        client.errors.raise_outcome_unknown(
            state,
            RuntimeError("boom"),
            method="POST",
            path="/search",
            request_ids=(),
            ray_ids=(),
            response=last_response,
        )
    assert caught_outcome.value.retry_after == 10.0


def test_transport_retries_and_injected_client_edge() -> None:
    attempts: list[httpx2.Request] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        attempts.append(request)
        if len(attempts) == 1:
            return httpx2.Response(500, headers={"X-Request-Id": "req_1"}, content=b"<html>")
        return httpx2.Response(
            200,
            headers={"Content-Type": "application/json", "X-Request-Id": "req_2"},
            content=(
                b'{"id": "abc123", "email": "person@example.com", "name": "Person",'
                b' "credits": 1, "plan": "pro", "terms": [],'
                b' "created_at": "2026-01-01T00:00:00Z",'
                b' "updated_at": "2026-01-01T00:00:00Z", "deleted": false}'
            ),
        )

    http = httpx2.Client(transport=httpx2.MockTransport(handler))
    client = AlsoAskedClient(
        KEY,
        environment=Environment.SANDBOX,
        http_client=http,
        max_retries=1,
        max_retry_wait=60,
    )
    account = client.get_account()
    assert account.id == "abc123"
    assert len(attempts) == 2
    assert attempts[0].headers["Accept"] == "application/json"
    # httpx2 supplies its runtime's Accept-Encoding; the SDK must not set it itself.
    assert "Accept-Encoding" in attempts[0].headers
    assert attempts[0].headers["User-Agent"].startswith("also-asked-python/")
    client.close()
    http.close()


def test_transport_raises_after_retries_and_network_errors() -> None:
    attempts = 0

    def broken(request: httpx2.Request) -> httpx2.Response:
        nonlocal attempts
        attempts += 1
        raise httpx2.ConnectError("no route", request=request)

    http = httpx2.Client(transport=httpx2.MockTransport(broken))
    client = AlsoAskedClient(
        KEY,
        environment=Environment.SANDBOX,
        http_client=http,
        max_retries=1,
    )
    with pytest.raises(APIConnectionError) as caught:
        client.get_account()
    assert caught.value.attempts == 2
    assert attempts == 2

    def generic(request: httpx2.Request) -> httpx2.Response:
        raise RuntimeError("injected transport bug")

    http2 = httpx2.Client(transport=httpx2.MockTransport(generic))
    client2 = AlsoAskedClient(
        KEY, environment=Environment.SANDBOX, http_client=http2, max_retries=0
    )
    with pytest.raises(APIConnectionError):
        client2.get_account()
    client.close()
    client2.close()
    http.close()
    http2.close()


def test_confirm_deleted_false_paths() -> None:
    client = transport()
    http = httpx2.Client(
        transport=httpx2.MockTransport(
            lambda _request: httpx2.Response(200, json={"deleted": False})
        )
    )
    assert (
        client._confirm_deleted_sync(http, "abc", request_timeout=1, deadline=None, max_retries=0)
        is False
    )
    http.close()

    def bad(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(200, content=b"not json")

    http = httpx2.Client(transport=httpx2.MockTransport(bad))
    assert (
        client._confirm_deleted_sync(http, "abc", request_timeout=1, deadline=None, max_retries=0)
        is False
    )
    http.close()

    def failing(request: httpx2.Request) -> httpx2.Response:
        raise RuntimeError("boom")

    http = httpx2.Client(transport=httpx2.MockTransport(failing))
    assert (
        client._confirm_deleted_sync(http, "abc", request_timeout=1, deadline=None, max_retries=0)
        is False
    )
    http.close()


@pytest.mark.anyio
async def test_async_request_and_confirm_paths() -> None:
    calls = 0

    async def handler(request: httpx2.Request) -> httpx2.Response:
        nonlocal calls
        calls += 1
        if calls == 1:
            return httpx2.Response(500, content=b"broken")
        if request.url.path.endswith("/search/abc"):
            return httpx2.Response(200, json={"deleted": False})
        return httpx2.Response(
            200,
            json={
                "id": "abc123",
                "email": "person@example.com",
                "name": "Person",
                "credits": 1,
                "plan": "pro",
                "terms": [],
                "created_at": "2026-01-01T00:00:00Z",
                "updated_at": "2026-01-01T00:00:00Z",
                "deleted": False,
            },
        )

    http = httpx2.AsyncClient(transport=httpx2.MockTransport(handler))
    client = AsyncAlsoAskedClient(
        KEY,
        environment=Environment.SANDBOX,
        http_client=http,
        max_retries=1,
    )
    account = await client.get_account()
    assert account.id == "abc123"
    assert (
        await client._transport._confirm_deleted_async(
            http, "abc", request_timeout=1, max_retries=0
        )
        is False
    )
    await client.close()
    await http.aclose()


@pytest.mark.anyio
async def test_async_network_error_and_retry() -> None:
    calls = 0

    async def handler(request: httpx2.Request) -> httpx2.Response:
        nonlocal calls
        calls += 1
        raise httpx2.ConnectError("no route", request=request)

    http = httpx2.AsyncClient(transport=httpx2.MockTransport(handler))
    client = AsyncAlsoAskedClient(
        KEY,
        environment=Environment.SANDBOX,
        http_client=http,
        max_retries=1,
    )
    with pytest.raises(APIConnectionError):
        await client.get_account()
    assert calls == 2
    await client.close()
    await http.aclose()


def test_async_sleep_seam_sync_client_uses_clock() -> None:
    ticks: list[float] = []
    client = transport()
    client.clock.sleep = ticks.append
    client._sleep(0.25)
    client._sleep(0)
    assert ticks == [0.25]
    from alsoasked._policy import backoff

    assert backoff(1, 0.5) >= 0
    assert client._attempt_timeout(0).read == 0.001


def test_retry_loop_deadline_and_async_branches() -> None:
    # The request-level deadline is already expired before the first attempt.
    client = transport(max_retries=0)
    http = httpx2.Client(
        transport=httpx2.MockTransport(lambda _request: httpx2.Response(200, json={}))
    )
    with pytest.raises(APITimeoutError):
        client.request_sync(
            http,
            "GET",
            "/account",
            request_timeout=1,
            deadline=Deadline(-1, client.clock.monotonic),
        )
    http.close()


@pytest.mark.anyio
async def test_async_body_timeout_and_retry_branches() -> None:
    client = transport(max_retries=0)

    async def handler(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(500, headers={"CF-Ray": "ray", "X-Request-Id": "req"}, content=b"x")

    http = httpx2.AsyncClient(transport=httpx2.MockTransport(handler))
    with pytest.raises(SearchOutcomeUnknownError) as caught:
        await client.request_async(
            http,
            "POST",
            "/search",
            body={"terms": ["x"]},
            idempotency_key="1f3b3bb6-1b7b-4b2d-9a4d-1bb5f7f0c0f1",
            request_timeout=1,
            is_post=True,
            search_state=SearchState(
                idempotency_key="1f3b3bb6-1b7b-4b2d-9a4d-1bb5f7f0c0f1",
                search_inputs=SearchInputs(
                    terms=("x",),
                    language=None,
                    region=None,
                    depth=None,
                    fresh=None,
                    notify_webhooks=None,
                    coordinates=None,
                ),
                first_sent_at=dt.datetime(2026, 1, 1, tzinfo=dt.UTC),
            ),
        )
    assert caught.value.attempts == 1
    await http.aclose()


def test_sync_raw_response_failure_headers_and_deadline_cut() -> None:
    calls = 0

    def handler(request: httpx2.Request) -> httpx2.Response:
        nonlocal calls
        calls += 1
        return httpx2.Response(
            503,
            headers={"X-Request-Id": "req", "CF-Ray": "ray", "Retry-After": "10"},
            content=b"<html>",
        )

    client = transport(max_retries=3)
    client.clock.sleep = lambda _seconds: None
    http = httpx2.Client(transport=httpx2.MockTransport(handler))
    with pytest.raises(SearchOutcomeUnknownError):
        client.request_sync(
            http,
            "POST",
            "/search",
            body={"terms": ["x"]},
            idempotency_key="1f3b3bb6-1b7b-4b2d-9a4d-1bb5f7f0c0f1",
            request_timeout=1,
            deadline=Deadline(0.5, client.clock.monotonic),
            is_post=True,
            search_state=SearchState(
                idempotency_key="1f3b3bb6-1b7b-4b2d-9a4d-1bb5f7f0c0f1",
                search_inputs=SearchInputs(
                    terms=("x",),
                    language=None,
                    region=None,
                    depth=None,
                    fresh=None,
                    notify_webhooks=None,
                    coordinates=None,
                ),
                first_sent_at=dt.datetime(2026, 1, 1, tzinfo=dt.UTC),
            ),
        )
    assert calls == 1
    http.close()


def test_request_policy_poll_429_and_conflict() -> None:
    from alsoasked._policy import Retry, classify

    polled = classify(
        429,
        typed_status=None,
        is_post=False,
        poll=True,
        retry_after=999,
        retry_number=1,
        conflict_attempt=1,
        max_retry_wait=60,
        draw=lambda: 0,
    )
    assert isinstance(polled, Retry)
    conflict = classify(
        409,
        typed_status="idempotency_key_in_progress",
        is_post=True,
        poll=False,
        retry_after=2,
        retry_number=1,
        conflict_attempt=1,
        max_retry_wait=60,
        draw=lambda: 0,
    )
    assert isinstance(conflict, Retry)
    assert conflict.ambiguous is True
    typed = classify(
        500,
        typed_status="internal_server",
        is_post=True,
        poll=False,
        retry_after=None,
        retry_number=1,
        conflict_attempt=1,
        max_retry_wait=60,
        draw=lambda: 0,
    )
    assert isinstance(typed, Retry)
    assert typed.ambiguous is False


def test_wait_deadline_with_no_bound_and_post_without_state() -> None:
    client = transport(max_retries=0)
    http = httpx2.Client(
        transport=httpx2.MockTransport(lambda _request: httpx2.Response(500, content=b"x"))
    )
    with pytest.raises(APIError):
        client.request_sync(
            http,
            "POST",
            "/search",
            body={"terms": ["x"]},
            idempotency_key="1f3b3bb6-1b7b-4b2d-9a4d-1bb5f7f0c0f1",
            request_timeout=1,
            deadline=None,
            wait_deadline=Deadline(None, client.clock.monotonic),
            is_post=True,
        )
    http.close()

    def connect_error(request: httpx2.Request) -> httpx2.Response:
        raise httpx2.ConnectError("no route", request=request)

    http = httpx2.Client(transport=httpx2.MockTransport(connect_error))
    with pytest.raises(APIConnectionError):
        client.request_sync(
            http,
            "POST",
            "/search",
            body={"terms": ["x"]},
            idempotency_key="1f3b3bb6-1b7b-4b2d-9a4d-1bb5f7f0c0f1",
            request_timeout=1,
            deadline=None,
            is_post=True,
        )
    http.close()


def test_broken_response_body_retries_and_cuts() -> None:
    client = transport(max_retries=2)
    raw = httpx2.Response(
        503,
        headers={"Content-Encoding": "gzip", "X-Request-Id": "req", "CF-Ray": "ray"},
        stream=httpx2.ByteStream(b"not gzip"),
        request=httpx2.Request("POST", "https://example.invalid/v1.1/search"),
    )

    class Broken(httpx2.BaseTransport):
        @override
        def handle_request(self, request: httpx2.Request) -> httpx2.Response:
            return raw

    http = httpx2.Client(transport=Broken())
    with pytest.raises(SearchOutcomeUnknownError):
        client.request_sync(
            http,
            "POST",
            "/search",
            body={"terms": ["x"]},
            idempotency_key="1f3b3bb6-1b7b-4b2d-9a4d-1bb5f7f0c0f1",
            request_timeout=1,
            deadline=Deadline(0.5, client.clock.monotonic),
            is_post=True,
            search_state=SearchState(
                idempotency_key="1f3b3bb6-1b7b-4b2d-9a4d-1bb5f7f0c0f1",
                search_inputs=SearchInputs(
                    terms=("x",),
                    language=None,
                    region=None,
                    depth=None,
                    fresh=None,
                    notify_webhooks=None,
                    coordinates=None,
                ),
                first_sent_at=dt.datetime(2026, 1, 1, tzinfo=dt.UTC),
            ),
        )
    http.close()


def test_conflict_without_search_state_and_connection_wait_cut() -> None:
    client = transport(max_retries=1)
    http = httpx2.Client(
        transport=httpx2.MockTransport(
            lambda _request: httpx2.Response(409, json={"status": "idempotency_key_in_progress"})
        )
    )
    with pytest.raises(APITimeoutError):
        client.request_sync(
            http,
            "POST",
            "/search",
            body={"terms": ["x"]},
            idempotency_key="1f3b3bb6-1b7b-4b2d-9a4d-1bb5f7f0c0f1",
            request_timeout=1,
            deadline=None,
            conflict_deadline=Deadline(0, client.clock.monotonic),
            is_post=True,
        )
    http.close()

    def connect_error(request: httpx2.Request) -> httpx2.Response:
        raise httpx2.ConnectError("no route", request=request)

    http = httpx2.Client(transport=httpx2.MockTransport(connect_error))
    with pytest.raises(APITimeoutError):
        client.request_sync(
            http,
            "GET",
            "/account",
            request_timeout=1,
            deadline=None,
            wait_deadline=Deadline(0, client.clock.monotonic),
        )
    http.close()


@pytest.mark.anyio
async def test_async_generic_error_and_post_without_state() -> None:
    async def generic(request: httpx2.Request) -> httpx2.Response:
        raise RuntimeError("injected")

    client = transport(max_retries=0)
    http = httpx2.AsyncClient(transport=httpx2.MockTransport(generic))
    with pytest.raises(APIConnectionError):
        await client.request_async(
            http,
            "POST",
            "/search",
            body={"terms": ["x"]},
            idempotency_key="1f3b3bb6-1b7b-4b2d-9a4d-1bb5f7f0c0f1",
            request_timeout=1,
            is_post=True,
        )
    await http.aclose()

    async def connect_error(request: httpx2.Request) -> httpx2.Response:
        raise httpx2.ConnectError("no", request=request)

    client = transport(max_retries=1)
    http = httpx2.AsyncClient(transport=httpx2.MockTransport(connect_error))
    with pytest.raises(SearchOutcomeUnknownError):
        await client.request_async(
            http,
            "POST",
            "/search",
            body={"terms": ["x"]},
            idempotency_key="1f3b3bb6-1b7b-4b2d-9a4d-1bb5f7f0c0f1",
            request_timeout=1,
            is_post=True,
            search_state=SearchState(
                idempotency_key="1f3b3bb6-1b7b-4b2d-9a4d-1bb5f7f0c0f1",
                search_inputs=SearchInputs(
                    terms=("x",),
                    language=None,
                    region=None,
                    depth=None,
                    fresh=None,
                    notify_webhooks=None,
                    coordinates=None,
                ),
                first_sent_at=dt.datetime(2026, 1, 1, tzinfo=dt.UTC),
            ),
        )
    await http.aclose()


@pytest.mark.anyio
async def test_async_confirm_deleted_non_dict(monkeypatch: pytest.MonkeyPatch) -> None:
    client = transport()
    http = httpx2.AsyncClient(
        transport=httpx2.MockTransport(
            lambda _request: httpx2.Response(200, json={"deleted": False})
        )
    )
    monkeypatch.setattr(client.errors, "body_json", lambda _response: [])
    assert (
        await client._confirm_deleted_async(http, "abc", request_timeout=1, max_retries=0) is False
    )
    await http.aclose()


def test_sync_retry_response_without_cf_ray() -> None:
    calls = 0

    def handler(request: httpx2.Request) -> httpx2.Response:
        nonlocal calls
        calls += 1
        if calls == 1:
            return httpx2.Response(500, headers={"X-Request-Id": "req"}, content=b"x")
        return httpx2.Response(200, json={})

    client = transport(max_retries=1)
    client.clock.sleep = lambda _seconds: None
    http = httpx2.Client(transport=httpx2.MockTransport(handler))
    response, _ = client.request_sync(
        http,
        "POST",
        "/search",
        body={"terms": ["x"]},
        idempotency_key="1f3b3bb6-1b7b-4b2d-9a4d-1bb5f7f0c0f1",
        request_timeout=1,
        deadline=None,
        is_post=True,
    )
    assert response.status == 200
    http.close()


@pytest.mark.anyio
async def test_async_retry_response_without_cf_ray() -> None:
    calls = 0
    seen_async: list[bytes] = []

    async def handler(request: httpx2.Request) -> httpx2.Response:
        nonlocal calls
        calls += 1
        seen_async.append(request.content)
        if calls == 1:
            return httpx2.Response(500, headers={"X-Request-Id": "req"}, content=b"x")
        return httpx2.Response(200, json={})

    client = transport(max_retries=1)
    state = SearchState(
        idempotency_key="1f3b3bb6-1b7b-4b2d-9a4d-1bb5f7f0c0f1",
        search_inputs=SearchInputs(
            terms=("x",),
            language=None,
            region=None,
            depth=None,
            fresh=None,
            notify_webhooks=None,
            coordinates=None,
        ),
        first_sent_at=dt.datetime(2026, 1, 1, tzinfo=dt.UTC),
    )
    http = httpx2.AsyncClient(transport=httpx2.MockTransport(handler))
    response, _ = await client.request_async(
        http,
        "POST",
        "/search",
        body={"terms": ["x"]},
        idempotency_key="1f3b3bb6-1b7b-4b2d-9a4d-1bb5f7f0c0f1",
        request_timeout=1,
        is_post=True,
        search_state=state,
    )
    assert response.status == 200
    assert len(seen_async) == 2
    assert json.loads(seen_async[0])["async"] is False
    assert json.loads(seen_async[1])["async"] is True
    await http.aclose()


def test_sync_unreadable_response_without_ray_header() -> None:
    client = transport(max_retries=0)
    raw = httpx2.Response(
        503,
        headers={"Content-Encoding": "gzip", "X-Request-Id": "req"},
        stream=httpx2.ByteStream(b"not gzip"),
        request=httpx2.Request("POST", "https://example.invalid/v1.1/search"),
    )

    class Broken(httpx2.BaseTransport):
        @override
        def handle_request(self, request: httpx2.Request) -> httpx2.Response:
            return raw

    http = httpx2.Client(transport=Broken())
    with pytest.raises(APIError):
        client.request_sync(
            http,
            "POST",
            "/search",
            body={"terms": ["x"]},
            idempotency_key="1f3b3bb6-1b7b-4b2d-9a4d-1bb5f7f0c0f1",
            request_timeout=1,
            deadline=None,
            is_post=True,
        )
    http.close()


@pytest.mark.anyio
async def test_async_unreadable_response_flips_async_before_retry() -> None:
    client = transport(max_retries=1)
    state = SearchState(
        idempotency_key="1f3b3bb6-1b7b-4b2d-9a4d-1bb5f7f0c0f1",
        search_inputs=SearchInputs(
            terms=("x",),
            language=None,
            region=None,
            depth=None,
            fresh=None,
            notify_webhooks=None,
            coordinates=None,
        ),
        first_sent_at=dt.datetime(2026, 1, 1, tzinfo=dt.UTC),
        async_first=True,
    )
    sleeps: list[float] = []

    async def sleep(seconds: float) -> None:
        sleeps.append(seconds)

    client._async_sleep_seam = sleep
    seen_bodies: list[bytes] = []

    class Broken(httpx2.AsyncBaseTransport):
        @override
        async def handle_async_request(self, request: httpx2.Request) -> httpx2.Response:
            seen_bodies.append(request.content)
            return httpx2.Response(
                503,
                headers={"Content-Encoding": "gzip", "X-Request-Id": "req"},
                stream=httpx2.ByteStream(b"not gzip"),
                request=request,
            )

    http = httpx2.AsyncClient(transport=Broken())
    with pytest.raises(SearchOutcomeUnknownError):
        await client.request_async(
            http,
            "POST",
            "/search",
            body={"terms": ["x"]},
            idempotency_key="1f3b3bb6-1b7b-4b2d-9a4d-1bb5f7f0c0f1",
            request_timeout=1,
            is_post=True,
            search_state=state,
        )
    assert len(seen_bodies) == 2
    assert all(json.loads(body)["async"] is True for body in seen_bodies)
    assert sleeps
    await http.aclose()


def test_async_retry_sleep_is_cancellable(monkeypatch: pytest.MonkeyPatch) -> None:
    """A 429 sleep on the async client is awaitable and honouring task cancellation."""
    import asyncio

    calls = {"count": 0}

    def handler(request: httpx2.Request) -> httpx2.Response:
        calls["count"] += 1
        return httpx2.Response(
            429,
            headers={"Retry-After": "30"},
            json={"status": "rate_limit_exceeded", "message": "Slow down."},
        )

    async def run() -> None:
        async with httpx2.AsyncClient(transport=httpx2.MockTransport(handler)) as http:
            client = AsyncAlsoAskedClient(
                KEY, base_url="https://example.invalid/v1.1", http_client=http
            )
            with pytest.raises(TimeoutError):
                async with asyncio.timeout(1.0):
                    await client.get_account()
            assert calls["count"] == 1

    asyncio.run(run())


def test_sync_retry_state_is_per_call() -> None:
    """A concurrent successful call can't change another call's retry classification."""
    import threading

    gate = threading.Event()
    delete_first = threading.Event()
    seen = {"delete": 0}

    def handler(request: httpx2.Request) -> httpx2.Response:
        if request.method == "DELETE":
            seen["delete"] += 1
            if seen["delete"] == 1:
                delete_first.set()
                return httpx2.Response(
                    429,
                    headers={"Retry-After": "0"},
                    json={"status": "rate_limit_exceeded", "message": "Slow down."},
                )
            return httpx2.Response(
                404, json={"status": "not_found", "message": "Search not found."}
            )
        if request.url.path.endswith("/account"):
            delete_first.wait(timeout=2)
            return httpx2.Response(
                503,
                headers={"Content-Type": "text/html"},
                content=b"<html>busy</html>",
            )
        return httpx2.Response(200, json={"id": "abc123", "deleted": True})

    http = httpx2.Client(transport=httpx2.MockTransport(handler))
    client = AlsoAskedClient(KEY, base_url="https://example.invalid/v1.1", http_client=http)
    outcome: list[BaseException] = []

    def delete() -> None:
        try:
            client.delete_search("abc123")
        except BaseException as error:
            outcome.append(error)

    def account() -> None:
        try:
            client.get_account()
        except BaseException:
            pass
        finally:
            gate.set()

    first = threading.Thread(target=delete)
    second = threading.Thread(target=account)
    first.start()
    second.start()
    first.join(timeout=5)
    second.join(timeout=5)
    assert gate.is_set()
    assert len(outcome) == 1
    assert isinstance(outcome[0], alsoasked.NotFoundError), outcome


def test_a_small_request_timeout_is_not_the_default() -> None:
    """A set value is used as is; only None selects the 30 s default."""

    def handler(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(
            200,
            json={
                "id": "abc123",
                "status": "success",
                "deleted": False,
                "created_at": "2026-01-01T00:00:00Z",
                "updated_at": "2026-01-01T00:00:00Z",
                "queries": [],
            },
        )

    def observed(request_timeout: float | None) -> float | None:
        observed_limits: list[float | None] = []
        http = httpx2.Client(transport=httpx2.MockTransport(handler))
        original = http.build_request

        def build(*args: object, **kwargs: object) -> httpx2.Request:
            built = original(*args, **kwargs)  # type: ignore[arg-type]
            timeout = kwargs.get("timeout")
            limit = getattr(timeout, "read", None)
            observed_limits.append(limit)
            built.extensions["x-alsoasked-time-to-headers"] = limit
            return built

        http.build_request = build  # type: ignore[method-assign]
        client = AlsoAskedClient(
            KEY,
            base_url="https://example.invalid/v1.1",
            request_timeout=request_timeout,
            http_client=http,
        )
        client.start_search("coffee")
        return observed_limits.pop()

    assert observed(None) == 30.0
    assert observed(45.0) == 45.0
    assert observed(0.001) == 0.001


def test_sync_header_timeout_closes_the_response() -> None:
    client = transport(max_retries=0)
    ticks = iter([0.0, 100.0])
    client.clock.monotonic = lambda: next(ticks, 100.0)
    responses: list[httpx2.Response] = []

    class SlowTransport(httpx2.BaseTransport):
        @override
        def handle_request(self, request: httpx2.Request) -> httpx2.Response:
            response = httpx2.Response(200, json={})
            responses.append(response)
            return response

    http = httpx2.Client(transport=SlowTransport())
    with pytest.raises(APITimeoutError):
        client.request_sync(http, "GET", "/account", request_timeout=0.01, deadline=None)
    assert len(responses) == 1
    assert responses[0].is_closed
    http.close()


@pytest.mark.anyio
async def test_async_header_timeout_cuts_a_slow_response_short() -> None:
    client = transport(max_retries=0)

    async def handler(request: httpx2.Request) -> httpx2.Response:
        await asyncio.sleep(30)
        return httpx2.Response(200, json={})

    http = httpx2.AsyncClient(transport=httpx2.MockTransport(handler))
    started = time.monotonic()
    with pytest.raises(APITimeoutError):
        await client.request_async(http, "GET", "/account", request_timeout=0.05)
    assert time.monotonic() - started < 5
    await http.aclose()


@pytest.mark.anyio
async def test_async_retry_sleeps_cut_at_the_wait_bound() -> None:
    client = transport(max_retries=1)
    client._async_sleep_seam = lambda _seconds: record_sleep([], 0)

    async def handler(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(500, content=b"x")

    http = httpx2.AsyncClient(transport=httpx2.MockTransport(handler))
    with pytest.raises(APITimeoutError):
        await client.request_async(
            http,
            "POST",
            "/search",
            body={"terms": ["x"]},
            idempotency_key="1f3b3bb6-1b7b-4b2d-9a4d-1bb5f7f0c0f1",
            request_timeout=1,
            is_post=True,
            wait_deadline=Deadline(0, client.clock.monotonic),
        )
    await http.aclose()


@pytest.mark.anyio
async def test_async_response_retry_sleeps_cut_at_the_wait_bound() -> None:
    client = transport(max_retries=1)
    client._async_sleep_seam = lambda _seconds: record_sleep([], 0)

    async def handler(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(503, headers={"Retry-After": "10"}, content=b"x")

    http = httpx2.AsyncClient(transport=httpx2.MockTransport(handler))
    with pytest.raises(APITimeoutError):
        await client.request_async(
            http,
            "GET",
            "/account",
            request_timeout=1,
            wait_deadline=Deadline(0, client.clock.monotonic),
        )
    await http.aclose()


def test_the_engine_rejects_a_driver_that_does_not_return_sent() -> None:
    engine = transport()._engine_for(Call(method="GET", path="/account"))
    drive = engine.run()
    next(drive)
    with pytest.raises(TypeError, match="Sent"):
        drive.send(Slept())


def test_a_deadline_shorter_than_the_backoff_ends_a_connection_retry() -> None:
    engine = transport()._engine_for(
        Call(method="GET", path="/account", deadline=Deadline(0.001, lambda: 0.0))
    )
    drive = engine.run()
    next(drive)
    effect = drive.send(Sent(None, timed_out=False, error=OSError("reset"), sent_at=0.0))
    assert isinstance(effect, Sleep)
    with pytest.raises(APITimeoutError):
        drive.send(Slept())


def test_an_expired_conflict_budget_is_recorded_before_the_sleep() -> None:
    state = SearchState(
        idempotency_key="1f3b3bb6-1b7b-4b2d-9a4d-1bb5f7f0c0f1",
        search_inputs=SearchInputs(
            terms=("x",),
            language=None,
            region=None,
            depth=None,
            fresh=None,
            notify_webhooks=None,
            coordinates=None,
        ),
        first_sent_at=dt.datetime(2026, 1, 1, tzinfo=dt.UTC),
    )
    call = Call(
        method="POST",
        path="/search",
        is_post=True,
        search_state=state,
        conflict_deadline=Deadline(0.0, lambda: 0.0),
    )
    drive = transport()._engine_for(call)._retry(Retry(0.0, conflict=True), response(409))
    assert isinstance(next(drive), Sleep)
    assert state.conflict_budget_exhausted is True
    drive.close()


def test_a_successful_search_body_is_decoded_once(monkeypatch: pytest.MonkeyPatch) -> None:
    import alsoasked._codec as codec

    original = codec._parse_json
    calls: list[str] = []

    def counting(text: str) -> object:
        calls.append(text)
        return original(text)

    monkeypatch.setattr(codec, "_parse_json", counting)
    http = httpx2.Client(
        transport=httpx2.MockTransport(
            lambda _request: httpx2.Response(
                200, json={"id": "abc123", "status": "success", "queries": []}
            )
        )
    )
    client = AlsoAskedClient(KEY, environment=Environment.SANDBOX, http_client=http)
    assert client.get_search("abc123").id == "abc123"
    assert len(calls) == 1
    client.close()
    http.close()
