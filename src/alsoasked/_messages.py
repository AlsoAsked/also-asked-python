"""Error-message fragments shared by the transport and both clients."""

import datetime as dt
from collections.abc import Sequence

from alsoasked._defaults import BODY_EXCERPT_LIMIT


def rfc3339(moment: dt.datetime) -> str:
    """Format a UTC timestamp as RFC 3339.

    Args:
        moment: The moment.

    Returns:
        The ``YYYY-MM-DDTHH:MM:SSZ`` text.
    """
    return moment.astimezone(dt.UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def call_perform_with_key(key: str) -> str:
    """Return the safe-resend instruction for a search whose outcome is unknown.

    Args:
        key: The idempotency key to resend with.

    Returns:
        The instruction.
    """
    return (
        f'perform_search(terms, idempotency_key="{key}") again within 24 hours of the first '
        "attempt, with the same terms in the same order and the same options."
    )


def body_excerpt(body: bytes) -> str:
    """Return the UTF-8 replacement text of at most the excerpt limit.

    Args:
        body: The raw body.

    Returns:
        The excerpt.
    """
    return body.decode("utf-8", errors="replace")[:BODY_EXCERPT_LIMIT]


def request_suffix(
    request_ids: Sequence[str],
    ray_ids: Sequence[str],
    *,
    method: str,
    path: str,
    last_response_at: float | None,
    last_attempt_at: float | None,
) -> str:
    """Return the request-identifying sentence appended to an error message.

    Args:
        request_ids: Every request ID seen, in order.
        ray_ids: Every Ray ID seen, in order.
        method: The HTTP method.
        path: The request path.
        last_response_at: When the last response arrived, if any.
        last_attempt_at: When the last attempt was sent, if no response arrived.

    Returns:
        The suffix, beginning with a space.
    """
    if request_ids:
        return f" Request IDs: {', '.join(request_ids)}."
    if ray_ids:
        ray = ray_ids[-1]
        when = rfc3339(dt.datetime.fromtimestamp(last_response_at or 0.0, tz=dt.UTC))
        return f" No request ID; Ray ID {ray}, last response at {when}, {method} {path}."
    if last_response_at is not None:
        when = rfc3339(dt.datetime.fromtimestamp(last_response_at, tz=dt.UTC))
        return f" No request ID; last response at {when}, {method} {path}."
    when = rfc3339(dt.datetime.fromtimestamp(last_attempt_at or 0.0, tz=dt.UTC))
    return f" No response; last attempt sent at {when}, {method} {path}."
