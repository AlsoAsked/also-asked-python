"""Regression tests for the pre-1.0 review findings."""

from __future__ import annotations

import datetime as dt
from decimal import Decimal
from typing import cast

import httpx2
import pytest
from transport_support import response, transport

import alsoasked
from alsoasked import AlsoAskedClient, ConfigurationError
from alsoasked._call import Call, Deadline, SearchState
from alsoasked._config import Clock, validate_base_url
from alsoasked._engine import Sent, Sleep, Slept
from alsoasked._models import SearchInputs
from alsoasked._policy import Retry
from alsoasked._response import parse_retry_after, response_meta

KEY = "aa-sandbox-" + "0" * 32
SEARCH_ID = "9J1VrsN0ku2E6xW8M5Xh3zylpfZgIcba"
HEADERS = {"X-Request-Id": "req_1", "CF-Ray": "8f01-LHR", "X-AlsoAsked-Credits": "7"}


def _search(status: str) -> dict[str, object]:
    return {
        "id": SEARCH_ID,
        "language": "en",
        "region": "gb",
        "status": status,
        "deleted": False,
        "depth": 2,
        "cached": False,
        "created_at": "2026-12-01T12:00:00+00:00",
        "updated_at": "2026-12-01T12:00:00+00:00",
        "cached_at": None,
        "queries": None if status == "running" else [],
    }


def _client(
    replies: list[httpx2.Response], log: list[httpx2.Request] | None = None, **options: object
) -> AlsoAskedClient:
    queue = iter(replies)

    def handler(request: httpx2.Request) -> httpx2.Response:
        if log is not None:
            log.append(request)
        return next(queue)

    client = AlsoAskedClient(
        KEY,
        base_url="http://127.0.0.1:9/v1.1",
        http_client=httpx2.Client(transport=httpx2.MockTransport(handler)),
        **options,  # type: ignore[arg-type]
    )
    now = [1_796_126_400.0]
    clock = Clock()
    clock.now = lambda: now[0]
    clock.monotonic = lambda: now[0]

    def sleep(seconds: float) -> None:
        now[0] += seconds

    clock.sleep = sleep
    client._transport.clock = clock
    client._transport.random = lambda: 0.0
    return client


def _bad_gateway() -> httpx2.Response:
    return httpx2.Response(502, text="bad gateway", headers={"Content-Type": "text/html"})


def test_poll_failure_after_a_retried_post_is_the_polls_own_error() -> None:
    client = _client(
        [
            _bad_gateway(),
            httpx2.Response(200, json=_search("running"), headers=HEADERS),
            httpx2.Response(404, json={"status": "not_found", "message": "gone"}, headers=HEADERS),
        ]
    )
    with pytest.raises(alsoasked.NotFoundError):
        client.perform_search(["a", "b"])


def test_wait_timeout_in_the_first_poll_gap_keeps_the_posts_metadata() -> None:
    client = _client(
        [
            _bad_gateway(),
            httpx2.Response(200, json=_search("running"), headers=HEADERS),
            httpx2.Response(
                429,
                json={"status": "rate_limit_exceeded", "message": "slow"},
                headers={**HEADERS, "Retry-After": "600"},
            ),
        ]
    )
    with pytest.raises(alsoasked.SearchWaitTimeoutError) as caught:
        client.perform_search(["a", "b"], wait_timeout=60)
    assert caught.value.ray_id == "8f01-LHR"
    assert caught.value.credits == 7


def test_deadline_cutting_a_5xx_backoff_keeps_the_last_responses_metadata() -> None:
    client = _client(
        [httpx2.Response(500, json={"status": "internal_server", "message": "x"}, headers=HEADERS)]
    )
    with pytest.raises(alsoasked.APITimeoutError) as caught:
        client.get_account(deadline=0.01)
    assert caught.value.ray_id == "8f01-LHR"
    assert caught.value.credits == 7
    assert "before a response arrived" not in str(caught.value)


