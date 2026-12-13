"""After a lost POST, only a typed body on the status that carries it proves no search exists."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

import httpx2
import pytest
from conformance_support.inprocess import VirtualClock

import alsoasked
from alsoasked._config import Clock

if TYPE_CHECKING:
    from collections.abc import Callable

KEY = "aa-sandbox-" + "0" * 32
IDEMPOTENCY_KEY = "7f1b7c3e-2d4a-4e8e-9d0a-0123456789ab"


def _typed(status: int, body_type: str) -> httpx2.Response:
    body = json.dumps({"status": body_type, "message": "typed"}).encode()
    return httpx2.Response(status, content=body, headers={"Content-Type": "application/json"})


def _client(reply: httpx2.Response) -> alsoasked.AlsoAskedClient:
    """Return a client whose first attempt is reset and whose second gets the reply."""
    attempts: list[httpx2.Request] = []
    clock = VirtualClock(1_796_126_400.0)

    def handler(request: httpx2.Request) -> httpx2.Response:
        attempts.append(request)
        if len(attempts) == 1:
            raise httpx2.ReadError("reset", request=request)
        return reply

    client = alsoasked.AlsoAskedClient(
        KEY,
        base_url="http://127.0.0.1:9/v1.1",
        max_retries=1,
        http_client=httpx2.Client(transport=httpx2.MockTransport(handler)),
    )
    transport = client._transport  # pyright: ignore[reportPrivateUsage]
    seam = Clock()
    seam.now, seam.monotonic, seam.sleep = clock.now, clock.monotonic, clock.sleep
    transport.clock = seam
    transport.random = lambda: 0.0
    return client


def _start(client: alsoasked.AlsoAskedClient) -> object:
    return client.start_search("beans", idempotency_key=IDEMPOTENCY_KEY)


def _perform(client: alsoasked.AlsoAskedClient) -> object:
    return client.perform_search("beans", idempotency_key=IDEMPOTENCY_KEY)


CALLS: list[Callable[[alsoasked.AlsoAskedClient], object]] = [_start, _perform]
PROOFS = [
    (400, "invalid_body", alsoasked.BadRequestError),
    (402, "insufficient_credits", alsoasked.InsufficientCreditsError),
    (422, "validation", alsoasked.ValidationError),
    (422, "idempotency_key_mismatch", alsoasked.IdempotencyKeyMismatchError),
]
NOT_PROOFS = [
    (503, "invalid_body"),
    (404, "insufficient_credits"),
    (503, "validation"),
    (400, "insufficient_credits"),
    (402, "invalid_body"),
    (404, "not_found"),
]


@pytest.mark.parametrize("call", CALLS)
@pytest.mark.parametrize(("status", "body_type", "error_class"), PROOFS)
def test_a_typed_body_on_its_own_status_proves_no_search_exists(
    call: Callable[[alsoasked.AlsoAskedClient], object],
    status: int,
    body_type: str,
    error_class: type[alsoasked.APIError],
) -> None:
    with pytest.raises(error_class) as caught:
        _ = call(_client(_typed(status, body_type)))
    assert not isinstance(caught.value, alsoasked.SearchOutcomeUnknownError)


@pytest.mark.parametrize("call", CALLS)
@pytest.mark.parametrize(("status", "body_type"), NOT_PROOFS)
def test_a_typed_body_on_another_status_leaves_the_outcome_unknown(
    call: Callable[[alsoasked.AlsoAskedClient], object], status: int, body_type: str
) -> None:
    with pytest.raises(alsoasked.SearchOutcomeUnknownError):
        _ = call(_client(_typed(status, body_type)))
