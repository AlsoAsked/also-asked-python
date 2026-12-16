"""Public edge cases for the webhook, retry and error paths."""

from __future__ import annotations

import json
import time
from typing import TYPE_CHECKING, Any, cast

import httpx2
import pytest
from socket_server import serving

import alsoasked
from alsoasked import (
    AlsoAskedClient,
    APIConnectionError,
    APIError,
    APITimeoutError,
    AsyncAlsoAskedClient,
    ConfigurationError,
    NotFoundError,
    ServerError,
    WebhookMalformedBodyError,
    WebhookVerificationError,
)
from alsoasked.testing import SAMPLE_WEBHOOK_BODY, sign_webhook_for_testing

if TYPE_CHECKING:
    import socket
    from collections.abc import Callable

KEY = "aa-sandbox-" + "0" * 32
SIGNING_KEY = "0" * 96
BASE = "http://127.0.0.1:9/v1.1"
JSON = {"Content-Type": "application/json"}


def _signed(body: bytes, *, key: str = SIGNING_KEY, timestamp: int | None = None) -> dict[str, str]:
    return sign_webhook_for_testing(body, key, int(time.time()) if timestamp is None else timestamp)


def test_webhook_valid_event_and_each_failure_reason() -> None:
    body = SAMPLE_WEBHOOK_BODY
    headers = _signed(body)
    event = alsoasked.verify_webhook(body, headers, SIGNING_KEY)
    assert event.event_id == "k3N8y7xBDvJMlXgy19pzKr14jGZamoQg"

    with pytest.raises(WebhookVerificationError) as caught:
        _ = alsoasked.verify_webhook(body, {}, SIGNING_KEY)
    assert caught.value.reason == "missing_header"

    with pytest.raises(WebhookVerificationError) as caught:
        _ = alsoasked.verify_webhook(
            body, {"X-AlsoAsked-Signature": "x", "X-AlsoAsked-Timestamp": "abc"}, SIGNING_KEY
        )
    assert caught.value.reason == "invalid_timestamp"

    with pytest.raises(WebhookVerificationError) as caught:
        _ = alsoasked.verify_webhook(
            body, {"X-AlsoAsked-Signature": "xyz", "X-AlsoAsked-Timestamp": "1"}, SIGNING_KEY
        )
    assert caught.value.reason == "invalid_signature_format"

    with pytest.raises(WebhookVerificationError) as caught:
        _ = alsoasked.verify_webhook(
            body, _signed(body, timestamp=int(time.time()) - 301), SIGNING_KEY
        )
    assert caught.value.reason == "timestamp_outside_tolerance"

    stale = _signed(body, timestamp=int(time.time()) - 301)
    with pytest.raises(WebhookVerificationError) as caught:
        _ = alsoasked.verify_webhook(
            body, {**stale, "x-alsoasked-signature": "0" * 96}, SIGNING_KEY
        )
    assert caught.value.reason == "timestamp_outside_tolerance"

    with pytest.raises(WebhookVerificationError) as caught:
        _ = alsoasked.verify_webhook(body + b" ", headers, SIGNING_KEY)
    assert caught.value.reason == "signature_mismatch"

    api_key = "aa-sandbox-not-a-signing-key"
    with pytest.raises(WebhookVerificationError) as caught:
        _ = alsoasked.verify_webhook(body, headers, api_key)
    assert caught.value.reason == "signature_mismatch"
    assert "looks like an API key" in str(caught.value)


def test_webhook_header_shapes_and_configuration_errors() -> None:
    body = SAMPLE_WEBHOOK_BODY
    signed = _signed(body)
    assert isinstance(
        alsoasked.verify_webhook(body, {1: "ignored", **signed}, SIGNING_KEY),  # type: ignore[dict-item]
        alsoasked.WebhookEvent,
    )
    assert isinstance(
        alsoasked.verify_webhook(
            body,
            cast("Any", {key.encode(): value.encode() for key, value in signed.items()}),
            SIGNING_KEY,
        ),
        alsoasked.WebhookEvent,
    )
    assert isinstance(
        alsoasked.verify_webhook(
            body, {key: [value] for key, value in signed.items()}, SIGNING_KEY
        ),
        alsoasked.WebhookEvent,
    )
    without_timestamp = {
        key: value for key, value in signed.items() if key.lower() != "x-alsoasked-timestamp"
    }
    with pytest.raises(WebhookVerificationError) as caught:
        _ = alsoasked.verify_webhook(
            body, cast("Any", {**without_timestamp, "X-AlsoAsked-Timestamp": 1}), SIGNING_KEY
        )
    assert caught.value.reason == "missing_header"
    with pytest.raises(WebhookVerificationError) as caught:
        _ = alsoasked.verify_webhook(
            body, cast("Any", {**without_timestamp, "X-AlsoAsked-Timestamp": []}), SIGNING_KEY
        )
    assert caught.value.reason == "missing_header"

    with pytest.raises(ConfigurationError):
        _ = alsoasked.verify_webhook(b"{}", {}, "")
    with pytest.raises(ConfigurationError):
        _ = alsoasked.verify_webhook(b"{}", {}, cast("str", cast("object", 123)))
    with pytest.raises(TypeError):
        _ = alsoasked.verify_webhook(
            cast("bytes", cast("object", {"event_id": "x"})), {}, SIGNING_KEY
        )
    with pytest.raises(WebhookMalformedBodyError):
        _ = alsoasked.verify_webhook(b"{}", _signed(b"{}"), SIGNING_KEY)


