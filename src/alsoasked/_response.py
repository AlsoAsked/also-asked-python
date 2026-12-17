"""A received response and what its headers say."""

import datetime as dt
import re
from dataclasses import dataclass, field
from email.utils import parsedate_to_datetime

from alsoasked._messages import redact_text
from alsoasked._models import RateLimit, ResponseMeta


@dataclass(slots=True)
class Response:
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
        return redact_text(text, self.secret)

    def header(self, name: str) -> str | None:
        lower = name.lower()
        values = [value for key, value in self.headers if key.lower() == lower]
        return values[0] if len(values) == 1 else None

    def identifier(self, name: str) -> str | None:
        value = self.header(name)
        if value is None or value == "" or "," in value:
            return None
        return value

    def display_header(self, name: str) -> str | None:
        value = self.header(name)
        return None if value is None else self.redact(value)

    @property
    def replayed(self) -> bool:
        value = self.header("Idempotent-Replayed")
        return value is not None and value.isascii() and value.strip(" \t").lower() == "true"


# The longest delay the SDK uses or reports: 365 days (CONTRACT.md, "Rate limits").
MAX_RETRY_AFTER = 31536000


def http_date(value: str | None) -> float | None:
    if value is None:
        return None
    try:
        moment = parsedate_to_datetime(value)
    except (TypeError, ValueError, OverflowError):
        return None
    moment = moment.replace(tzinfo=dt.UTC) if moment.tzinfo is None else moment.astimezone(dt.UTC)
    try:
        return moment.timestamp()
    except (OverflowError, OSError, ValueError):
        return None


def _integer(text: str | None) -> int | None:
    if text is None or re.fullmatch(r"[0-9]+", text) is None:
        return None
    try:
        return int(text)
    except ValueError:
        return None


def _clamped(seconds: float) -> float:
    return float(min(max(0.0, seconds), MAX_RETRY_AFTER))


def _delta_seconds(digits: str) -> float:
    significant = digits.lstrip("0")
    if len(significant) > len(str(MAX_RETRY_AFTER)):
        return float(MAX_RETRY_AFTER)
    return _clamped(int(significant or "0"))


def parse_retry_after(response: Response, *, now: float) -> float | None:
    value = response.header("Retry-After")
    if value is None:
        return None
    if re.fullmatch(r"[0-9]+", value):
        return _delta_seconds(value)
    retry_at = http_date(value)
    if retry_at is None:
        return None
    date = http_date(response.header("Date"))
    base = date if date is not None else now
    return _clamped(retry_at - base)


def response_meta(
    response: Response, *, idempotency_key: str | None = None, replayed: bool = False
) -> ResponseMeta:
    request_id = response.identifier("X-Request-Id")
    ray_id = response.identifier("CF-Ray")
    credits_text = response.header("X-AlsoAsked-Credits")
    credit_balance = _integer(credits_text)
    limit = _integer(response.header("X-RateLimit-Limit"))
    remaining = _integer(response.header("X-RateLimit-Remaining"))
    reset = _integer(response.header("X-RateLimit-Reset"))
    rate_limit: RateLimit | None = None
    if limit is not None and remaining is not None and reset is not None:
        try:
            reset_at = dt.datetime.fromtimestamp(reset, tz=dt.UTC)
        except (OverflowError, OSError, ValueError):
            pass
        else:
            rate_limit = RateLimit(limit=limit, remaining=remaining, reset_at=reset_at)
    return ResponseMeta(
        request_id=request_id,
        ray_id=ray_id,
        credits=credit_balance,
        rate_limit=rate_limit,
        idempotency_key=idempotency_key,
        replayed=replayed,
    )