def test_a_timed_out_post_names_a_timeout_as_its_cause() -> None:
    def handler(request: httpx2.Request) -> httpx2.Response:
        raise httpx2.ReadTimeout("slow", request=request)

    client = AlsoAskedClient(
        KEY,
        base_url="http://127.0.0.1:9/v1.1",
        max_retries=0,
        http_client=httpx2.Client(transport=httpx2.MockTransport(handler)),
    )
    with pytest.raises(alsoasked.SearchOutcomeUnknownError) as caught:
        client.perform_search(["a"])
    assert isinstance(caught.value.__cause__, alsoasked.APITimeoutError)


def test_local_failures_are_not_retried_or_reported_as_network_failures() -> None:
    log: list[httpx2.Request] = []
    client = _client([], log)
    with pytest.raises(alsoasked.InvalidArgumentError):
        client.perform_search(
            ["a"],
            coordinates=alsoasked.Coordinates(
                latitude=cast("float", cast("object", Decimal("1.5"))),
                longitude=cast("float", cast("object", Decimal("2.5"))),
            ),
        )
    client._http.close()
    with pytest.raises(alsoasked.ConfigurationError, match="closed"):
        client.get_account()
    with pytest.raises(alsoasked.ConfigurationError, match="closed"):
        client.perform_search(["a"])
    assert log == []


def test_non_ascii_credentials_are_rejected_without_echoing_the_key() -> None:
    secret = "aa-sandbox-\u200b" + "0" * 32
    with pytest.raises(ConfigurationError) as caught:
        AlsoAskedClient(secret)
    assert secret not in str(caught.value)
    with pytest.raises(ConfigurationError):
        AlsoAskedClient("aa-sandbox-" + "é" * 32)
    with pytest.raises(ConfigurationError):
        AlsoAskedClient(KEY, user_agent_suffix="é")


def test_option_types_are_validated() -> None:
    for options in (
        {"max_retries": 2.5},
        {"max_retries": "3"},
        {"request_timeout": "5"},
        {"max_retry_wait": "5"},
    ):
        with pytest.raises(ConfigurationError):
            AlsoAskedClient(KEY, **options)
    with pytest.raises(ConfigurationError):
        AlsoAskedClient(cast("str", cast("object", b"aa-sandbox-" + b"0" * 32)))


@pytest.mark.parametrize(
    "url",
    [
        "https://example.com/v1.1?x=1",
        "https://example.com/v1.1#frag",
        "https://user:pw@example.com/v1.1",
        "https://exa mple.com/v1.1",
        "https://example.com//",
        "https://example.com/v1.1//",
        "https://example.com//v1.1",
    ],
)
def test_base_url_rejects_malformed_forms(url: str) -> None:
    with pytest.raises(ConfigurationError):
        validate_base_url(url)


def test_odd_header_values_decode_as_absent() -> None:
    reset_ms = response(
        headers={
            "X-RateLimit-Limit": "10",
            "X-RateLimit-Remaining": "5",
            "X-RateLimit-Reset": "1796126400000",
        }
    )
    assert response_meta(reset_ms).rate_limit is None
    reset_ok = response(
        headers={
            "X-RateLimit-Limit": "10",
            "X-RateLimit-Remaining": "5",
            "X-RateLimit-Reset": "1796126400",
        }
    )
    rate_limit = response_meta(reset_ok).rate_limit
    assert rate_limit is not None
    assert rate_limit.reset_at == dt.datetime.fromtimestamp(1796126400, tz=dt.UTC)
    # Any number of digits parses without overflow, clamped to a year.
    assert parse_retry_after(response(headers={"Retry-After": "9" * 5000}), now=0.0) == 31536000
    assert parse_retry_after(response(headers={"Retry-After": "9" * 400}), now=0.0) == 31536000
    assert response_meta(response(headers={"X-AlsoAsked-Credits": "9" * 5000})).credits is None


def test_request_id_sentence_omits_the_query_string() -> None:
    client = _client([_bad_gateway()] * 2, max_retries=0)
    with pytest.raises(alsoasked.APIError) as caught:
        client.list_searches(page=2, count=50)
    assert "GET /search." in str(caught.value)
    assert "?" not in str(caught.value)


def test_a_wire_boolean_depth_is_unknown() -> None:
    from alsoasked._codec import decode_search

    decoded = decode_search({**_search("success"), "depth": False}, meta=None)
    assert decoded.depth is None


