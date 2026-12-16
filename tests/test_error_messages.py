"""Error messages and classes that more than one code path raises, on the sync and async clients.

They run a client against ``httpx2.MockTransport`` with a fake clock, so the request-ID sentence,
the attempt count and the attempt times are exact.
"""

from __future__ import annotations

import datetime as dt
from typing import TYPE_CHECKING, cast, final

import httpx2
import pytest

from alsoasked import (
    AlsoAskedClient,
    APIError,
    APITimeoutError,
    AsyncAlsoAskedClient,
    Environment,
    RateLimitError,
    SearchDeletedError,
    SearchOutcomeUnknownError,
    SearchWaitTimeoutError,
    UnexpectedResponseError,
    verify_webhook,
)
from alsoasked._errors import APIConnectionError

if TYPE_CHECKING:
    from collections.abc import Callable

    from alsoasked._transport import Transport

KEY = "aa-sandbox-" + "0" * 32
START = 1_796_126_400.0
RUNNING = {"id": "abc", "status": "running", "deleted": False}


@final
class Clock:
    """A fake clock whose sleeps advance it."""

    def __init__(self) -> None:
        self.elapsed: float = 0.0

    def now(self) -> float:
        return START + self.elapsed

    def monotonic(self) -> float:
        return self.elapsed

    def sleep(self, seconds: float) -> None:
        self.elapsed += seconds

    async def async_sleep(self, seconds: float) -> None:
        self.sleep(seconds)


