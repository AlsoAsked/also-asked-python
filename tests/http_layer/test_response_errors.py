"""Tests for turning a response into the contract's error."""

from __future__ import annotations

import datetime as dt
import json

import httpx2
import pytest
from transport_support import KEY, response, transport

import alsoasked
from alsoasked import AlsoAskedClient
from alsoasked._call import Call, SearchState
from alsoasked._codec import DecodeError
from alsoasked._enums import Environment
from alsoasked._errors import (
    APIConnectionError,
    APIError,
    AuthenticationError,
    BadRequestError,
    RateLimitError,
    SearchOutcomeUnknownError,
    ServerError,
    UnexpectedResponseError,
)
from alsoasked._models import SearchInputs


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
    with pytest.raises(RateLimitError) as caught_retry:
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
    status, typed = client.errors.typed_body(response(body=b'{"x": ' + b"9" * 5000 + b"}"))
    assert status is None
    assert isinstance(typed, dict)
    assert "x" in typed
    assert client.errors.typed_body(response(body=b"[" * 2000 + b"]" * 2000)) == (None, None)
    with pytest.raises(DecodeError):
        client.errors.body_json(response(body=b""))
    assert client.errors.body_excerpt(b"\xff") == "\ufffd"


def test_unexpected_response_and_outcome_messages() -> None:
    client = transport()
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


def test_header_error_ray_and_post_headers() -> None:
    client = transport()
    assert client._headers(post=True, idempotency_key="key")["Idempotency-Key"] == "key"
    from alsoasked._engine import Sent

    call = Call(method="GET", path="/account", attempt_number=1)
    call.record(response(500, headers={"CF-Ray": "ray-header"}))
    engine = client._engine_for(call)
    with pytest.raises(APIConnectionError) as caught:
        engine._raise_connection(
            Sent(None, timed_out=False, error=httpx2.ConnectError("no"), sent_at=0)
        )
    assert caught.value.ray_ids == ("ray-header",)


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
    assert caught.value.ray_ids == ("already", "ray-body")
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


def _ambiguous_post() -> Call:
    state = SearchState(
        idempotency_key="1f3b3bb6-1b7b-4b2d-9a4d-1bb5f7f0c0f1",
        search_inputs=SearchInputs(
            terms=("a",),
            language=None,
            region=None,
            depth=None,
            fresh=None,
            notify_webhooks=None,
            coordinates=None,
        ),
        first_sent_at=dt.datetime(2026, 12, 1, tzinfo=dt.UTC),
        ambiguous=True,
    )
    return Call(
        method="POST",
        path="/search",
        is_post=True,
        idempotency_key="1f3b3bb6-1b7b-4b2d-9a4d-1bb5f7f0c0f1",
        search_state=state,
        attempt_number=1,
        ambiguous=True,
    )


def test_body_ray_ids_are_used_for_redirects_and_outcome_unknowns() -> None:
    client = transport()
    redirect_body = json.dumps({"ray_id": "body-ray"}).encode()
    with pytest.raises(UnexpectedResponseError) as redirect:
        client.errors.raise_response_error(
            response(
                302,
                headers={"Location": "https://elsewhere.invalid"},
                body=redirect_body,
            ),
            method="GET",
            path="/account",
            attempts=1,
            request_ids=[],
            ray_ids=[],
            idempotency_key=None,
        )
    assert redirect.value.ray_id == "body-ray"
    assert redirect.value.ray_ids == ("body-ray",)
    assert "Ray ID body-ray" in str(redirect.value)

    state = _ambiguous_post().search_state
    assert state is not None
    outcome_body = json.dumps({"status": "cloudflare_error", "ray_id": "body-ray"}).encode()
    with pytest.raises(SearchOutcomeUnknownError) as outcome:
        client.errors.raise_response_error(
            response(524, body=outcome_body),
            method="POST",
            path="/search",
            attempts=2,
            request_ids=[],
            ray_ids=[],
            idempotency_key=state.idempotency_key,
            search_state=state,
            is_post=True,
        )
    assert outcome.value.ray_id == "body-ray"
    assert outcome.value.ray_ids == ("body-ray",)
    cause = outcome.value.__cause__
    assert isinstance(cause, APIError)
    assert cause.ray_id == "body-ray"
    assert cause.ray_ids == ("body-ray",)


def test_an_outcome_unknown_error_chains_its_last_attempts_error() -> None:
    from alsoasked._engine import Sent

    internal = json.dumps({"status": "internal_server", "message": "boom"}).encode()
    engine = transport()._engine_for(_ambiguous_post())
    # Before any attempt there is nothing to chain.
    assert engine._last_attempt_cause(None) is None
    # The last attempt's whole response gives its own error, unwrapped from the outcome rule.
    engine._last_sent = Sent(response(500, body=internal), timed_out=False, error=None, sent_at=0)
    assert isinstance(engine._last_attempt_cause(None), ServerError)
    # A reset gives the connection error.
    engine._last_sent = Sent(None, timed_out=False, error=httpx2.ReadError("reset"), sent_at=0)
    assert isinstance(engine._last_attempt_cause(None), APIConnectionError)
    # A response that isn't wrapped, outside a search, is chained as it is.
    plain = transport()._engine_for(Call(method="GET", path="/account", attempt_number=1))
    assert isinstance(plain._last_attempt_cause(response(500, body=internal)), ServerError)


def test_invalid_id_deep_json_and_unsupported_encoding_are_sdk_errors() -> None:
    for body in (b'{"id": ' + b"9" * 5000 + b"}", b"[" * 2000 + b"]" * 2000):
        for status, error_type in (
            (200, UnexpectedResponseError),
            (400, APIError),
        ):
            http = httpx2.Client(
                transport=httpx2.MockTransport(
                    lambda _request, status=status, body=body: httpx2.Response(status, content=body)
                )
            )
            client = AlsoAskedClient(
                KEY, environment=Environment.SANDBOX, http_client=http, max_retries=0
            )
            with pytest.raises(error_type):
                client.get_account()
            client.close()
            http.close()

    http = httpx2.Client(
        transport=httpx2.MockTransport(
            lambda _request: httpx2.Response(
                200, content=b"{}", headers={"Content-Encoding": "compress"}
            )
        )
    )
    client = AlsoAskedClient(KEY, environment=Environment.SANDBOX, http_client=http, max_retries=0)
    with pytest.raises(UnexpectedResponseError, match="compress"):
        client.get_account()
    client.close()
    http.close()


def test_a_large_number_beside_a_typed_status_keeps_the_status() -> None:
    body = b'{"status": "internal_server", "message": "down", "x": ' + b"9" * 5000 + b"}"
    http = httpx2.Client(
        transport=httpx2.MockTransport(lambda _request: httpx2.Response(500, content=body))
    )
    client = AlsoAskedClient(KEY, environment=Environment.SANDBOX, http_client=http, max_retries=0)
    with pytest.raises(ServerError) as caught:
        client.get_account()
    assert caught.value.type == "internal_server"
    assert caught.value.status_code == 500
    client.close()
    http.close()
