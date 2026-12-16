"""Total time to the response headers, over real sockets and real time.

A server that sends one header line every half second never trips a per-read timeout, so these
check how long the call actually took: the class of the error alone passes for a call that ran
as long as the server liked.
"""

from __future__ import annotations

import time
from typing import TYPE_CHECKING

import httpcore2
import httpx2
import pytest
from socket_server import serving

from alsoasked import (
    AlsoAskedClient,
    APITimeoutError,
    AsyncAlsoAskedClient,
    Environment,
    SearchOutcomeUnknownError,
    SearchWaitTimeoutError,
    _bounded,
)
from alsoasked._bounded import make_bounded_client

if TYPE_CHECKING:
    import socket
    from collections.abc import Callable

KEY = "aa-sandbox-" + "0" * 32
TRICKLE_SECONDS = 8.0
LIMIT = 1.0
SLACK = 4.0


def trickle(total: float) -> Callable[[socket.socket, bytes], None]:
    def script(connection: socket.socket, _request: bytes) -> None:
        connection.sendall(b"HTTP/1.1 200 OK\r\n")
        sent = 0.0
        while sent < total:
            time.sleep(0.5)
            sent += 0.5
            connection.sendall(f"X-Pad-{sent}: 1\r\n".encode())
        connection.sendall(b"Content-Length: 2\r\nConnection: close\r\n\r\n{}")

    return script


def client(
    url: str,
    *,
    http_client: httpx2.Client | None = None,
    request_timeout: float | None = None,
) -> AlsoAskedClient:
    return AlsoAskedClient(
        KEY,
        environment=Environment.SANDBOX,
        base_url=url,
        max_retries=0,
        http_client=http_client,
        request_timeout=request_timeout,
    )


def async_client(url: str, *, request_timeout: float | None = None) -> AsyncAlsoAskedClient:
    return AsyncAlsoAskedClient(
        KEY,
        environment=Environment.SANDBOX,
        base_url=url,
        max_retries=0,
        request_timeout=request_timeout,
    )


def test_sync_request_timeout_bounds_trickled_headers() -> None:
    with serving(trickle(TRICKLE_SECONDS)) as server:
        started = time.monotonic()
        with pytest.raises(APITimeoutError):
            _ = client(server.base_url, request_timeout=LIMIT).get_account()
        assert time.monotonic() - started < LIMIT + SLACK


def test_sync_deadline_bounds_trickled_headers() -> None:
    with serving(trickle(TRICKLE_SECONDS)) as server:
        started = time.monotonic()
        with pytest.raises(APITimeoutError):
            _ = client(server.base_url).get_account(deadline=LIMIT)
        assert time.monotonic() - started < LIMIT + SLACK


def test_sync_wait_timeout_bounds_trickled_headers() -> None:
    with serving(trickle(TRICKLE_SECONDS)) as server:
        started = time.monotonic()
        with pytest.raises(SearchOutcomeUnknownError):
            _ = client(server.base_url).perform_search("a", wait_timeout=LIMIT)
        assert time.monotonic() - started < LIMIT + SLACK


def test_request_timeout_not_wait_timeout_bounds_the_first_get_of_wait_for_search() -> None:
    with serving(trickle(TRICKLE_SECONDS)) as server:
        started = time.monotonic()
        with pytest.raises(SearchWaitTimeoutError):
            _ = client(server.base_url, request_timeout=LIMIT).wait_for_search(
                "abc", wait_timeout=0
            )
        elapsed = time.monotonic() - started
        assert LIMIT - 0.1 <= elapsed < LIMIT + SLACK


@pytest.mark.anyio
async def test_async_request_timeout_bounds_trickled_headers() -> None:
    with serving(trickle(TRICKLE_SECONDS)) as server:
        started = time.monotonic()
        with pytest.raises(APITimeoutError):
            _ = await async_client(server.base_url, request_timeout=LIMIT).get_account()
        assert time.monotonic() - started < LIMIT + SLACK


@pytest.mark.anyio
async def test_async_wait_timeout_bounds_trickled_headers() -> None:
    with serving(trickle(TRICKLE_SECONDS)) as server:
        started = time.monotonic()
        with pytest.raises(SearchOutcomeUnknownError):
            _ = await async_client(server.base_url).perform_search("a", wait_timeout=LIMIT)
        assert time.monotonic() - started < LIMIT + SLACK


@pytest.mark.anyio
async def test_async_request_timeout_not_wait_timeout_bounds_the_first_get() -> None:
    with serving(trickle(TRICKLE_SECONDS)) as server:
        started = time.monotonic()
        with pytest.raises(SearchWaitTimeoutError):
            _ = await async_client(server.base_url, request_timeout=LIMIT).wait_for_search(
                "abc", wait_timeout=0
            )
        elapsed = time.monotonic() - started
        assert LIMIT - 0.1 <= elapsed < LIMIT + SLACK


def test_an_injected_sync_client_keeps_its_own_per_read_limit_and_stays_usable() -> None:
    http = httpx2.Client()
    with serving(trickle(2.0)) as server:
        started = time.monotonic()
        with pytest.raises(APITimeoutError):
            _ = client(server.base_url, http_client=http, request_timeout=LIMIT).get_account()
        # The headers arrived at about 2 s: late, so the SDK still counts it as a timeout, but a
        # client it doesn't own can't be cut short.
        assert time.monotonic() - started >= 1.9
    assert not http.is_closed
    with serving(trickle(0.0)) as server:
        assert http.get(f"{server.base_url}/account").status_code == 200
    http.close()


def test_the_bound_is_installed_on_every_pool_the_client_has(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:9")
    owned = make_bounded_client()
    pools = _bounded._pools(owned)
    assert len(pools) == 2
    for pool in pools:
        assert isinstance(getattr(pool, "_network_backend"), _bounded._BoundedBackend)  # noqa: B009
    assert _bounded.is_bounded(owned)
    owned.close()


def test_a_client_without_a_swappable_backend_warns_and_is_not_bounded(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def no_pools(_client: httpx2.Client) -> list[object]:
        return [object()]

    monkeypatch.setattr(_bounded, "_pools", no_pools)
    with pytest.warns(RuntimeWarning, match="total time limit"):
        owned = make_bounded_client()
    assert not _bounded.is_bounded(owned)
    owned.close()


def test_the_window_caps_and_ends_socket_timeouts() -> None:
    read_timeout = httpcore2.ReadTimeout
    assert _bounded._cap(5.0, read_timeout) == 5.0
    with _bounded.attempt_window(0.5):
        assert 0 < (_bounded._cap(None, read_timeout) or 0) <= 0.5
        assert (_bounded._cap(0.1, read_timeout) or 0) <= 0.1
    with _bounded.attempt_window(-1), pytest.raises(read_timeout):
        _ = _bounded._cap(5.0, read_timeout)
    assert _bounded._cap(None, read_timeout) is None


def test_a_nested_attempt_window_restores_the_outer_one() -> None:
    read_timeout = httpcore2.ReadTimeout
    with _bounded.attempt_window(10.0):
        with _bounded.attempt_window(0.001):
            pass
        assert 9.0 < (_bounded._cap(None, read_timeout) or 0) <= 10.0
    assert _bounded._cap(None, read_timeout) is None
