"""Focused transport tests for local validation, retry and deadline branches.

The conformance scenarios exercise the wire behaviour; these cover the defensive and injected-client
branches that the frozen scenario corpus does not reach (plan section 4.1).
"""

from __future__ import annotations

import asyncio
import datetime as dt
import json
import platform
import time
import zlib
from typing import TYPE_CHECKING, Any, cast

import httpx2
import pytest
from typing_extensions import override

import alsoasked
from alsoasked import AlsoAskedClient, AsyncAlsoAskedClient, Coordinates

if TYPE_CHECKING:
    from collections.abc import Iterator
from alsoasked._body import BodyFailureError, BodyReader, BodyTimeoutError
from alsoasked._call import _Call, _Deadline, _SearchState
from alsoasked._codec import DecodeError
from alsoasked._config import (
    ClientConfig,
    _runtime_user_agent,
    make_config,
    validate_base_url,
    validate_coordinates,
    validate_idempotency_key,
    validate_search_id,
    validate_terms,
)
from alsoasked._decoding import BodyDecodeError
from alsoasked._enums import Environment
from alsoasked._errors import (
    APIConnectionError,
    APIError,
    APITimeoutError,
    AuthenticationError,
    BadRequestError,
    ConfigurationError,
    SearchOutcomeUnknownError,
    ServerError,
    UnexpectedResponseError,
)
from alsoasked._models import SearchInputs
from alsoasked._response import Response, _header_datetime, parse_retry_after
from alsoasked._transport import Transport

KEY = "aa-sandbox-0000000000000000"


def response(
    status: int = 200,
    *,
    headers: dict[str, str] | None = None,
    body: bytes = b"{}",
    method: str = "GET",
    path: str = "/account",
) -> Response:
    return Response(
        status=status,
        headers=list((headers or {}).items()),
        body=body,
        arrived_at=1_796_000_000.0,
    )


def config(**overrides: object) -> ClientConfig:
    values: dict[str, object] = {
        "api_key": KEY,
        "environment": Environment.SANDBOX,
        "base_url": "https://example.invalid/v1.1",
        "request_timeout": 5.0,
        "max_retries": 2,
        "max_retry_wait": 60.0,
        "user_agent_suffix": None,
        "user_agent": "alsoasked-test",
    }
    values.update(overrides)
    return ClientConfig(**values)  # type: ignore[arg-type]


def transport(**overrides: object) -> Transport:
    return Transport(config(**overrides))


def test_base_url_validation_edges() -> None:
    for bad in ("", "   ", "not a url", "ftp://example.com/v1.1", "https://example.com"):
        with pytest.raises(ConfigurationError):
            validate_base_url(bad)
    with pytest.raises(ConfigurationError):
        validate_base_url("https://example.com:99999/v1.1")
    with pytest.raises(ConfigurationError):
        validate_base_url("http://example.com/v1.1")
    assert validate_base_url("http://localhost:8080/v1.1/") == "http://localhost:8080/v1.1"
    assert validate_base_url("http://127.0.0.1/v1.1") == "http://127.0.0.1/v1.1"
    assert validate_base_url("http://[::1]/v1.1") == "http://[::1]/v1.1"
    assert validate_base_url("https://example.com/v1.1/") == "https://example.com/v1.1"