def test_a_non_string_base_url_is_a_configuration_error() -> None:
    with pytest.raises(ConfigurationError):
        validate_base_url(cast("str", cast("object", None)))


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
    with pytest.raises(alsoasked.APITimeoutError):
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


@pytest.mark.anyio
async def test_a_closed_async_http_client_is_not_a_network_failure() -> None:
    http = httpx2.AsyncClient(transport=httpx2.MockTransport(lambda _request: httpx2.Response(200)))
    client = alsoasked.AsyncAlsoAskedClient(
        KEY, base_url="http://127.0.0.1:9/v1.1", http_client=http
    )
    await http.aclose()
    with pytest.raises(alsoasked.ConfigurationError, match="closed"):
        await client.get_account()


@pytest.mark.parametrize(
    ("options", "argument"),
    [
        ({"terms": "a\ud800"}, "terms"),
        ({"terms": ["a", "b\udfff"]}, "terms"),
        ({"terms": "a", "language": object()}, "language"),
        ({"terms": "a", "region": 5}, "region"),
        ({"terms": "a", "fresh": "yes"}, "fresh"),
        ({"terms": "a", "wait_timeout": "5"}, "wait_timeout"),
        ({"terms": "a", "wait_timeout": float("nan")}, "wait_timeout"),
        ({"terms": "a", "deadline": "1"}, "deadline"),
        ({"terms": "a", "deadline": -1}, "deadline"),
        ({"terms": "a", "idempotency_key": 5}, "idempotency_key"),
    ],
)
def test_call_arguments_are_validated_before_anything_is_sent(
    options: dict[str, object], argument: str
) -> None:
    log: list[httpx2.Request] = []
    client = _client([], log)
    with pytest.raises(alsoasked.InvalidArgumentError) as caught:
        client.perform_search(**options)  # type: ignore[arg-type]
    assert caught.value.argument == argument
    assert log == []


def test_ids_and_durations_of_the_wrong_type_are_invalid_arguments() -> None:
    client = _client([])
    with pytest.raises(alsoasked.InvalidArgumentError):
        client.get_search(cast("str", cast("object", 5)))
    with pytest.raises(alsoasked.InvalidArgumentError):
        client.wait_for_search("abc123", wait_timeout=cast("float", cast("object", "5")))
    with pytest.raises(alsoasked.InvalidArgumentError):
        client.get_account(deadline=cast("float", cast("object", "1")))


def _is_closed(http: httpx2.Client | httpx2.AsyncClient) -> bool:
    return http.is_closed


def test_the_sync_client_is_a_context_manager_that_closes_what_it_created() -> None:
    with AlsoAskedClient(KEY) as client:
        assert client.environment is alsoasked.Environment.SANDBOX
        owned = client._http
        assert not _is_closed(owned)
    assert _is_closed(owned)


def test_a_context_manager_leaves_an_injected_client_open() -> None:
    http = httpx2.Client(transport=httpx2.MockTransport(lambda _request: httpx2.Response(200)))
    with AlsoAskedClient(KEY, base_url="http://127.0.0.1:9/v1.1", http_client=http):
        pass
    assert not http.is_closed
    http.close()


@pytest.mark.anyio
async def test_the_async_client_is_a_context_manager_and_from_env_needs_a_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async with alsoasked.AsyncAlsoAskedClient(KEY) as client:
        owned = client._http
        assert not _is_closed(owned)
    assert _is_closed(owned)
    monkeypatch.delenv("ALSOASKED_API_KEY", raising=False)
    with pytest.raises(ConfigurationError):
        alsoasked.AsyncAlsoAskedClient.from_env()


def test_depth_page_and_count_must_be_integers() -> None:
    client = _client([])
    with pytest.raises(alsoasked.InvalidArgumentError) as depth:
        client.perform_search("a", depth=cast("int", cast("object", "2")))
    assert depth.value.argument == "depth"
    with pytest.raises(alsoasked.InvalidArgumentError) as page:
        client.list_searches(page=cast("int", cast("object", "1")))
    assert page.value.argument == "page"
    with pytest.raises(alsoasked.InvalidArgumentError) as count:
        client.list_searches(count=cast("int", cast("object", 1.5)))
    assert count.value.argument == "count"
