"""Client configuration and argument validation."""

import ipaddress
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


def _has_bad_key_characters(value: str) -> bool:
    return any(character.isspace() or _is_control(character) for character in value)


def validate_api_key(api_key: str) -> None:
    """Validate the key's local shape without ever including it in a message.

    Args:
        api_key: The AlsoAsked API key.

    Raises:
        ConfigurationError: When the operation raises ``ConfigurationError``.
    """
    if not api_key:
        msg = "The API key is empty."
        raise ConfigurationError(msg)
    if _has_bad_key_characters(api_key):
        msg = "The API key contains whitespace or control characters."
        raise ConfigurationError(msg)


def validate_base_url(base_url: str) -> str:
    """Validate and normalise an origin plus version path.

    Args:
        base_url: The base URL, including the API version.

    Returns:
        The base URL without a trailing slash.

    Raises:
        ConfigurationError: When the operation raises ``ConfigurationError``.
    """
    candidate = base_url.strip()
    if not candidate:
        msg = "The base URL is empty. Include the API version, for example https://alsoaskedapi.com/v1.1."
        raise ConfigurationError(msg)
    candidate = candidate.removesuffix("/")
    try:
        parsed = urllib.parse.urlsplit(candidate)
        port = parsed.port
    except ValueError:
        msg = "The base URL isn't a valid URL."
        raise ConfigurationError(msg) from None
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        msg = "The base URL must be an https URL, except to a loopback host."
        raise ConfigurationError(msg)
    if not parsed.path:
        msg = f"The base URL {candidate} has no path. Include the API version, for example https://alsoaskedapi.com/v1.1."
        raise ConfigurationError(msg)
    if parsed.scheme == "http" and not _is_loopback(parsed.hostname):
        msg = "Plain http base URLs are allowed only to a loopback host."
        raise ConfigurationError(msg)
    # urllib raises ValueError for ports above 65535 before this check; keep the guard explicit.
    if port is not None and not 1 <= port <= MAX_PORT:  # pragma: no cover
        msg = "The base URL has an invalid port."
        raise ConfigurationError(msg)
    return candidate


def _is_loopback(host: str) -> bool:
    if host == "localhost":
        return True
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return False
    return address.is_loopback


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
        ConfigurationError: When the operation raises ``ConfigurationError``.
    """
    validate_api_key(api_key)
    if request_timeout is not None and (
        isinstance(request_timeout, bool)
        or not math.isfinite(request_timeout)
        or request_timeout < 0
    ):
        msg = "request_timeout must be a finite number of seconds, at least zero."
        raise ConfigurationError(msg)
    if isinstance(max_retries, bool) or max_retries < 0:
        msg = "max_retries must be a non-negative integer."
        raise ConfigurationError(msg)
    if isinstance(max_retry_wait, bool) or not math.isfinite(max_retry_wait) or max_retry_wait < 0:
        msg = "max_retry_wait must be a finite number of seconds, at least zero."
        raise ConfigurationError(msg)
    if user_agent_suffix is not None and any(
        _is_control(character) for character in user_agent_suffix
    ):
        msg = "user_agent_suffix must be text without control characters."
        raise ConfigurationError(msg)
    inferred = _infer_environment(api_key)
    if environment is not None:
        try:
            asserted = Environment(environment)
        except ValueError:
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
        InvalidArgumentError: When the operation raises ``InvalidArgumentError``.
    """
    if not SEARCH_ID_PATTERN.fullmatch(search_id):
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
        InvalidArgumentError: When the operation raises ``InvalidArgumentError``.
    """
    if IDEMPOTENCY_KEY_PATTERN.fullmatch(key) is None:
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
        InvalidArgumentError: When the operation raises ``InvalidArgumentError``.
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
    return tuple(cast("Sequence[str]", values))


def validate_coordinates(coordinates: Coordinates | None) -> Coordinates | None:
    """Reject NaN and infinity locally; the server checks ranges.

    Args:
        coordinates: The point that localises the search, if any.

    Returns:
        The coordinates, or ``None``.

    Raises:
        InvalidArgumentError: When the operation raises ``InvalidArgumentError``.
    """
    if coordinates is None:
        return None
    if not (math.isfinite(coordinates.latitude) and math.isfinite(coordinates.longitude)):
        msg = "coordinates must hold two finite numbers."
        raise InvalidArgumentError("coordinates", msg)
    return coordinates
