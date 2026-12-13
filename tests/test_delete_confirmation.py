"""The GET that confirms a retried DELETE's not_found follows the GET retry policy."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

import httpx2
import pytest
from conformance_support.inprocess import VirtualClock

import alsoasked

if TYPE_CHECKING:
    from collections.abc import Callable

KEY = "aa-sandbox-" + "0" * 32
JSON = {"Content-Type": "application/json"}
NOT_FOUND = json.dumps({"status": "not_found", "message": "gone"}).encode()
INTERNAL = json.dumps({"status": "internal_server", "message": "x"}).encode()
DELETED = json.dumps({"id": "abc", "status": "success", "deleted": True, "queries": []}).encode()


def _handler(
    gets: list[httpx2.Response | Exception], seen: list[str]
) -> Callable[[httpx2.Request], httpx2.Response]:
    """Reset the first DELETE, answer the second with not_found, then script the GETs."""
    deletes = 0
    pending = iter(gets)

    def handler(request: httpx2.Request) -> httpx2.Response:
        nonlocal deletes
        seen.append(request.method)
        if request.method == "DELETE":
            deletes += 1
            if deletes == 1:
                raise httpx2.ReadError("reset", request=request)
            return httpx2.Response(404, content=NOT_FOUND, headers=JSON)
        reply = next(pending)
        if isinstance(reply, Exception):
            raise reply
        return reply

    return handler


def _seam(client: alsoasked.AlsoAskedClient | alsoasked.AsyncAlsoAskedClient) -> VirtualClock:
    clock = VirtualClock(1_796_126_400.0)
    transport = client._transport  # pyright: ignore[reportPrivateUsage]
    transport.clock.now, transport.clock.monotonic = clock.now, clock.monotonic
    transport.clock.sleep = clock.sleep
    transport.random = lambda: 0.0
    transport._async_sleep_seam = lambda seconds: _async_sleep(clock, seconds)  # pyright: ignore[reportPrivateUsage]
    return clock


async def _async_sleep(clock: VirtualClock, seconds: float) -> None:
    clock.sleep(seconds)


def _sync(handler: Callable[[httpx2.Request], httpx2.Response]) -> alsoasked.AlsoAskedClient:
    http = httpx2.Client(transport=httpx2.MockTransport(handler))
    return alsoasked.AlsoAskedClient(KEY, base_url="http://127.0.0.1:9/v1.1", http_client=http)


def _async(handler: Callable[[httpx2.Request], httpx2.Response]) -> alsoasked.AsyncAlsoAskedClient:
    http = httpx2.AsyncClient(transport=httpx2.MockTransport(handler))
    return alsoasked.AsyncAlsoAskedClient(KEY, base_url="http://127.0.0.1:9/v1.1", http_client=http)


def _gets_then_deleted() -> list[httpx2.Response | Exception]:
    return [
        httpx2.Response(500, content=INTERNAL, headers=JSON),
        httpx2.ReadError("reset"),
        httpx2.Response(200, content=DELETED, headers=JSON),
    ]


def test_a_failed_confirming_get_is_retried_with_its_own_budget() -> None:
    seen: list[str] = []
    client = _sync(_handler(_gets_then_deleted(), seen))
    clock = _seam(client)
    _ = client.delete_search("abc")
    assert seen == ["DELETE", "DELETE", "GET", "GET", "GET"]
    assert clock.sleeps == [0.5, 0.5, 1.0]


def test_a_confirming_get_that_exhausts_its_budget_leaves_the_deletes_not_found() -> None:
    seen: list[str] = []
    gets: list[httpx2.Response | Exception] = [
        httpx2.Response(500, content=INTERNAL, headers=JSON)
    ] * 3
    client = _sync(_handler(gets, seen))
    _ = _seam(client)
    with pytest.raises(alsoasked.NotFoundError) as caught:
        _ = client.delete_search("abc")
    assert seen == ["DELETE", "DELETE", "GET", "GET", "GET"]
    assert caught.value.attempts == 2


@pytest.mark.anyio
async def test_the_async_confirming_get_is_retried_too() -> None:
    seen: list[str] = []
    client = _async(_handler(_gets_then_deleted(), seen))
    _ = _seam(client)
    _ = await client.delete_search("abc")
    assert seen == ["DELETE", "DELETE", "GET", "GET", "GET"]
