"""Client configuration and argument validation."""

import inspect
import ipaddress
import logging
import math
import platform
import re
import sys
import time
import unicodedata
import urllib.parse
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from typing import Any, Final, TypeAlias, cast, final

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
IDEMPOTENCY_KEY_PATTERN: Final[re.Pattern[str]] = re.compile(
    r"^[\x21\x23-\x2B\x2D-\x5B\x5D-\x7E]{1,255}$"
)
SEARCH_ID_PATTERN: Final[re.Pattern[str]] = re.compile(r"^[A-Za-z0-9]+$")

LoggerOption: TypeAlias = logging.Logger | logging.LoggerAdapter[Any] | Callable[[str], None]


@final
class Clock:
    def __init__(self) -> None:
        self.now: Callable[[], float] = time.time
        self.monotonic: Callable[[], float] = time.monotonic
        self.sleep: Callable[[float], None] = time.sleep


@dataclass(frozen=True, slots=True)
class ClientConfig:
    api_key: str = field(repr=False)
    environment: Environment | None
    base_url: str
    request_timeout: float | None
    max_retries: int
    max_retry_wait: float
    user_agent_suffix: str | None
    user_agent: str
    clock: Clock = field(default_factory=Clock, compare=False)
    logger: Callable[[str], None] | None = field(default=None, compare=False, repr=False)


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


def validate_base_url(base_url: str) -> str:
    if not _is_text(base_url):
        msg = "The base URL must be a string."
        raise ConfigurationError(msg)
    try:
        parsed = urllib.parse.urlsplit(base_url)
        _ = parsed.port
    except ValueError:
        msg = "The base URL isn't a valid URL."
        raise ConfigurationError(msg) from None
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        msg = "The base URL must be an https URL, except to a loopback host."
        raise ConfigurationError(msg)
    if parsed.username is not None or parsed.password is not None:
        msg = "The base URL must not contain userinfo."
        raise ConfigurationError(msg)
    if parsed.query or parsed.fragment:
        msg = "The base URL must not contain a query or a fragment."
        raise ConfigurationError(msg)
    path = parsed.path.removesuffix("/")
    if not path:
        msg = f"The base URL {base_url} has no path. Include the API version, for example https://alsoaskedapi.com/v1.1."
        raise ConfigurationError(msg)
    if path.rsplit("/", 1)[-1] == "v1":
        msg = (
            f"The base URL {base_url} points at API v1, which this SDK doesn't support. "
            "Use /v1.1 instead, for example https://alsoaskedapi.com/v1.1."
        )
        raise ConfigurationError(msg)
    if parsed.scheme == "http" and not _is_loopback(parsed.hostname):
        msg = "Plain http base URLs are allowed only to a loopback host."
        raise ConfigurationError(msg)
    return base_url[:-1] if parsed.path.endswith("/") else base_url


def _is_loopback(host: str) -> bool:
    if host.lower() == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def _infer_environment(api_key: str) -> Environment | None:
    if api_key.startswith("aa-live-"):
        return Environment.LIVE
    if api_key.startswith("aa-sandbox-"):
        return Environment.SANDBOX
    return None


def _log_sink(logger: LoggerOption | None) -> Callable[[str], None] | None:
    if logger is None:
        return None
    if isinstance(logger, logging.Logger | logging.LoggerAdapter):
        return logger.debug
    return logger


def make_config(  # noqa: C901, PLR0912 - one check per option
    api_key: str,
    *,
    environment: Environment | str | None,
    base_url: str | None,
    request_timeout: float | None,
    max_retries: int,
    max_retry_wait: float,
    user_agent_suffix: str | None,
    logger: LoggerOption | None = None,
) -> ClientConfig:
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
    raw_logger = cast("object", logger)
    if isinstance(raw_logger, logging.Logger | logging.LoggerAdapter):
        if inspect.iscoroutinefunction(raw_logger.debug):
            msg = "logger.debug must be synchronous; an async logger would never be awaited."
            raise ConfigurationError(msg)
    elif raw_logger is not None:
        if not callable(raw_logger):
            msg = "logger must be a logging.Logger, logging.LoggerAdapter, callable or None."
            raise ConfigurationError(msg)
        if inspect.iscoroutinefunction(raw_logger):
            msg = "logger must be synchronous; an async logger would never be awaited."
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
        logger=_log_sink(logger),
    )


def validate_search_id(search_id: str) -> str:
    if not _is_text(search_id) or not SEARCH_ID_PATTERN.fullmatch(search_id):
        msg = "search_id must be a non-empty run of ASCII letters and digits."
        raise InvalidArgumentError("search_id", msg)
    return search_id


def validate_idempotency_key(key: str) -> str:
    if not _is_text(key) or IDEMPOTENCY_KEY_PATTERN.fullmatch(key) is None:
        msg = (
            "idempotency_key must be 1 to 255 visible ASCII characters, with no space, "
            "double quote, comma, backslash, CR or LF."
        )
        raise InvalidArgumentError("idempotency_key", msg)
    return key


def validate_terms(terms: str | Sequence[str]) -> tuple[str, ...]:
    raw: object = terms
    if isinstance(raw, str):
        values: tuple[object, ...] = (raw,)
    elif isinstance(raw, Sequence) and not isinstance(raw, bytes | bytearray):
        values = tuple(raw)
    else:
        msg = "terms must be a string or an ordered sequence of strings; a set is rejected."
        raise InvalidArgumentError("terms", msg)
    if not values or any(not isinstance(term, str) for term in values):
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
    for name, value in (("language", language), ("region", region)):
        if value is not None and not _is_encodable(value):
            msg = f"{name} must be a constant or a text code."
            raise InvalidArgumentError(name, msg)
    for name, value in (("fresh", fresh), ("notify_webhooks", notify_webhooks)):
        if value is not None and not isinstance(value, bool):
            msg = f"{name} must be a boolean."
            raise InvalidArgumentError(name, msg)


def validate_call_overrides(
    request_timeout: object,
    max_retries: object,
    max_retry_wait: object,
) -> tuple[float | None, int | None, float | None]:
    if request_timeout is not None and (
        not _is_number(request_timeout)
        or not math.isfinite(cast("float", request_timeout))
        or cast("float", request_timeout) <= 0
    ):
        msg = "request_timeout must be a finite number of seconds, greater than zero."
        raise InvalidArgumentError("request_timeout", msg)
    if max_retries is not None and (not _is_integer(max_retries) or cast("int", max_retries) < 0):
        msg = "max_retries must be a non-negative integer."
        raise InvalidArgumentError("max_retries", msg)
    if max_retry_wait is not None and (
        not _is_number(max_retry_wait)
        or not math.isfinite(cast("float", max_retry_wait))
        or cast("float", max_retry_wait) < 0
    ):
        msg = "max_retry_wait must be a finite number of seconds, at least zero."
        raise InvalidArgumentError("max_retry_wait", msg)
    return (
        None if request_timeout is None else float(cast("float", request_timeout)),
        None if max_retries is None else cast("int", max_retries),
        None if max_retry_wait is None else float(cast("float", max_retry_wait)),
    )


def validate_seconds(name: str, value: object, *, optional: bool = False) -> None:
    if value is None and optional:
        return
    if not _is_number(value) or not math.isfinite(cast("float", value)) or cast("float", value) < 0:
        msg = f"{name} must be a finite number of seconds, at least zero."
        raise InvalidArgumentError(name, msg)


def validate_coordinates(coordinates: Coordinates | None) -> Coordinates | None:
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
