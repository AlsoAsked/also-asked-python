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
