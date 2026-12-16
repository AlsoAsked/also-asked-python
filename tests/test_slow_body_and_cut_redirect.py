"""Total time through a slow body, and a 3xx whose body is cut off, over real sockets."""

from __future__ import annotations

import json
import time
from typing import TYPE_CHECKING

import pytest
from socket_server import http_response, serving

from alsoasked import (
    AlsoAskedClient,
    APIConnectionError,
    APITimeoutError,
    AsyncAlsoAskedClient,
    Environment,
    SearchOutcomeUnknownError,
    SearchWaitTimeoutError,
    UnexpectedResponseError,
)

if TYPE_CHECKING:
    import socket
    from collections.abc import Callable

KEY = "aa-sandbox-" + "0" * 32
SEARCH = json.dumps({"id": "abc", "status": "running", "deleted": False, "queries": []}).encode()
ACCOUNT = json.dumps({"id": 1, "name": "n", "email": "e@example.test", "plan_type": "x"}).encode()
GAP = 3.0
BOUND = 1.0
SLACK = 1.5


def slow_body(body: bytes) -> Callable[[socket.socket, bytes], None]:
    """Answer at once with the headers and half the body, then the rest after a long gap."""

    def script(connection: socket.socket, _request: bytes) -> None:
        head = http_response(200, {"Content-Type": "application/json"}, body)
        cut = len(head) - len(body) // 2
        connection.sendall(head[:cut])
        time.sleep(GAP)
        connection.sendall(head[cut:])

    return script


def cut_redirect(connection: socket.socket, _request: bytes) -> None:
    head = b"".join(
        [
            b"HTTP/1.1 302 Found\r\nLocation: https://elsewhere.example/v1.1/x\r\n",
            b"Content-Length: 69\r\nConnection: close\r\n\r\nabcde",
        ]
    )
    connection.sendall(head)


def sync_client(url: str, *, max_retries: int = 0) -> AlsoAskedClient:
    return AlsoAskedClient(
        KEY, environment=Environment.SANDBOX, base_url=url, max_retries=max_retries
    )


def async_client(url: str) -> AsyncAlsoAskedClient:
    return AsyncAlsoAskedClient(KEY, environment=Environment.SANDBOX, base_url=url, max_retries=0)


def test_sync_deadline_bounds_a_body_that_stalls() -> None:
    with serving(slow_body(ACCOUNT)) as server:
        started = time.monotonic()
        with pytest.raises(APITimeoutError):
            _ = sync_client(server.base_url).get_account(deadline=BOUND)
        assert time.monotonic() - started < BOUND + SLACK


def test_sync_wait_timeout_bounds_a_body_that_stalls() -> None:
    with serving(slow_body(SEARCH)) as server:
        started = time.monotonic()
        with pytest.raises(SearchOutcomeUnknownError):
            _ = sync_client(server.base_url).perform_search("a", wait_timeout=BOUND)
        assert time.monotonic() - started < BOUND + SLACK


@pytest.mark.anyio
async def test_async_wait_timeout_bounds_a_body_that_stalls() -> None:
    with serving(slow_body(SEARCH)) as server:
        started = time.monotonic()
        with pytest.raises(SearchOutcomeUnknownError):
            _ = await async_client(server.base_url).perform_search("a", wait_timeout=BOUND)
        assert time.monotonic() - started < BOUND + SLACK


def test_wait_timeout_does_not_cut_the_body_of_the_first_get_of_wait_for_search() -> None:
    with serving(slow_body(SEARCH)) as server:
        started = time.monotonic()
        with pytest.raises(SearchWaitTimeoutError) as caught:
            _ = sync_client(server.base_url).wait_for_search("abc", wait_timeout=BOUND)
        assert time.monotonic() - started >= GAP - 0.1
        assert caught.value.last_search is not None


@pytest.mark.anyio
async def test_the_async_first_get_body_is_not_cut_by_wait_timeout_either() -> None:
    with serving(slow_body(SEARCH)) as server:
        started = time.monotonic()
        with pytest.raises(SearchWaitTimeoutError) as caught:
            _ = await async_client(server.base_url).wait_for_search("abc", wait_timeout=BOUND)
        assert time.monotonic() - started >= GAP - 0.1
        assert caught.value.last_search is not None


def test_a_redirect_with_a_cut_off_body_is_a_redirect_error_and_is_not_retried() -> None:
    with serving(cut_redirect) as server:
        with pytest.raises(UnexpectedResponseError) as caught:
            _ = sync_client(server.base_url, max_retries=2).get_account()
        assert "https://elsewhere.example/v1.1/x" in str(caught.value)
        assert not isinstance(caught.value, APIConnectionError)
        assert server.requests == 1


@pytest.mark.anyio
async def test_the_async_client_does_not_retry_a_cut_off_redirect_either() -> None:
    with serving(cut_redirect) as server:
        client = AsyncAlsoAskedClient(
            KEY, environment=Environment.SANDBOX, base_url=server.base_url, max_retries=2
        )
        with pytest.raises(UnexpectedResponseError):
            _ = await client.get_account()
        assert server.requests == 1


def test_a_cut_off_redirect_after_an_ambiguous_post_is_outcome_unknown() -> None:
    def script(connection: socket.socket, _request: bytes) -> None:
        if server.requests == 1:
            return
        cut_redirect(connection, b"")

    with serving(script) as server:
        with pytest.raises(SearchOutcomeUnknownError) as caught:
            _ = sync_client(server.base_url, max_retries=2).start_search("beans")
        assert server.requests == 2
        assert caught.value.attempts == 2
