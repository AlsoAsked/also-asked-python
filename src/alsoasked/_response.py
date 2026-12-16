"""A received response and what its headers say."""

import datetime as dt
import re
from dataclasses import dataclass, field

from alsoasked._messages import redact_text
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
        secret: The client's API key, kept out of every string an error shows.
    """

    status: int
    headers: list[tuple[str, str]]
    body: bytes
    arrived_at: float = 0.0
    request_ids: tuple[str, ...] = ()
    ray_ids: tuple[str, ...] = ()
    attempts: int = 0
    unsupported_encoding: str | None = None
    secret: str | None = field(default=None, repr=False, compare=False)

    def redact(self, text: str) -> str:
        """Replace the client's API key in server text.

        Args:
            text: Text from the server.

        Returns:
            The text with the API key replaced by ``[redacted]``.
        """
        return redact_text(text, self.secret)

    def header(self, name: str) -> str | None:
        """Return a header's value, case-insensitively, when it occurs exactly once.

        A header the response repeats counts as missing (CONTRACT.md, "Responses").

        Args:
            name: The header name.

        Returns:
            The header's value, or ``None`` when it is absent or repeated.
        """
        lower = name.lower()
        values = [value for key, value in self.headers if key.lower() == lower]
        return values[0] if len(values) == 1 else None

    def identifier(self, name: str) -> str | None:
        """Return an ``X-Request-Id`` or ``CF-Ray`` value, which never holds a comma.

        An empty value, or one with a comma (several values joined), counts as missing.

        Args:
            name: The header name.

        Returns:
            The header's value, or ``None`` when it is absent, empty, repeated or joined.
        """
        value = self.header(name)
        if value is None or value == "" or "," in value:
            return None
        return value

    def display_header(self, name: str) -> str | None:
        """Return a header's value redacted of the client's API key, for error display.

        Args:
            name: The header name.

        Returns:
            The redacted value, or ``None`` when absent or repeated.
        """
        value = self.header(name)
        return None if value is None else self.redact(value)

    @property
    def replayed(self) -> bool:
        """Whether ``Idempotent-Replayed``, trimmed of spaces and tabs, is ``true`` in any case.

        Returns:
            True only for that value; any other value or no header is False.
        """
        value = self.header("Idempotent-Replayed")
        return value is not None and value.isascii() and value.strip(" \t").lower() == "true"


# 2^53 - 1 and 9999-12-31T23:59:59Z: the largest values every language holds exactly or formats.
_MAX_COUNT = 9007199254740991
_MAX_RESET = 253402300799


_MONTHS: dict[str, int] = {
    name: number
    for number, name in enumerate(
        ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"), 1
    )
}
_WEEKDAYS = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
_IMF_FIXDATE = re.compile(
    r"(?P<weekday>Mon|Tue|Wed|Thu|Fri|Sat|Sun), (?P<day>[0-9]{2}) "
    r"(?P<month>Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec) (?P<year>[0-9]{4}) "  # pyright: ignore[reportImplicitStringConcatenation]
    r"(?P<hour>[0-9]{2}):(?P<minute>[0-9]{2}):(?P<second>[0-9]{2}) GMT"
)
# The longest delay the SDK uses or reports: 365 days (CONTRACT.md, "Rate limits").
MAX_RETRY_AFTER = 31536000


def imf_fixdate(value: str | None) -> float | None:
    """Parse a strict IMF-fixdate whose date exists and whose weekday is its date's.

    Args:
        value: The header value, if any.

    Returns:
        The time as epoch seconds, or ``None`` when the value isn't such a date.
    """
    if value is None:
        return None
    match = _IMF_FIXDATE.fullmatch(value)
    if match is None:
        return None
    try:
        moment = dt.datetime(
            int(match["year"]),
            _MONTHS[match["month"]],
            int(match["day"]),
            int(match["hour"]),
            int(match["minute"]),
            int(match["second"]),
            tzinfo=dt.UTC,
        )
    except ValueError:
        return None
    if _WEEKDAYS[moment.weekday()] != match["weekday"]:
        return None
    return moment.timestamp()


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


def _clamped(seconds: float) -> float:
    return float(min(max(0.0, seconds), MAX_RETRY_AFTER))


def _delta_seconds(digits: str) -> float:
    """Convert ASCII digits of any length to seconds, clamped to a year, without overflow.

    Args:
        digits: The digits of a Retry-After value.

    Returns:
        The seconds, at most ``MAX_RETRY_AFTER``.
    """
    significant = digits.lstrip("0")
    if len(significant) > len(str(MAX_RETRY_AFTER)):
        return float(MAX_RETRY_AFTER)
    return _clamped(int(significant or "0"))


def parse_retry_after(response: Response, *, now: float) -> float | None:
    """Parse Retry-After as delta-seconds or an IMF-fixdate relative to the response Date.

    Either form is clamped to 0 to 31536000 seconds. A ``Date`` header that isn't a valid
    IMF-fixdate counts as absent, so the local clock measures the wait.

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
        return _delta_seconds(value)
    retry_at = imf_fixdate(value)
    if retry_at is None:
        return None
    date = imf_fixdate(response.header("Date"))
    base = date if date is not None else now
    return _clamped(retry_at - base)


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
    request_id = response.identifier("X-Request-Id")
    ray_id = response.identifier("CF-Ray")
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