def test_a_closed_sync_http_client_is_a_configuration_error() -> None:
    http = httpx2.Client(
        transport=httpx2.MockTransport(lambda _request: httpx2.Response(200, json={"id": "acct"}))
    )
    client = AlsoAskedClient(KEY, base_url=BASE, http_client=http)
    http.close()
    with pytest.raises(ConfigurationError, match="closed"):
        _ = client.get_account()


def test_an_injected_transport_exception_is_a_connection_error() -> None:
    def fail(_request: httpx2.Request) -> httpx2.Response:
        raise RuntimeError("boom")

    client = AlsoAskedClient(
        KEY,
        base_url=BASE,
        max_retries=0,
        http_client=httpx2.Client(transport=httpx2.MockTransport(fail)),
    )
    with pytest.raises(APIConnectionError):
        _ = client.get_account()


@pytest.mark.anyio
async def test_an_injected_async_transport_exception_is_a_connection_error() -> None:
    async def fail(_request: httpx2.Request) -> httpx2.Response:
        raise RuntimeError("boom")

    http = httpx2.AsyncClient(transport=httpx2.MockTransport(fail))
    client = AsyncAlsoAskedClient(KEY, base_url=BASE, max_retries=0, http_client=http)
    with pytest.raises(APIConnectionError):
        _ = await client.get_account()


def test_a_transport_error_that_cannot_be_rebuilt_still_loses_its_request() -> None:
    class Odd(httpx2.TransportError):
        def __init__(self, first: str, second: str, request: httpx2.Request) -> None:
            super().__init__(f"{first}{second}", request=request)

    def fail(request: httpx2.Request) -> httpx2.Response:
        raise Odd("a", "b", request)

    client = AlsoAskedClient(
        KEY,
        base_url=BASE,
        max_retries=0,
        http_client=httpx2.Client(transport=httpx2.MockTransport(fail)),
    )
    with pytest.raises(APIConnectionError) as caught:
        _ = client.get_account()
    cause = caught.value.__cause__
    assert isinstance(cause, httpx2.TransportError)
    assert str(cause) == "ab"
    with pytest.raises(RuntimeError):
        _ = cause.request


def _trickle(total: float) -> Callable[[socket.socket, bytes], None]:
    def script(connection: socket.socket, _request: bytes) -> None:
        connection.sendall(b"HTTP/1.1 200 OK\r\n")
        sent = 0.0
        while sent < total:
            time.sleep(0.5)
            sent += 0.5
            connection.sendall(f"X-Pad-{sent}: 1\r\n".encode())
        connection.sendall(b"Content-Length: 2\r\nConnection: close\r\n\r\n{}")

    return script


def test_an_injected_client_keeps_its_own_per_read_limit_and_stays_usable() -> None:
    http = httpx2.Client()
    with serving(_trickle(2.0)) as server:
        client = AlsoAskedClient(
            KEY,
            base_url=server.base_url,
            http_client=http,
            request_timeout=1.0,
            max_retries=0,
        )
        started = time.monotonic()
        with pytest.raises(APITimeoutError):
            _ = client.get_account()
        assert time.monotonic() - started >= 1.9
    assert not http.is_closed
    http.close()


def _delete_then_confirm(confirm_body: bytes) -> Callable[[httpx2.Request], httpx2.Response]:
    deletes = 0

    def handler(request: httpx2.Request) -> httpx2.Response:
        nonlocal deletes
        if request.method == "DELETE":
            deletes += 1
            if deletes == 1:
                raise httpx2.ReadError("reset", request=request)
            return httpx2.Response(
                404,
                content=json.dumps({"status": "not_found", "message": "gone"}).encode(),
                headers=JSON,
            )
        return httpx2.Response(200, content=confirm_body, headers=JSON)

    return handler


