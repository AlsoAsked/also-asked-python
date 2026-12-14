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
    """The deadline protocol the policy reads."""

    def remaining(self) -> float | None:
        """Return the seconds left.

        Returns:
            The seconds left, or ``None`` when there is no bound.
        """


@dataclass(frozen=True, slots=True)
class Retry:
    """Send the request again after ``delay`` seconds.

    Attributes:
        delay: The sleep before the next attempt.
        ambiguous: Whether the attempt may have created and charged a search.
        conflict: Whether the response was a 409 idempotency-key conflict.
        rate_limited: Whether the response was a 429.
    """

    delay: float
    ambiguous: bool = False
    conflict: bool = False
    rate_limited: bool = False


@dataclass(frozen=True, slots=True)
class Raise:
    """Stop retrying; the caller builds the error from the response."""


@dataclass(frozen=True, slots=True)
class Done:
    """The response is a success."""


Action = Retry | Raise | Done


def is_server_error(status: int) -> bool:
    """Return whether a status is in the 5xx server-error range.

    Args:
        status: The HTTP status.

    Returns:
        True for statuses 500 through 599.
    """
    return HTTPStatus.INTERNAL_SERVER_ERROR <= status < HTTPStatus.INTERNAL_SERVER_ERROR + 100


def backoff(retry_number: int, draw: float) -> float:
    """Return the jittered exponential backoff for a retry.

    Args:
        retry_number: The 1-based retry number.
        draw: A value in [0, 1).

    Returns:
        Seconds to sleep.
    """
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
    """Classify one response.

    Args:
        status: The HTTP status.
        typed_status: The body's ``status`` field, or ``None``; only a 409 with
            ``idempotency_key_in_progress`` is a conflict.
        is_post: Whether this is POST /search.
        poll: Whether this is a wait-for-search poll.
        retry_after: The parsed Retry-After, or ``None``.
        retry_number: The 1-based retry number.
        conflict_attempt: The 1-based conflict attempt number.
        max_retry_wait: The caller's maximum 429 sleep.
        draw: A function returning a value in [0, 1) for jitter.

    Returns:
        ``Retry``, ``Raise`` or ``Done``.
    """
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
    """Return the 409 conflict retry.

    Args:
        retry_after: The parsed Retry-After, if any.
        conflict_attempt: The 1-based conflict attempt number.
        draw: A value in [0, 1) for jitter.

    Returns:
        The retry.
    """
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
    """Return the 429 action: retry within the wait budget, or raise.

    Args:
        retry_after: The parsed Retry-After, if any.
        retry_number: The 1-based retry number.
        max_retry_wait: The caller's maximum 429 sleep.
        draw: A function returning a value in [0, 1) for jitter.
        poll: Whether this is a wait-for-search poll.

    Returns:
        The action.
    """
    if not poll and retry_after is not None and retry_after > max_retry_wait:
        return Raise()
    delay = retry_after + draw() if retry_after is not None else backoff(retry_number, draw())
    return Retry(delay, rate_limited=True)


def bounded_delay(delay: float, bounds: Sequence[_Bound | None]) -> tuple[float, bool]:
    """Cut ``delay`` at the earliest active bound.

    Args:
        delay: The requested sleep.
        bounds: The active deadline bounds; ``None`` entries are inactive.

    Returns:
        The sleep and whether it was cut short by a bound.
    """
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
