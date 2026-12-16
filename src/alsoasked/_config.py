"""Client configuration and argument validation."""

import math
import platform
import re
import sys
import time
import unicodedata
import urllib.parse
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from typing import Final, cast, final

from alsoasked._enums import Environment
from alsoasked._errors import (
    ConfigurationError,
    InvalidArgumentError,
)
from alsoasked._models import Coordinates
from alsoasked._version import __version__

LIVE_BASE_URL: Final[str] = "https://alsoaskedapi.com/v1.1"
SANDBOX_BASE_URL: Final[str] = "https://sandbox.alsoaskedapi.com/v1.1"
USER_AGENT_PRODUCT: Final[str] = "also-asked-python"
# Local request building and mock transports take some time; only a server that keeps sending
# headers beyond the limit counts as late.
LOCAL_OVERHEAD_GRACE: Final[float] = 0.05
IDEMPOTENCY_KEY_PATTERN: Final[re.Pattern[str]] = re.compile(
    r"^[\x21\x23-\x2B\x2D-\x5B\x5D-\x7E]{1,255}$"
)
MAX_PORT: Final[int] = 65535
MAX_OCTET: Final[int] = 255
SEARCH_ID_PATTERN: Final[re.Pattern[str]] = re.compile(r"^[A-Za-z0-9]+$")


@final
class Clock:
    """The process clock, replaceable only through the SDK's internal test seam."""

    def __init__(self) -> None:
        self.now: Callable[[], float] = time.time
        self.monotonic: Callable[[], float] = time.monotonic
        self.sleep: Callable[[float], None] = time.sleep


@dataclass(frozen=True, slots=True)
class ClientConfig:
    """Validated, immutable client configuration.

    Attributes:
        api_key: The AlsoAsked API key.
        environment: The environment the API key and base URL belong to.
        base_url: The base URL, including the API version.
        request_timeout: The per-attempt time-to-headers limit in seconds.
        max_retries: The retry budget for no-response, 5xx and 429 attempts.
        max_retry_wait: The longest 429 Retry-After, in seconds, the client sleeps for.
        user_agent_suffix: Text appended to the User-Agent after a space.
        user_agent: The full User-Agent header value.
        clock: The clock seam, real time unless a test replaces it.
    """

    api_key: str = field(repr=False)
    environment: Environment | None
    base_url: str
    request_timeout: float | None
    max_retries: int
    max_retry_wait: float
    user_agent_suffix: str | None
    user_agent: str
    clock: Clock = field(default_factory=Clock, compare=False)


def _runtime_user_agent() -> str:
    runtime = (
        "CPython" if sys.implementation.name == "cpython" else sys.implementation.name
    )  # pragma: no cover - CPython only in CI
    return f"{USER_AGENT_PRODUCT}/{__version__} ({runtime}/{platform.python_version()})"


def _is_control(character: str) -> bool:
    return unicodedata.category(character) == "Cc"


def _is_text(value: object) -> bool:
    return isinstance(value, str)