def test_make_config_and_argument_validation() -> None:
    for key in ("", "bad\nkey"):
        with pytest.raises(ConfigurationError):
            make_config(
                key,
                environment=None,
                base_url=None,
                request_timeout=None,
                max_retries=2,
                max_retry_wait=60,
                user_agent_suffix=None,
            )
    assert (
        make_config(
            KEY,
            environment="sandbox",
            base_url=None,
            request_timeout=3,
            max_retries=2,
            max_retry_wait=60,
            user_agent_suffix="app",
        ).base_url
        == "https://sandbox.alsoaskedapi.com/v1.1"
    )
    assert (
        make_config(
            "unknown",
            environment=None,
            base_url="https://example.com/v1.1",
            request_timeout=None,
            max_retries=2,
            max_retry_wait=60,
            user_agent_suffix=None,
        ).environment
        is None
    )
    for kwargs in (
        {"environment": "staging"},
        {"environment": "live"},
        {"base_url": "https://example.com", "environment": "live"},
        {"request_timeout": -1},
        {"request_timeout": float("inf")},
        {"max_retries": -1},
        {"max_retry_wait": -1},
        {"user_agent_suffix": "bad\n"},
    ):
        options: dict[str, object] = {
            "environment": None,
            "base_url": "https://example.com/v1.1",
            "request_timeout": None,
            "max_retries": 2,
            "max_retry_wait": 60,
            "user_agent_suffix": None,
        }
        options.update(kwargs)
        with pytest.raises(ConfigurationError):
            make_config(KEY, **options)  # type: ignore[arg-type]
    with pytest.raises(alsoasked.InvalidArgumentError):
        validate_terms([])
    with pytest.raises(alsoasked.InvalidArgumentError):
        validate_terms(cast("Any", {"a"}))
    with pytest.raises(alsoasked.InvalidArgumentError):
        validate_terms(cast("Any", frozenset({"a"})))
    with pytest.raises(alsoasked.InvalidArgumentError):
        validate_terms(cast("Any", [b"a"]))
    with pytest.raises(alsoasked.InvalidArgumentError):
        validate_terms(cast("Any", [1]))
    for bad_key in ("not a key", 'bad"key', "bad,key", "bad\\key", "", "x" * 256):
        with pytest.raises(alsoasked.InvalidArgumentError):
            validate_idempotency_key(bad_key)
    assert validate_idempotency_key("not-a-uuid") == "not-a-uuid"
    assert validate_idempotency_key("x" * 255) == "x" * 255
    for bad_id in ("", ".x", "../account", "a b"):
        with pytest.raises(alsoasked.InvalidArgumentError):
            validate_search_id(bad_id)
    assert validate_search_id("abc123") == "abc123"
    with pytest.raises(alsoasked.InvalidArgumentError):
        validate_coordinates(Coordinates(latitude=float("inf"), longitude=0))
    assert validate_coordinates(None) is None


def test_response_header_helpers() -> None:
    value = response(headers={"X-Test": "first", "x-test": "second"})
    assert value.header("X-TEST") == "first"
    assert value.header("absent") is None


def test_retry_after_parsing_edges() -> None:
    now = dt.datetime(2026, 1, 1, tzinfo=dt.UTC).timestamp()
    assert _header_datetime(None) is None
    assert _header_datetime("not a date") is None
    naive = _header_datetime("Wed, 01 Jan 2026 00:00:00 GMT")
    assert naive is not None
    assert naive.tzinfo is dt.UTC
    assert parse_retry_after(response(headers={"Retry-After": "30"}), now=now) == 30
    assert parse_retry_after(response(headers={"Retry-After": "-1"}), now=now) is None
    assert (
        parse_retry_after(
            response(headers={"Retry-After": "not a date", "Date": "bad date"}), now=now
        )
        is None
    )
    assert (
        parse_retry_after(
            response(headers={"Retry-After": "Wed, 01 Jan 2026 00:00:30 GMT"}), now=now
        )
        == 30
    )
    assert (
        parse_retry_after(
            response(headers={"Retry-After": "Wed, 01 Jan 2026 00:00:30 GMT", "Date": "bad"}),
            now=now,
        )
        is None
    )


def test_next_key_for_call_uses_the_key_factory() -> None:
    first = "1f3b3bb6-1b7b-4b2d-9a4d-1bb5f7f0c0f1"
    generated = Transport(config(), key_factory=lambda: first)
    assert generated.next_key_for_call() == first


def test_response_error_edge_classification() -> None:
    client = transport()
    ray_body = json.dumps({"status": "internal_server", "ray_id": "ray-body"}).encode()
    with pytest.raises(ServerError) as caught:
        client.errors.raise_response_error(
            response(500, body=ray_body),
            method="GET",
            path="/account",
            attempts=1,
            request_ids=[],
            ray_ids=[],
            idempotency_key=None,
        )
    assert caught.value.ray_id == "ray-body"
    assert caught.value.ray_ids == ("ray-body",)
    with pytest.raises(APIError) as caught_plain:
        client.errors.raise_response_error(
            response(418, headers={"Content-Type": "text/plain"}, body=b"teapot"),
            method="GET",
            path="/account",
            attempts=1,
            request_ids=[],
            ray_ids=[],
            idempotency_key=None,
        )
    assert caught_plain.value.content_type == "text/plain"
    with pytest.raises(APIError) as caught_retry:
        client.errors.raise_response_error(
            response(
                429,
                headers={"Retry-After": "4"},
                body=b'{"status": "rate_limit_exceeded", "message": "slow down"}',
            ),
            method="GET",
            path="/account",
            attempts=1,
            request_ids=[],
            ray_ids=[],
            idempotency_key=None,
        )
    assert caught_retry.value.retry_after == 4
    assert "Retry after 4 seconds" in str(caught_retry.value)
    assert client.errors.typed_body(response(body=b"[]")) == (None, None)
    assert client.errors.typed_body(response(body=b"")) == (None, None)
    with pytest.raises(DecodeError):
        client.errors.body_json(response(body=b""))
    assert client.errors.body_excerpt(b"\xff") == "\ufffd"