def test_a_confirming_get_that_returns_a_non_object_leaves_the_not_found() -> None:
    client = AlsoAskedClient(
        KEY,
        base_url=BASE,
        max_retries=1,
        http_client=httpx2.Client(transport=httpx2.MockTransport(_delete_then_confirm(b"[]"))),
    )
    with pytest.raises(NotFoundError):
        _ = client.delete_search("abc")


@pytest.mark.anyio
async def test_the_async_confirming_get_handles_a_non_object_too() -> None:
    deletes = 0

    async def handler(request: httpx2.Request) -> httpx2.Response:
        nonlocal deletes
        if request.method == "DELETE":
            deletes += 1
            if deletes == 1:
                raise httpx2.ReadError("reset", request=request)
            return httpx2.Response(
                404,
                content=json.dumps({"status": "not_found", "message": "gone"}).encode(),
                headers=JSON,
            )
        return httpx2.Response(200, content=b"[]", headers=JSON)

    http = httpx2.AsyncClient(transport=httpx2.MockTransport(handler))
    client = AsyncAlsoAskedClient(KEY, base_url=BASE, max_retries=1, http_client=http)
    with pytest.raises(NotFoundError):
        _ = await client.delete_search("abc")


def _error_client(reply: httpx2.Response, *, max_retries: int = 0) -> AlsoAskedClient:
    return AlsoAskedClient(
        KEY,
        base_url=BASE,
        max_retries=max_retries,
        http_client=httpx2.Client(transport=httpx2.MockTransport(lambda _request: reply)),
    )


def test_a_cloudflare_error_with_an_unusable_code_names_it_unknown() -> None:
    reply = httpx2.Response(
        502,
        json={"status": 502, "error_code": {"code": 1}, "ray_id": ["8f1"]},
    )
    with pytest.raises(APIError) as caught:
        _ = _error_client(reply).get_account()
    message = str(caught.value)
    assert "Cloudflare returned error unknown (502). Ray ID unknown." in message
    assert caught.value.ray_id is None


def test_a_json_array_error_body_is_an_untyped_error() -> None:
    reply = httpx2.Response(500, content=b"[]", headers=JSON)
    with pytest.raises(APIError) as caught:
        _ = _error_client(reply).get_account()
    assert "returned 500 with a application/json body" in str(caught.value)


def test_a_body_ray_id_is_added_when_no_header_has_one() -> None:
    reply = httpx2.Response(500, json={"status": "internal_server", "ray_id": "body-ray"})
    with pytest.raises(ServerError) as caught:
        _ = _error_client(reply).get_account()
    assert caught.value.ray_id == "body-ray"
    assert caught.value.ray_ids == ("body-ray",)


def test_a_typed_error_without_a_message_uses_the_untyped_message() -> None:
    reply = httpx2.Response(404, json={"status": "not_found"}, headers=JSON)
    with pytest.raises(NotFoundError) as caught:
        _ = _error_client(reply).get_account()
    assert "didn't send this 404 response" in str(caught.value)


def test_an_undecodable_2xx_after_an_ambiguous_post_is_outcome_unknown() -> None:
    calls = 0

    def handler(request: httpx2.Request) -> httpx2.Response:
        nonlocal calls
        calls += 1
        if calls == 1:
            raise httpx2.ReadError("reset", request=request)
        return httpx2.Response(200, content=b"not json", headers=JSON)

    client = AlsoAskedClient(
        KEY,
        base_url=BASE,
        max_retries=1,
        http_client=httpx2.Client(transport=httpx2.MockTransport(handler)),
    )
    with pytest.raises(alsoasked.UnexpectedResponseError) as caught:
        _ = client.start_search("beans", idempotency_key="1f3b3bb6-1b7b-4b2d-9a4d-1bb5f7f0c0f1")
    assert "1f3b3bb6-1b7b-4b2d-9a4d-1bb5f7f0c0f1" in str(caught.value)


def test_body_ray_ids_stay_consistent_across_attempts() -> None:
    replies = iter(
        [
            httpx2.Response(500, headers={"CF-Ray": "hdr-ray"}, content=b"x"),
            httpx2.Response(500, json={"status": "internal_server", "ray_id": "body-ray"}),
        ]
    )
    client = AlsoAskedClient(
        KEY,
        base_url=BASE,
        max_retries=1,
        http_client=httpx2.Client(transport=httpx2.MockTransport(lambda _request: next(replies))),
    )
    with pytest.raises(ServerError) as caught:
        _ = client.get_account()
    assert caught.value.ray_id == "body-ray"
    assert caught.value.ray_ids == ("hdr-ray", "body-ray")
