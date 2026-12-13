"""A received response and what its headers say."""

import datetime as dt
import email.utils
import re
from dataclasses import dataclass

from alsoasked._models import RateLimit, ResponseMeta


@dataclass(slots=True)
class Response:
    """One HTTP response, already read, with the data the SDK needs.

    Attributes:
        status: The HTTP status code.
        headers: The response headers.
        body: The response body.
        arrived_at: When the response arrived.
        request_ids: The X-Request-Id values seen so far.
        ray_ids: The CF-Ray values seen so far.
        attempts: The number of attempts made so far.
        unsupported_encoding: The Content-Encoding no decoder handles, when the body is undecoded.
    """

    status: int
    headers: list[tuple[str, str]]
    body: bytes
    arrived_at: float = 0.0
    request_ids: tuple[str, ...] = ()
    ray_ids: tuple[str, ...] = ()
    attempts: int = 0
    unsupported_encoding: str | None = None

    def header(self, name: str) -> str | None:
        """Return the first header value, case-insensitively.

        Args:
            name: The header name.

        Returns:
            The header's value, or ``None`` when it is absent.
        """
        lower = name.lower()
        for key, value in self.headers:
            if key.lower() == lower:
                return value
        return None


# 2^53 - 1 and 9999-12-31T23:59:59Z: the largest values every language holds exactly or formats.
_MAX_COUNT = 9007199254740991
_MAX_RESET = 253402300799


def _header_datetime(value: str | None) -> dt.datetime | None:
    if value is None:
        return None
    try:
        parsed = email.utils.parsedate_to_datetime(value)
    except (TypeError, ValueError):
        return None
    # parse_retry_after's HTTP-date regex only admits GMT, which is already aware.
    if parsed.tzinfo is None:  # pragma: no cover
        parsed = parsed.replace(tzinfo=dt.UTC)
    return parsed


def _integer(text: str | None, *, maximum: int) -> int | None:
    """Parse an ASCII integer header.

    Args:
        text: The header value, if any.
        maximum: The largest usable value.

    Returns:
        The integer, or ``None`` when the header is absent, malformed or beyond ``maximum``.
    """
    if text is None or not re.fullmatch(r"[0-9]+", text):
        return None
    try:
        value = int(text)
    except ValueError:
        return None
    return value if value <= maximum else None


def _seconds(digits: str) -> float | None:
    """Convert ASCII digits to seconds.

    Args:
        digits: The digits of a Retry-After value.

    Returns:
        The seconds, or ``None`` when the number is too large.
    """
    try:
        return float(int(digits))
    except (OverflowError, ValueError):
        return None


def parse_retry_after(response: Response, *, now: float) -> float | None:
    """Parse Retry-After as seconds or an HTTP date relative to the response Date.

    Args:
        response: The response the server sent.
        now: The current wall-clock time.

    Returns:
        The wait in seconds, or ``None`` when the header is missing or unusable.
    """
    value = response.header("Retry-After")
    if value is None:
        return None
    if re.fullmatch(r"[0-9]+", value):
        return _seconds(value)
    date_header = response.header("Date")
    if date_header is not None and _header_datetime(date_header) is None:
        return None
    if not re.fullmatch(
        r"(?:Mon|Tue|Wed|Thu|Fri|Sat|Sun), [0-9]{2} "
        r"(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec) "
        r"[0-9]{4} [0-9]{2}:[0-9]{2}:[0-9]{2} GMT",  # pyright: ignore[reportImplicitStringConcatenation]
        value,
    ):
        return None
    retry_at = _header_datetime(value)
    if retry_at is None:
        return None
    date = _header_datetime(date_header)
    base = date.timestamp() if date is not None else now
    return max(0.0, retry_at.timestamp() - base)


def response_meta(
    response: Response, *, idempotency_key: str | None = None, replayed: bool = False
) -> ResponseMeta:
    """Build ResponseMeta from headers, never zero-filling missing values.

    Args:
        response: The response the server sent.
        idempotency_key: The key the call sends as Idempotency-Key, if any.
        replayed: Whether the server replayed an earlier response for the key.

    Returns:
        The response's metadata.
    """
    request_id = response.header("X-Request-Id")
    ray_id = response.header("CF-Ray")
    credits_text = response.header("X-AlsoAsked-Credits")
    credit_balance = _integer(credits_text, maximum=_MAX_COUNT)
    limit = _integer(response.header("X-RateLimit-Limit"), maximum=_MAX_COUNT)
    remaining = _integer(response.header("X-RateLimit-Remaining"), maximum=_MAX_COUNT)
    reset = _integer(response.header("X-RateLimit-Reset"), maximum=_MAX_RESET)
    rate_limit: RateLimit | None = None
    if limit is not None and remaining is not None and reset is not None:
        reset_at = dt.datetime.fromtimestamp(reset, tz=dt.UTC)
        rate_limit = RateLimit(limit=limit, remaining=remaining, reset_at=reset_at)
    return ResponseMeta(
        request_id=request_id,
        ray_id=ray_id,
        credits=credit_balance,
        rate_limit=rate_limit,
        idempotency_key=idempotency_key,
        replayed=replayed,
    )
