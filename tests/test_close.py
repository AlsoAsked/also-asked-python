"""Closing the clients: call-scoped continuation and use-after-close."""

from __future__ import annotations

import asyncio
import threading
from typing import TYPE_CHECKING

import httpx2
import pytest

from alsoasked import (
    AlsoAskedClient,
    AsyncAlsoAskedClient,
    ConfigurationError,
    Environment,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Coroutine

KEY = "aa-sandbox-" + "0" * 32
BASE_URL = "http://127.0.0.1:9/v1.1"
COMPLETE: dict[str, object] = {
    "id": "abc123",
    "status": "success",
    "deleted": False,
    "queries": [],
}
RUNNING: dict[str, object] = {
    "id": "abc123",
    "status": "running",
    "deleted": False,
    "queries": [],
}


def search_client(
    handler: Callable[[httpx2.Request], httpx2.Response],
    *,
    max_retries: int = 0,
    owned: bool = False,
) -> tuple[AlsoAskedClient, httpx2.Client]:
    http = httpx2.Client(transport=httpx2.MockTransport(handler))
    client = AlsoAskedClient(KEY, base_url=BASE_URL, http_client=http, max_retries=max_retries)
    client._transport.clock.sleep = lambda _seconds: None  # pyright: ignore[reportPrivateUsage]
    if owned:
        client._owns_http = True  # pyright: ignore[reportPrivateUsage]
    return client, http


def async_search_client(
    handler: Callable[[httpx2.Request], Coroutine[None, None, httpx2.Response]],
    *,
    max_retries: int = 0,
    owned: bool = False,
) -> tuple[AsyncAlsoAskedClient, httpx2.AsyncClient]:
    http = httpx2.AsyncClient(transport=httpx2.MockTransport(handler))
    client = AsyncAlsoAskedClient(KEY, base_url=BASE_URL, http_client=http, max_retries=max_retries)

    async def sleep(_seconds: float) -> None:
        return None

    client._transport._async_sleep_seam = sleep  # pyright: ignore[reportPrivateUsage]
    if owned:
        client._owns_http = True  # pyright: ignore[reportPrivateUsage]
    return client, http


def test_new_idempotency_key_stays_usable_after_close_and_other_calls_raise() -> None:
    client = AlsoAskedClient(KEY, environment=Environment.SANDBOX)
    client.close()
    key = client.new_idempotency_key()
    assert len(key) == 36
    for call in (
        lambda: client.get_account(),
        lambda: client.list_searches(),
        lambda: next(client.iterate_searches()),
        lambda: client.get_search("abc123"),
        lambda: client.delete_search("abc123"),
        lambda: client.perform_search("beans"),
        lambda: client.start_search("beans"),
        lambda: client.wait_for_search("abc123"),
    ):
        with pytest.raises(ConfigurationError, match="closed"):
            _ = call()


@pytest.mark.anyio
async def test_async_new_idempotency_key_stays_usable_after_close_and_other_calls_raise() -> None:
    client = AsyncAlsoAskedClient(KEY, environment=Environment.SANDBOX)
    await client.close()
    assert len(client.new_idempotency_key()) == 36
    for call in (
        lambda: client.get_account(),
        lambda: client.list_searches(),
        lambda: client.get_search("abc123"),
        lambda: client.delete_search("abc123"),
        lambda: client.perform_search("beans"),
        lambda: client.start_search("beans"),
        lambda: client.wait_for_search("abc123"),
    ):
        with pytest.raises(ConfigurationError, match="closed"):
            _ = await call()
    with pytest.raises(ConfigurationError, match="closed"):
        _ = await anext(client.iterate_searches())


def test_a_wait_poll_in_progress_when_close_is_called_finishes() -> None:
    calls = 0
    client: AlsoAskedClient

    def handler(_request: httpx2.Request) -> httpx2.Response:
        nonlocal calls
        calls += 1
        if calls == 1:
            client.close()
            return httpx2.Response(200, json=RUNNING)
        return httpx2.Response(200, json=COMPLETE)

    client, http = search_client(handler)
    try:
        search = client.wait_for_search("abc123", wait_timeout=30)
        assert search.is_complete
        assert calls == 2
    finally:
        http.close()


@pytest.mark.anyio
async def test_an_async_wait_poll_in_progress_when_close_is_called_finishes() -> None:
    calls = 0
    client: AsyncAlsoAskedClient

    async def handler(_request: httpx2.Request) -> httpx2.Response:
        nonlocal calls
        calls += 1
        if calls == 1:
            await client.close()
            return httpx2.Response(200, json=RUNNING)
        return httpx2.Response(200, json=COMPLETE)

    client, http = async_search_client(handler)
    try:
        search = await client.wait_for_search("abc123", wait_timeout=30)
        assert search.is_complete
        assert calls == 2
    finally:
        await http.aclose()


def test_a_retry_in_progress_when_close_is_called_finishes() -> None:
    calls = 0
    client: AlsoAskedClient

    def handler(_request: httpx2.Request) -> httpx2.Response:
        nonlocal calls
        calls += 1
        if calls == 1:
            client.close()
            return httpx2.Response(500, content=b"x")
        return httpx2.Response(200, json=COMPLETE)

    client, http = search_client(handler, max_retries=1)
    try:
        search = client.start_search("beans")
        assert search.id == "abc123"
        assert calls == 2
    finally:
        http.close()


@pytest.mark.anyio
async def test_an_async_retry_in_progress_when_close_is_called_finishes() -> None:
    calls = 0
    client: AsyncAlsoAskedClient

    async def handler(_request: httpx2.Request) -> httpx2.Response:
        nonlocal calls
        calls += 1
        if calls == 1:
            await client.close()
            return httpx2.Response(500, content=b"x")
        return httpx2.Response(200, json=COMPLETE)

    client, http = async_search_client(handler, max_retries=1)
    try:
        search = await client.start_search("beans")
        assert search.id == "abc123"
        assert calls == 2
    finally:
        await http.aclose()


def test_an_owned_http_client_closes_after_the_in_flight_call_finishes() -> None:
    entered = threading.Event()
    release = threading.Event()

    def handler(_request: httpx2.Request) -> httpx2.Response:
        entered.set()
        assert release.wait(timeout=5)
        return httpx2.Response(200, json={"id": "acct"})

    client, http = search_client(handler, owned=True)
    result: list[object] = []
    thread = threading.Thread(target=lambda: result.append(client.get_account()))
    thread.start()
    assert entered.wait(timeout=5)
    client.close()
    assert not http.is_closed
    release.set()
    thread.join(timeout=5)
    assert not thread.is_alive()
    assert len(result) == 1
    assert http.is_closed


@pytest.mark.anyio
async def test_an_owned_async_http_client_closes_after_the_in_flight_call_finishes() -> None:
    entered = asyncio.Event()
    release = asyncio.Event()

    async def handler(_request: httpx2.Request) -> httpx2.Response:
        entered.set()
        _ = await release.wait()
        return httpx2.Response(200, json={"id": "acct"})

    client, http = async_search_client(handler, owned=True)
    task = asyncio.create_task(client.get_account())
    _ = await entered.wait()
    await client.close()
    assert not http.is_closed
    release.set()
    account = await task
    assert account.id == "acct"
    assert http.is_closed


def test_an_injected_client_stays_open_during_and_after_an_in_flight_call() -> None:
    entered = threading.Event()
    release = threading.Event()

    def handler(_request: httpx2.Request) -> httpx2.Response:
        entered.set()
        assert release.wait(timeout=5)
        return httpx2.Response(200, json={"id": "acct"})

    client, http = search_client(handler)
    result: list[object] = []
    thread = threading.Thread(target=lambda: result.append(client.get_account()))
    thread.start()
    assert entered.wait(timeout=5)
    client.close()
    assert not http.is_closed
    release.set()
    thread.join(timeout=5)
    assert len(result) == 1
    assert not http.is_closed
    http.close()


@pytest.mark.anyio
async def test_an_injected_async_client_stays_open_during_and_after_an_in_flight_call() -> None:
    entered = asyncio.Event()
    release = asyncio.Event()

    async def handler(_request: httpx2.Request) -> httpx2.Response:
        entered.set()
        _ = await release.wait()
        return httpx2.Response(200, json={"id": "acct"})

    client, http = async_search_client(handler)
    task = asyncio.create_task(client.get_account())
    _ = await entered.wait()
    await client.close()
    assert not http.is_closed
    release.set()
    account = await task
    assert account.id == "acct"
    assert not http.is_closed
    await http.aclose()


def test_the_next_iterate_searches_page_is_a_new_call() -> None:
    def handler(_request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(200, json={"results": [{"id": "search1"}], "total": 2, "page": 1})

    client, http = search_client(handler)
    try:
        iterator = client.iterate_searches(count=1)
        assert next(iterator).id == "search1"
        client.close()
        with pytest.raises(ConfigurationError, match="closed"):
            _ = next(iterator)
    finally:
        http.close()


@pytest.mark.anyio
async def test_the_next_async_iterate_searches_page_is_a_new_call() -> None:
    async def handler(_request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(200, json={"results": [{"id": "search1"}], "total": 2, "page": 1})

    client, http = async_search_client(handler)
    try:
        iterator = client.iterate_searches(count=1)
        first = await anext(iterator)
        assert first.id == "search1"
        await client.close()
        with pytest.raises(ConfigurationError, match="closed"):
            _ = await anext(iterator)
    finally:
        await http.aclose()