def test_unexpected_response_and_outcome_messages() -> None:
    client = transport()
    state = _SearchState(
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
    state.ambiguous = True
    with pytest.raises(UnexpectedResponseError) as caught_unexpected:
        client.errors.raise_unexpected(
            response(200, body=b"not json", method="POST", path="/search"),
            method="POST",
            path="/search",
            attempts=2,
            request_ids=["req"],
            ray_ids=[],
            idempotency_key=state.idempotency_key,
            search_state=state,
        )
    assert "may have been created" in str(caught_unexpected.value)
    with pytest.raises(UnexpectedResponseError) as caught_redirect:
        client.errors.raise_unexpected(
            response(302, headers={"Location": "https://example.invalid"}, body=b""),
            method="GET",
            path="/search",
            attempts=1,
            request_ids=[],
            ray_ids=[],
            idempotency_key=None,
        )
    assert "redirected" in str(caught_redirect.value)
    with pytest.raises(SearchOutcomeUnknownError) as caught_unknown:
        client.errors.raise_outcome_unknown(
            state,
            APIConnectionError("lost"),
            method="POST",
            path="/search",
            request_ids=[],
            ray_ids=["ray"],
            response=None,
        )
    assert "No usable response" in str(caught_unknown.value)
    with pytest.raises(SearchOutcomeUnknownError) as caught_unknown_attempt:
        client.errors.raise_outcome_unknown(
            state,
            APIConnectionError("lost"),
            method="POST",
            path="/search",
            request_ids=["req"],
            ray_ids=[],
            response=response(500, body=b"x"),
            attempts=3,
        )
    assert "3 attempts" in str(caught_unknown_attempt.value)


def test_deadline_expiry_paths() -> None:
    client = transport()
    engine = client._engine_for(_Call(method="GET", path="/account"))
    with pytest.raises(APITimeoutError) as caught:
        engine._raise_deadline_expired(None)
    assert "deadline passed" in str(caught.value)
    with pytest.raises(alsoasked.RateLimitError):
        engine._raise_deadline_expired(response(429, headers={"Retry-After": "3"}))
    wait_engine = client._engine_for(_Call(method="GET", path="/search/abc123", search_id="abc123"))
    with pytest.raises(alsoasked.SearchWaitTimeoutError) as caught_wait:
        wait_engine._raise_deadline_expired(response(200, body=b"{}"))
    assert caught_wait.value.search_id == "abc123"
    assert _Deadline(None, lambda: 0).expired() is False
    assert _Deadline(0, lambda: 0).expired() is True


def test_body_read_failures_and_timeout_marker() -> None:
    client = transport()
    raw = httpx2.Response(
        200,
        headers={"Content-Encoding": "gzip"},
        stream=httpx2.ByteStream(b"not gzip"),
        request=httpx2.Request("GET", "https://example.invalid/v1.1/account"),
    )
    marker_response = response()
    timeout_marker = BodyTimeoutError(marker_response, httpx2.ReadTimeout("slow"))
    failure_marker = BodyFailureError(marker_response, ValueError("broken"))
    assert timeout_marker.response is marker_response
    assert isinstance(timeout_marker.cause, httpx2.ReadTimeout)
    assert failure_marker.response is marker_response
    assert isinstance(failure_marker.cause, ValueError)
    with pytest.raises(BodyDecodeError):
        client.body.read_body_bytes(raw)
    assert client.errors.body_json(response(body=b'{"ok": true}')) == {"ok": True}
    with pytest.raises(UnicodeDecodeError):
        client.errors.body_json(response(body=b"\xff"))


@pytest.mark.anyio
async def test_async_body_read_and_sleep(monkeypatch: pytest.MonkeyPatch) -> None:
    client = transport()
    raw = httpx2.Response(
        200,
        headers={"Content-Encoding": "gzip"},
        stream=httpx2.ByteStream(b"bad"),
        request=httpx2.Request("GET", "https://example.invalid/v1.1/account"),
    )
    with pytest.raises(BodyDecodeError):
        await client.body.read_body_bytes_async(raw)
    slept: list[float] = []
    client._async_sleep_seam = lambda seconds: _record_sleep(slept, seconds)
    await client._async_sleep(1.5)
    assert slept == [1.5]
    client._async_sleep_seam = None
    await client._async_sleep(0)
    assert slept == [1.5]


async def _record_sleep(target: list[float], seconds: float) -> None:
    target.append(seconds)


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
    assert client._confirm_deleted_sync(http, "abc", request_timeout=1, deadline=None) is False
    http.close()

    def bad(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(200, content=b"not json")

    http = httpx2.Client(transport=httpx2.MockTransport(bad))
    assert client._confirm_deleted_sync(http, "abc", request_timeout=1, deadline=None) is False
    http.close()

    def failing(request: httpx2.Request) -> httpx2.Response:
        raise RuntimeError("boom")

    http = httpx2.Client(transport=httpx2.MockTransport(failing))
    assert client._confirm_deleted_sync(http, "abc", request_timeout=1, deadline=None) is False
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
    assert await client._transport._confirm_deleted_async(http, "abc", request_timeout=1) is False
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
    assert client._attempt_headers(0).read == 0.001


def test_auth_error_from_mocked_endpoint() -> None:
    def handler(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(401, json={"status": "invalid_api_key", "message": "no"})

    http = httpx2.Client(transport=httpx2.MockTransport(handler))
    client = AlsoAskedClient(KEY, environment=Environment.SANDBOX, http_client=http)
    with pytest.raises(AuthenticationError):
        client.get_account()
    client.close()
    http.close()


def test_bad_request_error_from_mocked_endpoint() -> None:
    def handler(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(
            400,
            json={
                "status": "invalid_body",
                "message": "bad",
                "errors": [{"field": "x", "message": "bad"}],
            },
        )

    http = httpx2.Client(transport=httpx2.MockTransport(handler))
    client = AlsoAskedClient(KEY, environment=Environment.SANDBOX, http_client=http)
    with pytest.raises(BadRequestError):
        client.get_account()
    client.close()
    http.close()


def test_header_datetime_naive_and_malformed_retry_date() -> None:
    now = dt.datetime(2026, 2, 1, tzinfo=dt.UTC).timestamp()
    assert (
        parse_retry_after(
            response(headers={"Retry-After": "Fri, 31 Feb 2026 00:00:00 GMT"}), now=now
        )
        is None
    )


def test_header_error_ray_and_post_headers() -> None:
    client = transport()
    assert client._headers(post=True, idempotency_key="key")["Idempotency-Key"] == "key"
    from alsoasked._engine import Sent

    call = _Call(method="GET", path="/account", attempt_number=1)
    call.record(response(500, headers={"CF-Ray": "ray-header"}))
    engine = client._engine_for(call)
    with pytest.raises(APIConnectionError) as caught:
        engine._raise_connection_error(
            Sent(None, timed_out=False, error=httpx2.ConnectError("no"), sent_at=0)
        )
    assert caught.value.ray_ids == ("ray-header",)


def test_apply_body_timeout_and_confirm_deleted_non_dict() -> None:
    client = transport()
    raw = httpx2.Response(
        200,
        json={},
        request=httpx2.Request("GET", "https://example.invalid/v1.1/account"),
    )
    raw.request.extensions["timeout"] = {"read": 10}
    client.body.apply_body_timeout(raw, deadline=None, wait_deadline=None)
    assert raw.request.extensions["timeout"]["read"] == 30

    http = httpx2.Client(
        transport=httpx2.MockTransport(lambda _request: httpx2.Response(200, json=[]))
    )
    assert client._confirm_deleted_sync(http, "abc", request_timeout=1, deadline=None) is False
    http.close()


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
            deadline=_Deadline(-1, client.clock.monotonic),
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
            search_state=_SearchState(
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
            deadline=_Deadline(0.5, client.clock.monotonic),
            is_post=True,
            search_state=_SearchState(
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
        typed_status=None,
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


def test_error_json_for_non_api_error() -> None:
    from error_helpers import error_json

    assert "message" in error_json(alsoasked.ConfigurationError("bad"))


def test_header_and_outcome_branch_variants() -> None:
    client = transport()
    assert client._headers(post=True)["Content-Type"] == "application/json"
    ray_body = json.dumps({"status": "internal_server", "ray_id": "ray-body"}).encode()
    with pytest.raises(ServerError) as caught:
        client.errors.raise_response_error(
            response(500, body=ray_body),
            method="GET",
            path="/account",
            attempts=1,
            request_ids=[],
            ray_ids=["already"],
            idempotency_key=None,
        )
    assert caught.value.ray_ids == ("already",)
    state = _SearchState(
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
    with pytest.raises(UnexpectedResponseError):
        client.errors.raise_unexpected(
            response(200, body=b"not json"),
            method="POST",
            path="/search",
            attempts=1,
            request_ids=[],
            ray_ids=[],
            idempotency_key=state.idempotency_key,
            search_state=state,
        )
    with pytest.raises(UnexpectedResponseError):
        client.errors.raise_unexpected(
            response(200, body=b"not json"),
            method="POST",
            path="/search",
            attempts=1,
            request_ids=[],
            ray_ids=[],
            idempotency_key=None,
            search_state=None,
        )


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
            wait_deadline=_Deadline(None, client.clock.monotonic),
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
            deadline=_Deadline(0.5, client.clock.monotonic),
            is_post=True,
            search_state=_SearchState(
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
            lambda _request: httpx2.Response(409, json={"status": "conflict"})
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
            conflict_deadline=_Deadline(0, client.clock.monotonic),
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
            wait_deadline=_Deadline(0, client.clock.monotonic),
        )
    http.close()


def test_apply_body_timeout_without_request() -> None:
    client = transport()
    raw = cast("httpx2.Response", cast("object", type("Raw", (), {"request": None})()))
    client.body.apply_body_timeout(raw, deadline=None, wait_deadline=None)
    real = httpx2.Response(200, content=b"x")
    real.request = httpx2.Request("GET", "https://example.invalid")
    real.request.extensions["timeout"] = "not a dict"
    client.body.apply_body_timeout(real, deadline=None, wait_deadline=None)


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
            search_state=_SearchState(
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
    assert await client._confirm_deleted_async(http, "abc", request_timeout=1) is False
    await http.aclose()


def test_the_body_inactivity_limit_is_the_body_reader_s() -> None:
    client = transport()
    client.body_inactivity_limit = 3.5
    assert client.body_inactivity_limit == 3.5
    assert client.body.inactivity_limit == 3.5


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
    seen_async: list[object] = []

    async def handler(request: httpx2.Request) -> httpx2.Response:
        nonlocal calls
        calls += 1
        seen_async.append(request.content)
        if calls == 1:
            return httpx2.Response(500, headers={"X-Request-Id": "req"}, content=b"x")
        return httpx2.Response(200, json={})

    client = transport(max_retries=1)
    state = _SearchState(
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
    assert state.async_retry is True
    assert len(seen_async) == 2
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
    state = _SearchState(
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

    class Broken(httpx2.AsyncBaseTransport):
        @override
        async def handle_async_request(self, request: httpx2.Request) -> httpx2.Response:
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
    assert state.async_retry is True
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
                async with asyncio.timeout(0.05):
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


def test_explicit_zero_request_timeout_is_not_the_default() -> None:
    """An explicit 0 stays an immediate bound; only None selects the 30 s default."""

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
    assert observed(0.0) == pytest.approx(0.001)


def test_sync_header_timeout_closes_the_response() -> None:
    client = transport(max_retries=0)
    ticks = iter([0.0, 100.0])
    client.clock.monotonic = lambda: next(ticks, 100.0)

    class SlowTransport(httpx2.BaseTransport):
        @override
        def handle_request(self, request: httpx2.Request) -> httpx2.Response:
            return httpx2.Response(200, json={})

    http = httpx2.Client(transport=SlowTransport())
    with pytest.raises(APITimeoutError):
        client.request_sync(http, "GET", "/account", request_timeout=0.01, deadline=None)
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
    client._async_sleep_seam = lambda _seconds: _record_sleep([], 0)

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
            wait_deadline=_Deadline(0, client.clock.monotonic),
        )
    await http.aclose()


@pytest.mark.anyio
async def test_async_response_retry_sleeps_cut_at_the_wait_bound() -> None:
    client = transport(max_retries=1)
    client._async_sleep_seam = lambda _seconds: _record_sleep([], 0)

    async def handler(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(503, headers={"Retry-After": "10"}, content=b"x")

    http = httpx2.AsyncClient(transport=httpx2.MockTransport(handler))
    with pytest.raises(APITimeoutError):
        await client.request_async(
            http,
            "GET",
            "/account",
            request_timeout=1,
            wait_deadline=_Deadline(0, client.clock.monotonic),
        )
    await http.aclose()


def test_body_read_bounds_raise_on_expired_deadline() -> None:
    with pytest.raises(httpx2.ReadTimeout):
        BodyReader.check_body_bounds(_Deadline(0, lambda: 0), None)
    with pytest.raises(httpx2.ReadTimeout):
        BodyReader.check_body_bounds(None, _Deadline(0, lambda: 0))


def test_response_from_raw_without_a_request() -> None:
    client = transport()
    raw = httpx2.Response(200, content=b"x")
    response = client.body.response_from_raw(raw, b"x")
    assert response.status == 200


def test_runtime_user_agent_names_the_interpreter() -> None:
    assert _runtime_user_agent().startswith("also-asked-python/")
    assert platform.python_version() in _runtime_user_agent()


def _runtime_has(module: str) -> bool:
    try:
        __import__(module)
    except ImportError:
        return False
    return True


def _deflate_body(payload: bytes) -> bytes:
    return zlib.compress(payload)


def test_stack_decoded_encodings_are_read_decoded() -> None:
    payload = b'{"id": "search"}'
    raw = httpx2.Response(
        200,
        headers={"Content-Encoding": "deflate"},
        stream=httpx2.ByteStream(_deflate_body(payload)),
        request=httpx2.Request("GET", "https://example.invalid/v1.1/search/x"),
    )
    assert BodyReader.read_body_bytes(raw) == payload
    if _runtime_has("compression.zstd"):
        zstd = __import__("compression.zstd", fromlist=["compress"])
        compressed = zstd.compress(payload)
        raw = httpx2.Response(
            200,
            headers={"Content-Encoding": "zstd"},
            stream=httpx2.ByteStream(compressed),
            request=httpx2.Request("GET", "https://example.invalid/v1.1/search/x"),
        )
        assert BodyReader.read_body_bytes(raw) == payload


@pytest.mark.anyio
async def test_async_stack_decoded_encodings_are_read_decoded() -> None:
    payload = b'{"id": "search"}'
    raw = httpx2.Response(
        200,
        headers={"Content-Encoding": "deflate"},
        stream=httpx2.ByteStream(_deflate_body(payload)),
        request=httpx2.Request("GET", "https://example.invalid/v1.1/search/x"),
    )
    assert await BodyReader.read_body_bytes_async(raw) == payload


def test_body_reads_are_bounded_by_deadline_and_wait_timeout() -> None:
    body = b'{"id": "abc"}'

    def slow_raw(deadline: _Deadline | None, wait_deadline: _Deadline | None) -> bytes:
        class Slow(httpx2.SyncByteStream):
            @override
            def __iter__(self) -> Iterator[bytes]:
                yield body[:4]
                if deadline is not None:
                    deadline.end = 0.0
                if wait_deadline is not None:
                    wait_deadline.end = 0.0
                yield body[4:]

        raw = httpx2.Response(
            200,
            headers={"Content-Type": "application/json"},
            stream=Slow(),
            request=httpx2.Request("GET", "https://example.invalid/v1.1/search/abc"),
        )
        return BodyReader.read_body_bytes(raw, deadline=deadline, wait_deadline=wait_deadline)

    def monotonic() -> float:
        return 0.0

    with pytest.raises(httpx2.ReadTimeout):
        slow_raw(_Deadline(10, monotonic), None)
    with pytest.raises(httpx2.ReadTimeout):
        slow_raw(None, _Deadline(10, monotonic))
    with pytest.raises(httpx2.ReadTimeout):
        slow_raw(_Deadline(10, monotonic), _Deadline(10, monotonic))
