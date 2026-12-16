"""An error without a response of its own carries the metadata of its request's last response.

CONTRACT.md's error fields: ``request_id`` is the last of ``request_ids``, and ``ray_id``,
``credits``, ``rate_limit`` and ``retry_after`` come from the last response among the attempts of
the failing request, never field by field from earlier ones.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import httpx2
import pytest
from conformance_support.inprocess import VirtualClock

import alsoasked
from alsoasked._config import Clock

if TYPE_CHECKING:
    from collections.abc import Iterator

KEY = "aa-sandbox-" + "0" * 32
SEARCH_ID = "9J1VrsN0ku2E6xW8M5Xh3zylpfZgIcba"
ANSWERED = {
    "Content-Type": "application/json",
    "X-Request-Id": "req_1",
    "CF-Ray": "ray-1",
    "X-AlsoAsked-Credits": "995",
    "X-RateLimit-Limit": "200",
    "X-RateLimit-Remaining": "199",
    "X-RateLimit-Reset": "1796126700",
    "Retry-After": "2",
}
INTERNAL = b'{"status": "internal_server", "message": "x"}'
SEARCH_HEADERS = {
    "X-Request-Id": "req_1",
    "CF-Ray": "8f01-LHR",
    "X-AlsoAsked-Credits": "7",
}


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
    replies: list[httpx2.Response], *, max_retries: int = 2, reset_after: float = 0.0
) -> alsoasked.AlsoAskedClient:
    """Return a client that answers with the replies, then resets every later attempt.

    Each reset comes ``reset_after`` seconds after its attempt, on the client's virtual clock.
    """
    pending: Iterator[httpx2.Response] = iter(replies)
    clock = VirtualClock(1_796_126_400.0)

    def handler(request: httpx2.Request) -> httpx2.Response:
        reply = next(pending, None)
        if reply is None:
            clock.sleep(reset_after)
            raise httpx2.ConnectError("reset", request=request)
        return reply

    client = alsoasked.AlsoAskedClient(
        KEY,
        base_url="http://127.0.0.1:9/v1.1",
        max_retries=max_retries,
        http_client=httpx2.Client(transport=httpx2.MockTransport(handler)),
    )
    transport = client._transport  # pyright: ignore[reportPrivateUsage]
    seam = Clock()
    seam.now, seam.monotonic, seam.sleep = clock.now, clock.monotonic, clock.sleep
    transport.clock = seam
    transport.random = lambda: 0.0
    return client


def test_a_connection_error_carries_the_metadata_of_the_last_response() -> None:
    client = _client([httpx2.Response(500, content=INTERNAL, headers=ANSWERED)], max_retries=1)
    with pytest.raises(alsoasked.APIConnectionError) as caught:
        _ = client.get_account()
    error = caught.value
    assert type(error) is alsoasked.APIConnectionError
    assert error.request_id == "req_1"
    assert error.ray_id == "ray-1"
    assert error.credits == 995
    assert error.rate_limit is not None
    assert error.rate_limit.limit == 200
    assert error.retry_after == 2.0


def test_the_metadata_comes_from_the_last_response_alone() -> None:
    client = _client(
        [
            httpx2.Response(500, content=INTERNAL, headers=ANSWERED),
            httpx2.Response(
                500,
                content=INTERNAL,
                headers={"Content-Type": "application/json", "X-Request-Id": "req_2"},
            ),
        ],
        max_retries=2,
    )
    with pytest.raises(alsoasked.APIConnectionError) as caught:
        _ = client.get_account()
    error = caught.value
    assert error.request_id == "req_2"
    assert (error.ray_id, error.credits, error.rate_limit, error.retry_after) == (
        None,
        None,
        None,
        None,
    )


def test_an_unknown_outcome_carries_the_metadata_of_the_last_response() -> None:
    client = _client([httpx2.Response(500, content=INTERNAL, headers=ANSWERED)], max_retries=1)
    with pytest.raises(alsoasked.SearchOutcomeUnknownError) as caught:
        _ = client.start_search("x")
    error = caught.value
    assert error.request_id == "req_1"
    assert error.ray_id == "ray-1"
    assert error.credits == 995
    cause = error.__cause__
    assert isinstance(cause, alsoasked.APIConnectionError)
    assert (cause.request_id, cause.ray_id, cause.credits) == ("req_1", "ray-1", 995)


def test_a_wait_timeout_after_an_answered_poll_attempt_carries_that_polls_metadata() -> None:
    client = _client([httpx2.Response(500, content=INTERNAL, headers=ANSWERED)], reset_after=9.0)
    with pytest.raises(alsoasked.SearchWaitTimeoutError) as caught:
        _ = client.wait_for_search("s1", wait_timeout=10)
    error = caught.value
    assert error.request_id == "req_1"
    assert error.ray_id == "ray-1"
    assert error.credits == 995


def test_a_deadline_after_an_answered_attempt_carries_its_metadata() -> None:
    client = _client([httpx2.Response(500, content=INTERNAL, headers=ANSWERED)], reset_after=1.0)
    with pytest.raises(alsoasked.APITimeoutError) as caught:
        _ = client.get_account(deadline=2)
    error = caught.value
    assert error.request_id == "req_1"
    assert error.ray_id == "ray-1"
    assert error.credits == 995


def test_a_wait_timeout_during_a_poll_that_got_no_response_carries_no_earlier_polls_metadata() -> (
    None
):
    running = httpx2.Response(
        200, content=b'{"id": "s1", "status": "running", "queries": []}', headers=ANSWERED
    )
    client = _client([running], reset_after=9.0)
    with pytest.raises(alsoasked.SearchWaitTimeoutError) as caught:
        _ = client.wait_for_search("s1", wait_timeout=10)
    error = caught.value
    assert (error.request_id, error.ray_id, error.credits, error.rate_limit) == (
        None,
        None,
        None,
        None,
    )


def test_a_wait_timeout_before_the_next_polls_first_attempt_carries_the_last_polls_metadata() -> (
    None
):
    running = httpx2.Response(
        200, content=b'{"id": "s1", "status": "running", "queries": []}', headers=ANSWERED
    )
    client = _client([running, running])
    with pytest.raises(alsoasked.SearchWaitTimeoutError) as caught:
        _ = client.wait_for_search("s1", wait_timeout=5)
    error = caught.value
    assert (error.request_id, error.ray_id, error.credits) == ("req_1", "ray-1", 995)
    assert error.retry_after == 2.0


def test_a_wait_timeout_before_the_first_poll_carries_the_posts_retry_after() -> None:
    running = httpx2.Response(
        200,
        json=_search("running"),
        headers={**SEARCH_HEADERS, "Retry-After": "4"},
    )
    client = _client([running])
    with pytest.raises(alsoasked.SearchWaitTimeoutError) as caught:
        _ = client.perform_search("beans", wait_timeout=1)
    error = caught.value
    assert error.retry_after == 4.0
    assert (error.request_id, error.ray_id, error.credits) == ("req_1", "8f01-LHR", 7)


def test_a_deleted_poll_carries_retry_after() -> None:
    deleted = {**_search("success"), "deleted": True}
    reply = httpx2.Response(200, json=deleted, headers={**SEARCH_HEADERS, "Retry-After": "7"})
    client = _client([reply])
    with pytest.raises(alsoasked.SearchDeletedError) as caught:
        _ = client.wait_for_search(SEARCH_ID)
    assert caught.value.retry_after == 7.0
    assert "was deleted while waiting for it" in str(caught.value)


def test_a_replayed_deleted_post_carries_retry_after() -> None:
    deleted = {**_search("success"), "deleted": True}
    reply = httpx2.Response(
        200,
        json=deleted,
        headers={**SEARCH_HEADERS, "Retry-After": "7", "Idempotent-Replayed": "true"},
    )
    client = _client([reply])
    with pytest.raises(alsoasked.SearchDeletedError) as caught:
        _ = client.perform_search("beans")
    assert caught.value.retry_after == 7.0
    assert "Perform a new search with a new idempotency_key" in str(caught.value)


def test_a_poll_429_sleep_cut_by_wait_timeout_keeps_the_429_metadata() -> None:
    client = _client(
        [
            httpx2.Response(
                200,
                json=_search("running"),
                headers={
                    "X-Request-Id": "post_req",
                    "CF-Ray": "post-ray",
                    "X-AlsoAsked-Credits": "7",
                },
            ),
            httpx2.Response(
                429,
                json={"status": "rate_limit_exceeded", "message": "slow"},
                headers={
                    "X-Request-Id": "poll_req",
                    "CF-Ray": "poll-ray",
                    "X-AlsoAsked-Credits": "99",
                    "Retry-After": "600",
                },
            ),
        ]
    )
    with pytest.raises(alsoasked.SearchWaitTimeoutError) as caught:
        _ = client.perform_search(["a", "b"], wait_timeout=20)
    error = caught.value
    assert error.request_id == "poll_req"
    assert error.ray_id == "poll-ray"
    assert error.credits == 99
    assert error.retry_after == 600.0


def test_deadline_cutting_a_5xx_backoff_keeps_the_last_responses_metadata() -> None:
    client = _client(
        [
            httpx2.Response(
                500, json={"status": "internal_server", "message": "x"}, headers=SEARCH_HEADERS
            )
        ]
    )
    with pytest.raises(alsoasked.APITimeoutError) as caught:
        _ = client.get_account(deadline=0.01)
    assert caught.value.ray_id == "8f01-LHR"
    assert caught.value.credits == 7
    assert "before a response arrived" not in str(caught.value)


def test_a_2xx_decode_failure_keeps_retry_after_and_ignores_the_body_ray_id() -> None:
    client = _client(
        [
            httpx2.Response(
                200,
                content=b"<html>",
                headers={"Content-Type": "text/html", "Retry-After": "7"},
            )
        ]
    )
    with pytest.raises(alsoasked.UnexpectedResponseError) as caught:
        _ = client.get_account()
    assert caught.value.retry_after == 7.0

    client = _client([httpx2.Response(200, json={"ray_id": "body-ray"})])
    with pytest.raises(alsoasked.UnexpectedResponseError) as ray_error:
        _ = client.get_account()
    assert ray_error.value.ray_id is None
    assert ray_error.value.ray_ids == ()
    assert "body-ray" not in str(ray_error.value)


def test_body_ray_id_rules() -> None:
    cases: list[tuple[dict[str, object], str | None]] = [
        ({"ray_id": ""}, None),
        ({"ray_id": "a,b"}, None),
        ({"ray_id": False}, None),
        ({"ray_id": 1.5}, None),
        ({"ray_id": 1.0}, None),
        ({"ray_id": 1e3}, None),
        ({"ray_id": 12345}, None),
        ({"ray_id": 12345678901234567890}, None),
        ({"ray_id": None}, None),
        ({"ray_id": ["a"]}, None),
        ({"ray_id": "ok-ray"}, "ok-ray"),
    ]
    for body, expected in cases:
        client = _client(
            [httpx2.Response(500, json={"status": "internal_server", **body})],
            max_retries=0,
        )
        with pytest.raises(alsoasked.ServerError) as caught:
            _ = client.get_account()
        assert caught.value.ray_id == expected
        assert caught.value.ray_ids == (() if expected is None else (expected,))

    client = _client(
        [
            httpx2.Response(
                500,
                headers={"CF-Ray": "a,b"},
                json={"status": "internal_server", "ray_id": "body-ray"},
            )
        ],
        max_retries=0,
    )
    with pytest.raises(alsoasked.ServerError) as caught:
        _ = client.get_account()
    assert caught.value.ray_id == "body-ray"
    assert caught.value.ray_ids == ("body-ray",)

    client = _client(
        [
            httpx2.Response(
                500,
                headers={"CF-Ray": "header-ray"},
                json={"status": "internal_server", "ray_id": "body-ray"},
            )
        ],
        max_retries=0,
    )
    with pytest.raises(alsoasked.ServerError) as caught:
        _ = client.get_account()
    assert caught.value.ray_id == "header-ray"
    assert caught.value.ray_ids == ("header-ray",)


def test_body_ray_ids_stay_consistent_across_attempts_and_redirects() -> None:
    client = _client(
        [
            httpx2.Response(
                302,
                headers={"Location": "https://elsewhere.invalid"},
                json={"ray_id": "body-ray"},
            )
        ],
        max_retries=0,
    )
    with pytest.raises(alsoasked.UnexpectedResponseError) as redirect:
        _ = client.get_account()
    assert redirect.value.ray_id == "body-ray"
    assert redirect.value.ray_ids == ("body-ray",)

    client = _client(
        [
            httpx2.Response(500, headers={"CF-Ray": "hdr-ray"}, content=b"x"),
            httpx2.Response(500, json={"status": "internal_server", "ray_id": "body-ray"}),
        ],
        max_retries=1,
    )
    with pytest.raises(alsoasked.ServerError) as server:
        _ = client.get_account()
    assert server.value.ray_id == "body-ray"
    assert server.value.ray_ids == ("hdr-ray", "body-ray")