def stamp(seconds: float) -> str:
    return dt.datetime.fromtimestamp(START + seconds, tz=dt.UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def prepare(transport: Transport, clock: Clock) -> None:
    transport.clock.now = clock.now
    transport.clock.monotonic = clock.monotonic
    transport.clock.sleep = clock.sleep
    transport.random = lambda: 0.0
    transport._async_sleep_seam = clock.async_sleep


def sync_client(
    handler: Callable[[httpx2.Request], httpx2.Response], clock: Clock, *, max_retries: int = 2
) -> AlsoAskedClient:
    http = httpx2.Client(transport=httpx2.MockTransport(handler))
    client = AlsoAskedClient(
        KEY, environment=Environment.SANDBOX, http_client=http, max_retries=max_retries
    )
    prepare(client._transport, clock)
    return client


def async_client(
    handler: Callable[[httpx2.Request], httpx2.Response], clock: Clock, *, max_retries: int = 2
) -> AsyncAlsoAskedClient:
    http = httpx2.AsyncClient(transport=httpx2.MockTransport(handler))
    client = AsyncAlsoAskedClient(
        KEY, environment=Environment.SANDBOX, http_client=http, max_retries=max_retries
    )
    prepare(client._transport, clock)
    return client


def reset_then(reply: httpx2.Response) -> Callable[[httpx2.Request], httpx2.Response]:
    calls: list[int] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        calls.append(1)
        if len(calls) == 1:
            raise httpx2.ReadError("reset", request=request)
        return reply

    return handler


FORMS: list[tuple[dict[str, str], str]] = [
    ({"X-Request-Id": "req_1"}, " Request IDs: req_1."),
    ({"CF-Ray": "8f1"}, " No request ID; Ray ID 8f1, last response at {at}, {line}."),
    ({}, " No request ID; last response at {at}, {line}."),
]


def test_a_redirect_on_the_first_attempt_is_an_unexpected_response() -> None:
    reply = httpx2.Response(302, headers={"Location": "https://elsewhere.invalid/"})
    client = sync_client(lambda _request: reply, Clock())
    with pytest.raises(UnexpectedResponseError) as caught:
        client.start_search("beans")
    assert "redirects are never followed" in str(caught.value)
    assert "https://elsewhere.invalid/" in str(caught.value)
    assert caught.value.location == "https://elsewhere.invalid/"


def test_request_id_sentence_omits_the_query_string() -> None:
    reply = httpx2.Response(502, text="bad gateway", headers={"Content-Type": "text/html"})
    client = sync_client(lambda _request: reply, Clock(), max_retries=0)
    with pytest.raises(APIError) as caught:
        client.list_searches(page=2, count=50)
    assert "GET /search." in str(caught.value)
    assert "?" not in str(caught.value)


def test_a_timed_out_post_names_a_timeout_as_its_cause() -> None:
    def handler(request: httpx2.Request) -> httpx2.Response:
        raise httpx2.ReadTimeout("slow", request=request)

    client = sync_client(handler, Clock(), max_retries=0)
    with pytest.raises(SearchOutcomeUnknownError) as caught:
        client.perform_search(["a"])
    assert isinstance(caught.value.__cause__, APITimeoutError)


def test_a_redirect_after_a_reset_is_an_outcome_unknown_error() -> None:
    reply = httpx2.Response(
        302, headers={"Location": "https://elsewhere.invalid/", "X-Request-Id": "req_9"}
    )
    client = sync_client(reset_then(reply), Clock())
    with pytest.raises(SearchOutcomeUnknownError) as caught:
        client.start_search("beans")
    assert caught.value.attempts == 2
    assert "after 2 attempts" in str(caught.value)
    assert str(caught.value).endswith("Request IDs: req_9.")
    assert isinstance(caught.value.__cause__, UnexpectedResponseError)


@pytest.mark.anyio
async def test_the_async_client_prefers_outcome_unknown_after_a_reset_redirect() -> None:
    reply = httpx2.Response(302, headers={"Location": "https://elsewhere.invalid/"})
    client = async_client(reset_then(reply), Clock())
    with pytest.raises(SearchOutcomeUnknownError):
        await client.start_search("beans")


def test_one_attempt_is_singular_and_the_last_attempt_time_is_the_last_attempt() -> None:
    clock = Clock()

    def reset(request: httpx2.Request) -> httpx2.Response:
        raise httpx2.ReadError("reset", request=request)

    with pytest.raises(SearchOutcomeUnknownError) as once:
        sync_client(reset, clock, max_retries=0).start_search("beans")
    assert "after 1 attempt." in str(once.value)
    assert "1 attempts" not in str(once.value)

    clock = Clock()
    with pytest.raises(SearchOutcomeUnknownError) as thrice:
        sync_client(reset, clock).start_search("beans")
    assert "after 3 attempts" in str(thrice.value)
    assert clock.elapsed > 0
    assert f"No response; last attempt sent at {stamp(clock.elapsed)}, POST /search." in str(
        thrice.value
    )


@pytest.mark.parametrize(("headers", "form"), FORMS)
def test_a_wait_timeout_carries_the_request_id_sentence(headers: dict[str, str], form: str) -> None:
    clock = Clock()
    client = sync_client(
        lambda _request: httpx2.Response(200, json=RUNNING, headers=headers), clock
    )
    with pytest.raises(SearchWaitTimeoutError) as caught:
        client.wait_for_search("abc", wait_timeout=1.0)
    assert str(caught.value).endswith(form.format(at=stamp(0), line="GET /search/abc"))


@pytest.mark.parametrize(("headers", "form"), FORMS)
@pytest.mark.anyio
async def test_the_async_wait_timeout_carries_the_request_id_sentence(
    headers: dict[str, str], form: str
) -> None:
    clock = Clock()
    client = async_client(
        lambda _request: httpx2.Response(200, json=RUNNING, headers=headers), clock
    )
    with pytest.raises(SearchWaitTimeoutError) as caught:
        await client.wait_for_search("abc", wait_timeout=1.0)
    assert str(caught.value).endswith(form.format(at=stamp(0), line="GET /search/abc"))


@pytest.mark.parametrize(("headers", "form"), FORMS)
def test_a_wait_timeout_after_the_post_names_the_post(headers: dict[str, str], form: str) -> None:
    clock = Clock()
    client = sync_client(
        lambda _request: httpx2.Response(200, json=RUNNING, headers=headers), clock
    )
    with pytest.raises(SearchWaitTimeoutError) as caught:
        client.perform_search("beans", wait_timeout=1.0)
    assert str(caught.value).endswith(form.format(at=stamp(0), line="POST /search"))


def test_a_deleted_search_names_the_search_in_the_request_line() -> None:
    clock = Clock()
    deleted = {"id": "abc", "status": "success", "deleted": True}
    client = sync_client(
        lambda _request: httpx2.Response(200, json=deleted, headers={"CF-Ray": "8f1"}), clock
    )
    with pytest.raises(SearchDeletedError) as caught:
        client.wait_for_search("abc")
    assert str(caught.value).endswith(
        f"No request ID; Ray ID 8f1, last response at {stamp(0)}, GET /search/abc."
    )


def test_a_body_that_does_not_decode_keeps_the_ray_id_form() -> None:
    clock = Clock()
    client = sync_client(
        lambda _request: httpx2.Response(200, content=b"<html>", headers={"CF-Ray": "8f1"}), clock
    )
    with pytest.raises(UnexpectedResponseError) as caught:
        client.get_search("abc")
    assert str(caught.value).endswith(
        f"No request ID; Ray ID 8f1, last response at {stamp(0)}, GET /search/abc."
    )


def test_a_request_with_no_response_ends_with_the_no_response_sentence() -> None:
    clock = Clock()

    def reset(request: httpx2.Request) -> httpx2.Response:
        raise httpx2.ConnectError("refused", request=request)

    with pytest.raises(APIConnectionError) as search:
        _ = sync_client(reset, clock, max_retries=0).get_search("abc")
    assert str(search.value).endswith(
        f"No response; last attempt sent at {stamp(0)}, GET /search/abc."
    )
    with pytest.raises(APIConnectionError) as account:
        _ = sync_client(reset, clock, max_retries=0).get_account()
    assert str(account.value).endswith(
        f"No response; last attempt sent at {stamp(0)}, GET /account."
    )


def test_start_search_429_sleeps_are_not_cut_by_the_409_budget() -> None:
    clock = Clock()
    requests: list[int] = []

    def limited(_request: httpx2.Request) -> httpx2.Response:
        requests.append(1)
        return httpx2.Response(
            429,
            json={"status": "rate_limit_exceeded", "message": "slow down"},
            headers={"Retry-After": "10"},
        )

    with pytest.raises(RateLimitError):
        sync_client(limited, clock).start_search("beans")
    assert len(requests) == 3
    assert clock.elapsed > 15


def test_a_cloudflare_1015_message_states_the_wait_once() -> None:
    body = {"status": 429, "error_code": 1015, "ray_id": "8f1"}

    def limited(_request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(429, json=body, headers={"Retry-After": "120", "CF-Ray": "8f1"})

    with pytest.raises(RateLimitError) as caught:
        sync_client(limited, Clock(), max_retries=0).get_account()
    assert str(caught.value).count("Retry after 120 seconds.") == 1


def test_a_boolean_status_is_not_treated_as_a_cloudflare_status() -> None:
    def limited(_request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(
            429,
            json={"status": True, "message": "plain rate limit"},
            headers={"Retry-After": "120"},
        )

    with pytest.raises(RateLimitError) as caught:
        sync_client(limited, Clock(), max_retries=0).get_account()
    message = str(caught.value)
    assert message.startswith("plain rate limit")
    assert "Cloudflare returned error" not in message
    assert message.count("Retry after 120 seconds.") == 1


def test_a_cloudflare_body_with_malformed_code_and_ray_names_them_unknown() -> None:
    def broken(_request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(
            502,
            json={"status": 502, "error_code": {"code": 1}, "ray_id": ["8f1"]},
        )

    with pytest.raises(APIError) as caught:
        sync_client(broken, Clock(), max_retries=0).get_account()
    message = str(caught.value)
    assert "Cloudflare returned error unknown (502). Ray ID unknown." in message
    assert "None" not in message


def test_cloudflare_code_rejects_invalid_values_and_numeric_ray_id_is_ignored() -> None:
    def broken(code: object) -> Callable[[httpx2.Request], httpx2.Response]:
        def handler(_request: httpx2.Request) -> httpx2.Response:
            return httpx2.Response(
                502,
                json={"status": 502, "error_code": code, "ray_id": 12345},
            )

        return handler

    for code in ("", 1015.5, True):
        with pytest.raises(APIError) as caught:
            sync_client(broken(code), Clock(), max_retries=0).get_account()
        assert "Cloudflare returned error unknown (502). Ray ID unknown." in str(caught.value)
        assert caught.value.ray_id is None


def test_a_cloudflare_body_with_a_string_code_uses_it_and_its_ray_id() -> None:
    def broken(_request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(
            502,
            json={"status": 502, "error_code": "E1015", "ray_id": "body-ray"},
        )

    with pytest.raises(APIError) as caught:
        sync_client(broken, Clock(), max_retries=0).get_account()
    assert "Cloudflare returned error E1015 (502). Ray ID body-ray." in str(caught.value)


def test_empty_request_and_ray_headers_count_as_no_ids() -> None:
    reply = httpx2.Response(
        502,
        text="bad gateway",
        headers={"Content-Type": "text/html", "X-Request-Id": "", "CF-Ray": ""},
    )
    with pytest.raises(APIError) as caught:
        sync_client(lambda _request: reply, Clock(), max_retries=0).get_account()
    error = caught.value
    assert error.request_id is None
    assert error.ray_id is None
    assert error.request_ids == ()
    assert error.ray_ids == ()
    assert "No request ID; last response at" in str(error)


def test_a_status_above_the_server_error_range_is_not_retried() -> None:
    calls = 0

    def odd(_request: httpx2.Request) -> httpx2.Response:
        nonlocal calls
        calls += 1
        return httpx2.Response(600, text="odd")

    with pytest.raises(APIError) as caught:
        sync_client(odd, Clock()).get_account()
    assert type(caught.value) is APIError
    assert caught.value.status_code == 600
    assert caught.value.retryable is False
    assert calls == 1


def test_an_untyped_body_excerpt_keeps_a_leading_utf8_bom() -> None:
    def blocked(_request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(
            500, content=b"\xef\xbb\xbfblocked", headers={"Content-Type": "text/plain"}
        )

    with pytest.raises(APIError) as caught:
        sync_client(blocked, Clock(), max_retries=0).get_account()
    assert caught.value.body_excerpt == "\ufeffblocked"
    assert caught.value.content_type == "text/plain"


def test_an_untyped_429_whose_own_message_mentions_retrying_still_gets_the_wait_sentence() -> None:
    def limited(_request: httpx2.Request) -> httpx2.Response:
        message = {"message": "Too many requests. Retry after the window resets."}
        return httpx2.Response(429, json=message, headers={"Retry-After": "120"})

    with pytest.raises(RateLimitError) as caught:
        sync_client(limited, Clock(), max_retries=0).get_account()
    assert " Retry after 120 seconds." in str(caught.value)


def test_a_redirect_without_a_location_says_so() -> None:
    def moved(_request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(302)

    with pytest.raises(UnexpectedResponseError) as caught:
        sync_client(moved, Clock(), max_retries=0).get_account()
    assert "None" not in str(caught.value)
    assert "without a Location header" in str(caught.value)
    assert caught.value.location is None


def test_the_cause_of_an_outcome_unknown_error_ends_with_the_request_id_sentence() -> None:
    def reset(request: httpx2.Request) -> httpx2.Response:
        raise httpx2.ReadError("reset", request=request)

    with pytest.raises(SearchOutcomeUnknownError) as caught:
        sync_client(reset, Clock(), max_retries=1).start_search("beans")
    cause = caught.value.__cause__
    assert cause is not None
    assert str(cause).endswith(", POST /search.")
    assert "No response; last attempt sent at" in str(cause)


def test_the_409_and_other_outcome_unknown_messages_use_their_own_lead() -> None:
    def conflict(_request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(
            409,
            json={"status": "idempotency_key_in_progress", "message": "busy"},
            headers={"Retry-After": "1"},
        )

    def reset(request: httpx2.Request) -> httpx2.Response:
        raise httpx2.ReadError("reset", request=request)

    with pytest.raises(SearchOutcomeUnknownError) as busy:
        sync_client(conflict, Clock()).start_search("beans")
    assert "To get the search without paying twice, call" in str(busy.value)
    with pytest.raises(SearchOutcomeUnknownError) as lost:
        sync_client(reset, Clock(), max_retries=0).start_search("beans")
    assert "To get it without paying twice, call" in str(lost.value)


UNTYPED_409S = [
    httpx2.Response(409, text="<html>conflict</html>", headers={"Content-Type": "text/html"}),
    httpx2.Response(409, json={"message": "busy"}),
    httpx2.Response(409, json={"status": "conflict"}),
]


@pytest.mark.parametrize("untyped", UNTYPED_409S)
def test_an_untyped_409_is_an_api_error_and_is_not_retried(untyped: httpx2.Response) -> None:
    calls = 0

    def handler(_request: httpx2.Request) -> httpx2.Response:
        nonlocal calls
        calls += 1
        return untyped

    with pytest.raises(APIError) as caught:
        sync_client(handler, Clock()).start_search("beans")
    assert not isinstance(caught.value, SearchOutcomeUnknownError)
    assert caught.value.status_code == 409
    assert caught.value.retryable is False
    assert calls == 1


@pytest.mark.parametrize("untyped", UNTYPED_409S)
def test_an_untyped_409_after_a_lost_response_uses_the_generic_message(
    untyped: httpx2.Response,
) -> None:
    calls = 0

    def handler(request: httpx2.Request) -> httpx2.Response:
        nonlocal calls
        calls += 1
        if calls == 1:
            raise httpx2.ReadError("reset", request=request)
        return untyped

    with pytest.raises(SearchOutcomeUnknownError) as caught:
        sync_client(handler, Clock()).start_search("beans")
    assert "another request is still using the idempotency key" not in str(caught.value)
    assert "To get it without paying twice, call" in str(caught.value)
    assert calls == 2


def test_the_stack_exception_on_cause_holds_no_request_and_so_no_api_key() -> None:
    # The contract checks Python's error strings and serialised forms for the key; the stack's
    # exception stays only as __cause__, replaced by a request-free copy of the same class and
    # message. Its own message is not rewritten, matching the contract's cause wording.
    def refuse(request: httpx2.Request) -> httpx2.Response:
        raise httpx2.ConnectError("refused", request=request)

    with pytest.raises(APIConnectionError) as caught:
        sync_client(refuse, Clock(), max_retries=0).get_account()
    cause = caught.value.__cause__
    assert isinstance(cause, httpx2.ConnectError)
    assert str(cause) == "refused"
    with pytest.raises(RuntimeError):
        _ = cause.request
    assert KEY not in repr(vars(cause))


def test_an_error_type_that_cannot_be_rebuilt_still_loses_its_request() -> None:
    class Odd(httpx2.TransportError):
        def __init__(self, first: str, second: str, request: httpx2.Request) -> None:
            super().__init__(f"{first}{second}", request=request)

    def odd(request: httpx2.Request) -> httpx2.Response:
        raise Odd("a", "b", request)

    with pytest.raises(APIConnectionError) as caught:
        sync_client(odd, Clock(), max_retries=0).get_account()
    cause = caught.value.__cause__
    assert isinstance(cause, httpx2.TransportError)
    assert str(cause) == "ab"
    with pytest.raises(RuntimeError):
        _ = cause.request


def test_the_webhook_type_error_names_the_framework_fix() -> None:
    with pytest.raises(TypeError, match=r"request\.body.*get_data\(\).*await request\.body\(\)"):
        _ = verify_webhook(cast("bytes", cast("object", {"a": 1})), {}, "0" * 96)
