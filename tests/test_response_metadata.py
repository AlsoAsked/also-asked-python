"""Response metadata that a search carries across its POST and waits."""

from __future__ import annotations

import httpx2
from conformance_support.inprocess import VirtualClock

import alsoasked
from alsoasked._config import Clock

KEY = "aa-sandbox-" + "0" * 32
SEARCH_ID = "9J1VrsN0ku2E6xW8M5Xh3zylpfZgIcba"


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


def _client(replies: list[httpx2.Response]) -> alsoasked.AlsoAskedClient:
    pending = iter(replies)

    def handler(_request: httpx2.Request) -> httpx2.Response:
        return next(pending)

    client = alsoasked.AlsoAskedClient(
        KEY,
        base_url="http://127.0.0.1:9/v1.1",
        http_client=httpx2.Client(transport=httpx2.MockTransport(handler)),
    )
    clock = VirtualClock(1_796_126_400.0)
    seam = Clock()
    seam.now, seam.monotonic, seam.sleep = clock.now, clock.monotonic, clock.sleep
    transport = client._transport  # pyright: ignore[reportPrivateUsage]
    transport.clock = seam
    transport.random = lambda: 0.0
    return client


def test_replayed_is_only_carried_from_the_posts_search_response() -> None:
    replay = {"Idempotent-Replayed": "true"}
    account = {"id": "acc"}
    client = _client([httpx2.Response(200, json=account, headers=replay)])
    assert client.get_account().meta.replayed is False

    client = _client([httpx2.Response(200, json=_search("success"), headers=replay)])
    fetched = client.get_search(SEARCH_ID)
    assert fetched.meta is not None and fetched.meta.replayed is False

    client = _client([httpx2.Response(200, json=_search("success"), headers=replay)])
    waited = client.wait_for_search(SEARCH_ID, wait_timeout=0)
    assert waited.meta is not None and waited.meta.replayed is False

    client = _client([httpx2.Response(204, headers=replay)])
    assert client.delete_search(SEARCH_ID).replayed is False

    client = _client([httpx2.Response(200, json=_search("running"), headers=replay)])
    started = client.start_search("beans")
    assert started.meta is not None and started.meta.replayed is True

    client = _client(
        [
            httpx2.Response(200, json=_search("running")),
            httpx2.Response(200, json=_search("success"), headers=replay),
        ]
    )
    performed = client.perform_search("beans")
    assert performed.meta is not None and performed.meta.replayed is False

    client = _client(
        [
            httpx2.Response(200, json=_search("running"), headers=replay),
            httpx2.Response(200, json=_search("success")),
        ]
    )
    performed = client.perform_search("beans")
    assert performed.meta is not None and performed.meta.replayed is True