def _is_integer(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _is_number(value: object) -> bool:
    return isinstance(value, int | float) and not isinstance(value, bool)


def _has_bad_key_characters(value: str) -> bool:
    return any(character.isspace() or _is_control(character) for character in value)


def validate_api_key(api_key: str) -> None:
    """Validate the key's local shape without ever including it in a message.

    Args:
        api_key: The AlsoAsked API key.

    Raises:
        ConfigurationError: If the key isn't ASCII text without whitespace or control characters.
    """
    if not _is_text(api_key):
        msg = "The API key must be a string."
        raise ConfigurationError(msg)
    if not api_key:
        msg = "The API key is empty."
        raise ConfigurationError(msg)
    if _has_bad_key_characters(api_key):
        msg = "The API key contains whitespace or control characters."
        raise ConfigurationError(msg)
    if not api_key.isascii():
        msg = "The API key contains characters outside printable ASCII."
        raise ConfigurationError(msg)


def _check_base_path(path: str, candidate: str) -> None:
    if path in {"", "/"}:
        msg = f"The base URL {candidate} has no path. Include the API version, for example https://alsoaskedapi.com/v1.1."
        raise ConfigurationError(msg)
    if "//" in path or path.endswith("/"):
        msg = "The base URL's path must not contain empty segments."
        raise ConfigurationError(msg)
    for segment in path.split("/"):
        if segment in {".", ".."} or urllib.parse.unquote(segment) in {".", ".."}:
            msg = "The base URL's path must not contain a dot segment."
            raise ConfigurationError(msg)
    if path.rsplit("/", 1)[-1] == "v1":
        msg = (
            f"The base URL {candidate} points at API v1, which this SDK doesn't support. "
            "Use /v1.1 instead, for example https://alsoaskedapi.com/v1.1."
        )
        raise ConfigurationError(msg)


def _check_port(netloc: str, port: int | None) -> None:
    if netloc.endswith(":"):
        msg = "The base URL's port is empty. Write a port from 1 to 65535 or leave out the colon."
        raise ConfigurationError(msg)
    if port is not None and not 1 <= port <= MAX_PORT:
        msg = "The base URL's port must be from 1 to 65535."
        raise ConfigurationError(msg)


def validate_base_url(base_url: str) -> str:
    """Validate an origin plus version path, removing one trailing slash.

    Leading or trailing whitespace, whitespace or control characters anywhere, backslashes and
    dot segments (including percent-encoded forms) are refused.

    Args:
        base_url: The base URL, including the API version.

    Returns:
        The base URL without a trailing slash.

    Raises:
        ConfigurationError: If the URL is malformed, insecure, or has no clean version path.
    """
    if not _is_text(base_url):
        msg = "The base URL must be a string."
        raise ConfigurationError(msg)
    if not base_url:
        msg = "The base URL is empty. Include the API version, for example https://alsoaskedapi.com/v1.1."
        raise ConfigurationError(msg)
    if base_url.strip() != base_url:
        msg = "The base URL has leading or trailing whitespace."
        raise ConfigurationError(msg)
    if _has_bad_key_characters(base_url) or not base_url.isascii():
        msg = "The base URL contains whitespace, control or non-ASCII characters."
        raise ConfigurationError(msg)
    if "\\" in base_url:
        msg = "The base URL must not contain a backslash."
        raise ConfigurationError(msg)
    candidate = base_url.removesuffix("/")
    try:
        parsed = urllib.parse.urlsplit(candidate)
        port = parsed.port
    except ValueError:
        msg = "The base URL isn't a valid URL."
        raise ConfigurationError(msg) from None
    if "@" in parsed.netloc or "?" in candidate or "#" in candidate:
        msg = "The base URL must not contain credentials, a query or a fragment."
        raise ConfigurationError(msg)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        msg = "The base URL must be an https URL, except to a loopback host."
        raise ConfigurationError(msg)
    _check_port(parsed.netloc, port)
    _check_base_path(parsed.path, candidate)
    if parsed.scheme == "http" and not _is_loopback(parsed.hostname):
        msg = "Plain http base URLs are allowed only to a loopback host."
        raise ConfigurationError(msg)
    return candidate


_LOOPBACK_IPV4 = re.compile(r"127\.([0-9]{1,3})\.([0-9]{1,3})\.([0-9]{1,3})")


def _is_loopback(host: str) -> bool:
    """Whether a host, as written, is ``localhost``, a dotted-decimal ``127.x.y.z`` or ``::1``.

    Args:
        host: The URL's host, without brackets.

    Returns:
        True for those three forms only; ``127.1`` and ``::ffff:127.0.0.1`` are not loopback here.
    """
    if host in {"localhost", "::1"}:
        return True
    match = _LOOPBACK_IPV4.fullmatch(host)
    return match is not None and all(int(part) <= MAX_OCTET for part in match.groups())


def _infer_environment(api_key: str) -> Environment | None:
    if api_key.startswith("aa-live-"):
        return Environment.LIVE
    if api_key.startswith("aa-sandbox-"):
        return Environment.SANDBOX
    return None


def make_config(  # noqa: C901 - one check per option
    api_key: str,
    *,
    environment: Environment | str | None,
    base_url: str | None,
    request_timeout: float | None,
    max_retries: int,
    max_retry_wait: float,
    user_agent_suffix: str | None,
) -> ClientConfig:
    """Validate constructor options and resolve the environment and base URL.

    Args:
        api_key: The AlsoAsked API key.
        environment: The environment the API key and base URL belong to.
        base_url: The base URL, including the API version.
        request_timeout: The per-attempt time-to-headers limit in seconds.
        max_retries: The retry budget for no-response, 5xx and 429 attempts.
        max_retry_wait: The longest 429 Retry-After, in seconds, the client sleeps for.
        user_agent_suffix: Text appended to the User-Agent after a space.

    Returns:
        The resolved configuration.

    Raises:
        ConfigurationError: If an option is invalid or the key and environment disagree.
    """
    validate_api_key(api_key)
    if request_timeout is not None and (
        not _is_number(request_timeout)
        or not math.isfinite(request_timeout)
        or request_timeout <= 0
    ):
        msg = "request_timeout must be a finite number of seconds, greater than zero."
        raise ConfigurationError(msg)
    if not _is_integer(max_retries) or max_retries < 0:
        msg = "max_retries must be a non-negative integer."
        raise ConfigurationError(msg)
    if not _is_number(max_retry_wait) or not math.isfinite(max_retry_wait) or max_retry_wait < 0:
        msg = "max_retry_wait must be a finite number of seconds, at least zero."
        raise ConfigurationError(msg)
    if user_agent_suffix is not None and (
        not _is_text(user_agent_suffix)
        or not user_agent_suffix.isascii()
        or any(_is_control(character) for character in user_agent_suffix)
    ):
        msg = "user_agent_suffix must be ASCII text without control characters."
        raise ConfigurationError(msg)
    inferred = _infer_environment(api_key)
    if environment is not None:
        try:
            asserted = Environment(environment)
        except (TypeError, ValueError):
            msg = "environment must be 'live' or 'sandbox'."
            raise ConfigurationError(msg) from None
        if inferred is not None and asserted is not inferred:
            msg = f"The API key is for {inferred.value}, not {asserted.value}."
            raise ConfigurationError(msg)
        if base_url is None and inferred is None:
            msg = "The API key's prefix isn't recognised; pass base_url to use it."
            raise ConfigurationError(msg)
        inferred = asserted
    if base_url is None:
        if inferred is None:
            msg = "The API key's prefix isn't recognised; pass base_url to use it."
            raise ConfigurationError(msg)
        resolved = LIVE_BASE_URL if inferred is Environment.LIVE else SANDBOX_BASE_URL
    else:
        resolved = validate_base_url(base_url)
    agent = _runtime_user_agent()
    if user_agent_suffix:
        agent = f"{agent} {user_agent_suffix}"
    return ClientConfig(
        api_key=api_key,
        environment=inferred,
        base_url=resolved,
        request_timeout=float(request_timeout) if request_timeout is not None else None,
        max_retries=max_retries,
        max_retry_wait=float(max_retry_wait),
        user_agent_suffix=user_agent_suffix,
        user_agent=agent,
    )


def validate_search_id(search_id: str) -> str:
    """Validate an ID before it reaches the URL path.

    Args:
        search_id: The ID of the search the call is about.

    Returns:
        The search ID.

    Raises:
        InvalidArgumentError: If the ID isn't a non-empty run of ASCII letters and digits.
    """
    if not _is_text(search_id) or not SEARCH_ID_PATTERN.fullmatch(search_id):
        msg = "search_id must be a non-empty run of ASCII letters and digits."
        raise InvalidArgumentError("search_id", msg)
    return search_id


def validate_idempotency_key(key: str) -> str:
    """Validate the server's idempotency-key format without trimming or rewriting it.

    Args:
        key: The idempotency key.

    Returns:
        The key.

    Raises:
        InvalidArgumentError: If the key doesn't match the server's format.
    """
    if not _is_text(key) or IDEMPOTENCY_KEY_PATTERN.fullmatch(key) is None:
        msg = (
            "idempotency_key must be 1 to 255 visible ASCII characters, with no space, "
            "double quote, comma, backslash, CR or LF."
        )
        raise InvalidArgumentError("idempotency_key", msg)
    return key


def validate_terms(terms: str | Sequence[str]) -> tuple[str, ...]:
    """Return terms as a tuple; reject sets and malformed values before sending.

    Args:
        terms: The search terms, in order.

    Returns:
        The terms as a tuple.

    Raises:
        InvalidArgumentError: If the terms aren't a non-empty ordered sequence of strings.
    """
    raw: object = terms
    if isinstance(raw, str):
        values: tuple[object, ...] = (raw,)
    elif isinstance(raw, Sequence) and not isinstance(raw, bytes | bytearray):  # pyright: ignore[reportUnnecessaryIsInstance]
        values = tuple(raw)
    else:
        msg = "terms must be a string or an ordered sequence of strings; a set is rejected."
        raise InvalidArgumentError("terms", msg)
    if not values or any(not isinstance(term, str) for term in values):  # pyright: ignore[reportUnnecessaryIsInstance]
        msg = "terms must be a non-empty sequence of strings."
        raise InvalidArgumentError("terms", msg)
    if any(not _is_encodable(term) for term in values):
        msg = "terms must be valid Unicode text, without lone surrogates."
        raise InvalidArgumentError("terms", msg)
    return tuple(cast("Sequence[str]", values))


def _is_encodable(text: object) -> bool:
    if not isinstance(text, str):
        return False
    try:
        _ = text.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return True


def validate_search_options(
    language: object, region: object, fresh: object, notify_webhooks: object
) -> None:
    """Reject a search option of the wrong type before anything is sent.

    Args:
        language: The language, if any.
        region: The region, if any.
        fresh: Whether to skip the cache, if set.
        notify_webhooks: Whether to notify webhooks, if set.

    Raises:
        InvalidArgumentError: If a text option isn't text or a flag isn't a boolean.
    """
    for name, value in (("language", language), ("region", region)):
        if value is not None and not _is_encodable(value):
            msg = f"{name} must be a constant or a text code."
            raise InvalidArgumentError(name, msg)
    for name, value in (("fresh", fresh), ("notify_webhooks", notify_webhooks)):
        if value is not None and not isinstance(value, bool):
            msg = f"{name} must be a boolean."
            raise InvalidArgumentError(name, msg)


def validate_seconds(name: str, value: object, *, optional: bool = False) -> None:
    """Reject a duration that isn't a finite number of seconds, at least zero.

    Args:
        name: The option's name.
        value: The duration.
        optional: Whether ``None`` means no bound.

    Raises:
        InvalidArgumentError: If it isn't a number, is NaN or infinite, or is negative.
    """
    if value is None and optional:
        return
    if not _is_number(value) or not math.isfinite(cast("float", value)) or cast("float", value) < 0:
        msg = f"{name} must be a finite number of seconds, at least zero."
        raise InvalidArgumentError(name, msg)


def validate_coordinates(coordinates: Coordinates | None) -> Coordinates | None:
    """Reject NaN and infinity locally; the server checks ranges.

    Args:
        coordinates: The point that localises the search, if any.

    Returns:
        The coordinates, or ``None``.

    Raises:
        InvalidArgumentError: If ``coordinates`` isn't a ``Coordinates`` or a coordinate isn't a
            finite number.
    """
    if coordinates is None:
        return None
    raw = cast("object", coordinates)
    if not isinstance(raw, Coordinates):
        msg = "coordinates must hold two finite numbers."
        raise InvalidArgumentError("coordinates", msg)
    if not _is_number(raw.latitude) or not _is_number(raw.longitude):
        msg = "coordinates must hold two finite numbers."
        raise InvalidArgumentError("coordinates", msg)
    if not (math.isfinite(raw.latitude) and math.isfinite(raw.longitude)):
        msg = "coordinates must hold two finite numbers."
        raise InvalidArgumentError("coordinates", msg)
    return raw
