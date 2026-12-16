"""The retry policy as pure functions.

``classify`` turns one response into ``Retry``, ``Raise`` or ``Done``. ``bounded_delay`` cuts a
sleep at the earliest active deadline. The engine calls these; the HTTP drivers never do.
"""

import math
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from http import HTTPStatus
from typing import Protocol

from alsoasked._defaults import (
    BACKOFF_BASE,
    BACKOFF_CAP,
    CONFLICT_INTERVAL_CAP,
    CONFLICT_MINIMUM_WAIT,
)


class _Bound(Protocol):
    def remaining(self) -> float | None: ...


@dataclass(frozen=True, slots=True)
class Retry:
    delay: float
    ambiguous: bool = False
    conflict: bool = False
    rate_limited: bool = False


@dataclass(frozen=True, slots=True)
class Raise:
    pass


@dataclass(frozen=True, slots=True)
class Done:
    pass


Action = Retry | Raise | Done


def is_server_error(status: int) -> bool:
    return HTTPStatus.INTERNAL_SERVER_ERROR <= status < HTTPStatus.INTERNAL_SERVER_ERROR + 100


def backoff(retry_number: int, draw: float) -> float:
    raw = BACKOFF_BASE * math.pow(2.0, retry_number - 1)
    cap = min(BACKOFF_CAP, raw)
    return cap * (0.5 + 0.5 * draw)


def classify(
    status: int,
    *,
    typed_status: str | None,
    is_post: bool,
    poll: bool,
    retry_after: float | None,
    retry_number: int,
    conflict_attempt: int,
    max_retry_wait: float,
    draw: Callable[[], float],
) -> Action:
    if HTTPStatus.OK <= status < HTTPStatus.MULTIPLE_CHOICES:
        return Done()
    if HTTPStatus.MULTIPLE_CHOICES <= status < HTTPStatus.BAD_REQUEST:
        return Raise()
    if status == HTTPStatus.CONFLICT and is_post and typed_status == "idempotency_key_in_progress":
        return _conflict_retry(retry_after, conflict_attempt, draw())
    if status == HTTPStatus.TOO_MANY_REQUESTS:
        return _rate_limit_retry(retry_after, retry_number, max_retry_wait, draw, poll=poll)
    if is_server_error(status) and status not in {525, 526}:
        ambiguous = is_post and typed_status != "internal_server"
        return Retry(backoff(retry_number, draw()), ambiguous=ambiguous)
    return Raise()


def _conflict_retry(retry_after: float | None, conflict_attempt: int, draw: float) -> Retry:
    raw = max(retry_after or 0.0, CONFLICT_MINIMUM_WAIT) * math.pow(2.0, conflict_attempt - 1)
    return Retry(min(raw, CONFLICT_INTERVAL_CAP) + draw, ambiguous=True, conflict=True)


def _rate_limit_retry(
    retry_after: float | None,
    retry_number: int,
    max_retry_wait: float,
    draw: Callable[[], float],
    *,
    poll: bool,
) -> Action:
    if not poll and retry_after is not None and retry_after > max_retry_wait:
        return Raise()
    delay = retry_after + draw() if retry_after is not None else backoff(retry_number, draw())
    return Retry(delay, rate_limited=True)


def bounded_delay(delay: float, bounds: Sequence[_Bound | None]) -> tuple[float, bool]:
    limits: list[float] = []
    for bound in bounds:
        if bound is not None:
            remaining = bound.remaining()
            if remaining is not None:
                limits.append(remaining)
    if not limits:
        return delay, False
    remaining = min(limits)
    if delay >= remaining:
        return max(0.0, remaining), True
    return delay, False
