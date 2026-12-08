"""The HTTP transport: configuration, requests, retries, deadlines and errors.

This is the only module, apart from the clients that declare ``http_client``, allowed to import
``httpx2``. Every request sets the absolute URL, headers, timeout and ``follow_redirects=False``;
no httpx2 exception escapes the public API (plan sections 2.2, 2.3 and 3).
"""

import datetime as dt
import email.utils
import ipaddress
import json
import math
import platform
import random
import re
import sys
import time
import unicodedata
import urllib.parse
import uuid
import zlib
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field
from typing import Final, NoReturn, cast, final

import httpx2

from alsoasked._call import (
    _Call,  # pyright: ignore[reportPrivateUsage]
    _Deadline,  # pyright: ignore[reportPrivateUsage]
    _SearchState,  # pyright: ignore[reportPrivateUsage]
)
from alsoasked._codec import DecodeError, decode_field_errors
from alsoasked._defaults import (
    BODY_EXCERPT_LIMIT,
    BODY_INACTIVITY_LIMIT,
    IDEMPOTENCY_KEY_RETENTION,
    POLL_GAPS,
    POLL_INTERVAL,
    SERVER_SYNCHRONOUS_WAIT,
    START_SEARCH_CONFLICT_BUDGET,
    defaults_dump,
)
from alsoasked._engine import Effect, Engine, Send, Sent, Sleep, Slept
from alsoasked._enums import Environment
from alsoasked._errors import (
    APIError,
    AuthenticationError,
    BadRequestError,
    ConfigurationError,
    IdempotencyKeyMismatchError,
    InsufficientCreditsError,
    InsufficientPlanError,
    InvalidArgumentError,
    MethodNotAllowedError,
    NotFoundError,
    RateLimitError,
    SearchOutcomeUnknownError,
    ServerError,
    UnexpectedResponseError,
    UnknownEndpointError,
    ValidationError,
)
from alsoasked._messages import body_excerpt, request_suffix, rfc3339
from alsoasked._models import Coordinates, RateLimit, ResponseMeta
from alsoasked._version import __version__

__all__ = [
    "ASYNC_FIRST_MARGIN",
    "POLL_GAPS",
    "POLL_INTERVAL",
    "SERVER_SYNCHRONOUS_WAIT",
    "START_SEARCH_CONFLICT_BUDGET",
    "ClientConfig",
    "Response",
    "Transport",
    "validate_api_key",
    "validate_search_id",
]

LIVE_BASE_URL: Final[str] = "https://alsoaskedapi.com/v1.1"
SANDBOX_BASE_URL: Final[str] = "https://sandbox.alsoaskedapi.com/v1.1"
USER_AGENT_PRODUCT: Final[str] = "also-asked-python"
# Local request building and mock transports take some time; only a server that keeps sending
# headers beyond the limit counts as late.
LOCAL_OVERHEAD_GRACE: Final[float] = 0.05
MAX_BODY_EXCERPT: Final[int] = BODY_EXCERPT_LIMIT
ASYNC_FIRST_MARGIN: Final[float] = 10.0
IDEMPOTENCY_KEY_PATTERN: Final[re.Pattern[str]] = re.compile(
    r"^[\x21\x23-\x2B\x2D-\x5B\x5D-\x7E]{1,255}$"
)
SEARCH_ID_PATTERN: Final[re.Pattern[str]] = re.compile(r"^[A-Za-z0-9]+$")


@final
class _Clock:
    """The process clock, replaceable only through the SDK's internal test seam."""

    def __init__(self) -> None:
        self.now: Callable[[], float] = time.time
        self.monotonic: Callable[[], float] = time.monotonic
        self.sleep: Callable[[float], None] = time.sleep


@dataclass(frozen=True, slots=True)
class ClientConfig:
    """Validated, immutable client configuration.

    Attributes:
        api_key: The api key.
        environment: The environment.
        base_url: The base url.
        request_timeout: The request timeout.
        max_retries: The max retries.
        max_retry_wait: The max retry wait.
        user_agent_suffix: The user agent suffix.
        user_agent: The user agent.
        clock: The clock.
    """

    api_key: str = field(repr=False)
    environment: Environment | None
    base_url: str
    request_timeout: float | None
    max_retries: int
    max_retry_wait: float
    user_agent_suffix: str | None
    user_agent: str
    clock: _Clock = field(default_factory=_Clock, compare=False)


@dataclass(slots=True)
class Response:
    """One HTTP response, already read, with the data the SDK needs.

    Attributes:
        status: The status.
        headers: The headers.
        body: The body.
        request_method: The request method.
        request_path: The request path.
        arrived_at: The arrived at.
        request_ids: The request ids.
        ray_ids: The ray ids.
        attempts: The attempts.
    """

    status: int
    headers: list[tuple[str, str]]
    body: bytes
    request_method: str = ""
    request_path: str = ""
    arrived_at: float = 0.0
    request_ids: tuple[str, ...] = ()
    ray_ids: tuple[str, ...] = ()
    attempts: int = 0

    def header(self, name: str) -> str | None:
        """Return the first header value, case-insensitively.

        Args:
            name: The name.

        Returns:
            The result.
        """
        lower = name.lower()
        for key, value in self.headers:
            if key.lower() == lower:
                return value
        return None

    def has_header(self, name: str) -> bool:
        """Return whether the header is present.

        Args:
            name: The name.

        Returns:
            The result.
        """
        lower = name.lower()
        return any(key.lower() == lower for key, _ in self.headers)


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
        api_key: The api key.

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
        base_url: The base url.

    Returns:
        The result.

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
    if port is not None and not 1 <= port <= 65535:  # pragma: no cover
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


def make_config(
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
        api_key: The api key.
        environment: The environment.
        base_url: The base url.
        request_timeout: The request timeout.
        max_retries: The max retries.
        max_retry_wait: The max retry wait.
        user_agent_suffix: The user agent suffix.

    Returns:
        The result.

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
        search_id: The search id.

    Returns:
        The result.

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
        key: The key.

    Returns:
        The result.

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
        terms: The terms.

    Returns:
        The result.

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
        coordinates: The coordinates.

    Returns:
        The result.

    Raises:
        InvalidArgumentError: When the operation raises ``InvalidArgumentError``.
    """
    if coordinates is None:
        return None
    if not (math.isfinite(coordinates.latitude) and math.isfinite(coordinates.longitude)):
        msg = "coordinates must hold two finite numbers."
        raise InvalidArgumentError("coordinates", msg)
    return coordinates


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


def parse_retry_after(response: Response, *, now: float) -> float | None:
    """Parse Retry-After as seconds or an HTTP date relative to the response Date.

    Args:
        response: The response.
        now: The now.

    Returns:
        The result.
    """
    value = response.header("Retry-After")
    if value is None:
        return None
    if re.fullmatch(r"[0-9]+", value):
        return float(int(value))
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
        response: The response.
        idempotency_key: The idempotency key.
        replayed: The replayed.

    Returns:
        The result.
    """
    request_id = response.header("X-Request-Id")
    ray_id = response.header("CF-Ray")
    credits_text = response.header("X-AlsoAsked-Credits")
    credits = (
        int(credits_text)
        if credits_text is not None and re.fullmatch(r"-?[0-9]+", credits_text)
        else None
    )
    limit_text = response.header("X-RateLimit-Limit")
    remaining_text = response.header("X-RateLimit-Remaining")
    reset_text = response.header("X-RateLimit-Reset")
    rate_limit: RateLimit | None = None
    if (
        limit_text is not None
        and remaining_text is not None
        and reset_text is not None
        and re.fullmatch(r"[0-9]+", limit_text)
        and re.fullmatch(r"[0-9]+", remaining_text)
        and re.fullmatch(r"[0-9]+", reset_text)
    ):
        rate_limit = RateLimit(
            limit=int(limit_text),
            remaining=int(remaining_text),
            reset_at=dt.datetime.fromtimestamp(int(reset_text), tz=dt.UTC),
        )
    return ResponseMeta(
        request_id=request_id,
        ray_id=ray_id,
        credits=credits,
        rate_limit=rate_limit,
        idempotency_key=idempotency_key,
        replayed=replayed,
    )


@final
class Transport:
    """Shared request execution for the sync and async clients."""

    def __init__(
        self,
        config: ClientConfig,
        *,
        clock: _Clock | None = None,
        randomness: Callable[[], float] | None = None,
        key_factory: Callable[[], str] | None = None,
        body_inactivity_limit: float = BODY_INACTIVITY_LIMIT,
        async_sleep: Callable[[float], Awaitable[None]] | None = None,
    ) -> None:
        """Create a transport with internal seams used by conformance tests.

        Args:
            config: The config.
            clock: The clock.
            randomness: The randomness.
            key_factory: The key factory.
            body_inactivity_limit: The body inactivity limit.
            async_sleep: The async sleep.
        """
        self.config: ClientConfig = config
        self.clock: _Clock = clock or config.clock
        self.random: Callable[[], float] = randomness or random.random
        self.key_factory: Callable[[], str] = key_factory or (lambda: str(uuid.uuid4()))
        self.body_inactivity_limit: float = body_inactivity_limit
        self._async_sleep_seam: Callable[[float], Awaitable[None]] | None = async_sleep

    # -- construction helpers -------------------------------------------------

    def new_idempotency_key(self) -> str:
        """Return a fresh UUID v4, validating the internal key seam.

        Returns:
            The result.
        """
        return validate_idempotency_key(self.key_factory())

    def next_key_for_call(self) -> str:
        """Return a generated key for a call that didn't supply one.

        Returns:
            The result.
        """
        return self.new_idempotency_key()

    def defaults_dump(self) -> dict[str, object]:
        """Return the defaults the conformance construction check reads.

        Returns:
            The defaults keyed by their contract names.
        """
        return defaults_dump()

    # -- request primitives ---------------------------------------------------

    def _url(self, path: str) -> str:
        return self.config.base_url + path

    def _headers(self, *, post: bool, idempotency_key: str | None = None) -> dict[str, str]:
        headers = {
            "Accept": "application/json",
            "User-Agent": self.config.user_agent,
            "X-Api-Key": self.config.api_key,
        }
        if post:
            headers["Content-Type"] = "application/json"
            if idempotency_key is not None:
                headers["Idempotency-Key"] = idempotency_key
        return headers

    def _sleep(self, seconds: float) -> None:
        if seconds > 0:
            self.clock.sleep(seconds)

    def _decode_response(self, response: Response, *, idempotency_key: str | None) -> ResponseMeta:
        return response_meta(
            response,
            idempotency_key=idempotency_key,
            replayed=response.header("Idempotent-Replayed") == "true",
        )

    def _body_json(self, response: Response) -> object:
        if not response.body:
            msg = "empty body"
            raise DecodeError(msg)
        return cast("object", json.loads(response.body.decode("utf-8")))

    def _body_excerpt(self, body: bytes) -> str:
        return body_excerpt(body)

    def _content_type(self, response: Response) -> str | None:
        return response.header("Content-Type")

    def _typed_body(self, response: Response) -> tuple[str | None, dict[str, object] | None]:
        try:
            body = self._body_json(response)
        except (DecodeError, UnicodeDecodeError, json.JSONDecodeError):
            return None, None
        if not isinstance(body, dict):
            return None, None
        typed = cast("dict[str, object]", body)
        status = typed.get("status")
        return (status if isinstance(status, str) else None), typed

    def _raise_response_error(
        self,
        response: Response,
        *,
        method: str,
        path: str,
        attempts: int,
        request_ids: Sequence[str],
        ray_ids: Sequence[str],
        idempotency_key: str | None,
        search_state: _SearchState | None = None,
        search_id: str | None = None,
    ) -> NoReturn:
        """Classify a response and raise the contract's error, with the message suffix.

        Args:
            response: The response.
            method: The method.
            path: The path.
            attempts: The attempts.
            request_ids: The request ids.
            ray_ids: The ray ids.
            idempotency_key: The idempotency key.
            search_state: The search state.
            search_id: The search id.

        Raises:
            error: When the operation raises ``error``.
        """
        body_type, body = self._typed_body(response)
        status = response.status
        if 300 <= status < 400:
            self._raise_unexpected(
                response,
                method=method,
                path=path,
                attempts=attempts,
                request_ids=request_ids,
                ray_ids=ray_ids,
                idempotency_key=idempotency_key,
                search_state=search_state,
            )
        retry_after = parse_retry_after(response, now=self.clock.now())
        meta = self._decode_response(response, idempotency_key=idempotency_key)
        if meta.ray_id is None and body is not None and isinstance(body.get("ray_id"), str):
            meta = ResponseMeta(
                request_id=meta.request_id,
                ray_id=cast("str", body["ray_id"]),
                credits=meta.credits,
                rate_limit=meta.rate_limit,
                idempotency_key=meta.idempotency_key,
                replayed=meta.replayed,
            )
            if not ray_ids:
                ray_ids = [*ray_ids, cast("str", body["ray_id"])]
        retryable = status >= 500 and status not in {525, 526}
        cls: type[APIError]
        extra: dict[str, object] = {}
        typed_message: str | None = None
        if body_type is not None:
            raw_message = body.get("message") if body is not None else None
            typed_message = raw_message if isinstance(raw_message, str) else None
            mapping: dict[str, type[APIError]] = {
                "missing_api_key": AuthenticationError,
                "api_access_disabled": AuthenticationError,
                "invalid_api_key": AuthenticationError,
                "insufficient_plan": InsufficientPlanError,
                "insufficient_credits": InsufficientCreditsError,
                "invalid_body": BadRequestError,
                "not_found": NotFoundError,
                "unknown_endpoint": UnknownEndpointError,
                "method_not_allowed": MethodNotAllowedError,
                "validation": ValidationError,
                "idempotency_key_mismatch": IdempotencyKeyMismatchError,
                "rate_limit_exceeded": RateLimitError,
                "internal_server": ServerError,
            }
            cls = mapping.get(body_type, APIError)
            if cls is APIError:
                # Unknown type: keep the 5xx retryability computed above.
                pass
            elif body_type == "method_not_allowed":
                extra["allow"] = response.header("Allow")
            if body_type in {"validation", "idempotency_key_mismatch"}:
                extra["field_errors"] = decode_field_errors(body.get("errors") if body else None)
            if body_type == "rate_limit_exceeded" or body_type == "internal_server":
                retryable = True
            elif cls is not APIError:
                retryable = False
        elif status == 429:
            cls = RateLimitError
            retryable = True
        else:
            cls = APIError
        message = typed_message or self._untyped_message(response, body, retry_after)
        if cls is UnknownEndpointError:
            message += " Check that the base URL includes the API version, for example https://alsoaskedapi.com/v1.1."
        elif cls is RateLimitError:
            if retry_after is None:
                message += " The response had no Retry-After; wait before retrying."
            else:
                message += f" Retry after {math.ceil(retry_after)} seconds."
        message += request_suffix(
            request_ids,
            ray_ids,
            method=method,
            path=path,
            last_response_at=response.arrived_at,
            last_attempt_at=None,
        )
        if search_state is not None:
            search_state.last_meta = meta
            search_state.last_request_ids = tuple(request_ids)
            search_state.last_ray_ids = tuple(ray_ids)
        error = cls(
            message,
            status_code=status,
            type=body_type,
            request_ids=tuple(request_ids),
            ray_ids=tuple(ray_ids),
            attempts=attempts,
            idempotency_key=idempotency_key,
            content_type=None if body_type is not None else self._content_type(response),
            body_excerpt=None if body_type is not None else self._body_excerpt(response.body),
            retryable=retryable,
            retry_after=retry_after,
            request_id=meta.request_id,
            ray_id=meta.ray_id,
            credits=meta.credits,
            rate_limit=meta.rate_limit,
            search_id=search_id or (search_state.search_id if search_state else None),
            cause=None,
            extra=extra,
        )
        if search_state is not None and search_state.ambiguous and idempotency_key is not None:
            # Only typed invalid_body / insufficient_credits / validation prove no search exists.
            if body_type not in {
                "invalid_body",
                "insufficient_credits",
                "validation",
                "idempotency_key_mismatch",
            }:
                self._raise_outcome_unknown(
                    search_state,
                    error,
                    method=method,
                    path=path,
                    request_ids=request_ids,
                    ray_ids=ray_ids,
                    response=response,
                    attempts=attempts,
                )
        raise error

    def _untyped_message(
        self, response: Response, body: dict[str, object] | None, retry_after: float | None
    ) -> str:
        status = response.status
        content_type = self._content_type(response)
        if body is not None:
            if isinstance(body.get("status"), int):
                code = body.get("error_code", "unknown")
                ray = response.header("CF-Ray") or body.get("ray_id") or "unknown"
                if status == 429 and retry_after is not None:
                    return (
                        f"Cloudflare returned error {code} ({status}). Ray ID {ray}. "
                        f"Retry after {math.ceil(retry_after)} seconds."
                    )
                return f"Cloudflare returned error {code} ({status}). Ray ID {ray}."
            message = body.get("message")
            if isinstance(message, str):
                return message
        if status in {404, 405}:
            return (
                f"The AlsoAsked API didn't send this {status} response. "
                "Check the base URL and the HTTP method."
            )
        if status == 403:
            return (
                "The request was blocked before it reached the AlsoAsked API "
                f"({status}, {content_type})."
            )
        if content_type is None:
            return f"The AlsoAsked API returned {status} with an empty body."
        return f"The AlsoAsked API returned {status} with a {content_type} body."

    def _raise_unexpected(
        self,
        response: Response,
        *,
        method: str,
        path: str,
        attempts: int,
        request_ids: Sequence[str],
        ray_ids: Sequence[str],
        idempotency_key: str | None,
        search_state: _SearchState | None = None,
        cause: BaseException | None = None,
    ) -> NoReturn:
        meta = self._decode_response(response, idempotency_key=idempotency_key)
        retry_after = parse_retry_after(response, now=self.clock.now())
        if 300 <= response.status < 400:
            message = (
                f"The API redirected to {response.header('Location')}; "
                "redirects are never followed."
            )
        else:
            message = (
                f"The AlsoAsked API returned HTTP {response.status} with a body "
                "that doesn't decode."
            )
            if search_state is not None and search_state.ambiguous:
                message = (
                    f"POST /search returned {response.status} with a body that doesn't decode, "
                    "after an attempt whose outcome was unknown. The search may have been created "
                    "and charged. To get it without paying twice, call "
                    f'perform_search(terms, idempotency_key="{search_state.idempotency_key}") '
                    "again within 24 hours of the first attempt, with the same terms in the same "
                    "order and the same options."
                )
        message += request_suffix(
            request_ids,
            ray_ids,
            method=method,
            path=path,
            last_response_at=response.arrived_at,
            last_attempt_at=None,
        )
        raise UnexpectedResponseError(
            message,
            status_code=response.status,
            request_ids=tuple(request_ids),
            ray_ids=tuple(ray_ids),
            attempts=attempts,
            idempotency_key=idempotency_key,
            content_type=self._content_type(response),
            body_excerpt=self._body_excerpt(response.body),
            location=response.header("Location"),
            request_id=meta.request_id,
            ray_id=meta.ray_id,
            credits=meta.credits,
            rate_limit=meta.rate_limit,
            retry_after=retry_after,
            search_id=search_state.search_id if search_state else None,
            cause=cause,
        )

    def _raise_outcome_unknown(
        self,
        state: _SearchState,
        last_error: BaseException,
        *,
        method: str,
        path: str,
        request_ids: Sequence[str],
        ray_ids: Sequence[str],
        response: Response | None,
        attempts: int | None = None,
    ) -> NoReturn:
        retry_before = state.first_sent_at + dt.timedelta(seconds=IDEMPOTENCY_KEY_RETENTION)
        conflict = state.conflict_seen or (
            isinstance(last_error, APIError) and last_error.status_code == 409
        )
        attempt_count = attempts if attempts is not None else max(1, len(request_ids))
        message = (
            f"No usable response from POST /search after {attempt_count} attempts"
            + (
                ": another request is still using the idempotency key. The search may have been "  # pyright: ignore[reportImplicitStringConcatenation]
                "created and charged. The key becomes usable again within 6 minutes."
                if conflict
                else ". The search may have been created and charged."
            )
            + " To get the search without paying twice, call "
            + f'perform_search(terms, idempotency_key="{state.idempotency_key}") again before '
            + f"{rfc3339(retry_before)}, with the same terms in the same order and the same "
            + "options."
        )
        message += request_suffix(
            request_ids,
            ray_ids,
            method=method,
            path=path,
            last_response_at=response.arrived_at if response is not None else None,
            last_attempt_at=state.first_sent_at.timestamp() if response is None else None,
        )
        meta = (
            self._decode_response(response, idempotency_key=state.idempotency_key)
            if response is not None
            else None
        )
        raise SearchOutcomeUnknownError(
            message,
            idempotency_key=state.idempotency_key or "",
            search_inputs=state.search_inputs,
            first_sent_at=state.first_sent_at,
            retry_before=retry_before,
            attempts=attempt_count,
            request_ids=tuple(request_ids),
            ray_ids=tuple(ray_ids),
            cause=last_error,
            request_id=meta.request_id if meta else None,
            ray_id=meta.ray_id if meta else None,
            credits=meta.credits if meta else None,
            rate_limit=meta.rate_limit if meta else None,
            retry_after=parse_retry_after(response, now=self.clock.now()) if response else None,
            search_id=state.search_id,
        )

    # -- request loops --------------------------------------------------------

    def _attempt_headers(self, limit: float) -> httpx2.Timeout:
        """Build an httpx2 timeout: the read limit applies through response headers.

        Args:
            limit: The limit.

        Returns:
            The result.
        """
        effective = max(0.001, limit)
        return httpx2.Timeout(
            effective, connect=effective, read=effective, write=effective, pool=effective
        )

    # -- request loops --------------------------------------------------------

    def _call_from_options(
        self,
        method: str,
        path: str,
        *,
        body: dict[str, object] | None,
        idempotency_key: str | None,
        request_timeout: float | None,
        deadline: _Deadline | None,
        max_retries: int | None,
        search_state: _SearchState | None,
        search_id: str | None,
        is_post: bool,
        async_state: dict[str, bool] | None,
        async_decider: Callable[[float], bool] | None,
        poll: bool,
        conflict_deadline: _Deadline | None,
        delete_search_id: str | None,
        wait_deadline: _Deadline | None,
    ) -> _Call:
        return _Call(
            method=method,
            path=path,
            is_post=is_post,
            poll=poll,
            body=body,
            idempotency_key=idempotency_key,
            request_timeout=30.0 if request_timeout is None else request_timeout,
            timeout_is_default=self.config.request_timeout is None,
            max_retries=self.config.max_retries if max_retries is None else max_retries,
            max_retry_wait=self.config.max_retry_wait,
            search_state=search_state,
            search_id=search_id,
            async_state=async_state,
            async_decider=async_decider,
            conflict_deadline=conflict_deadline,
            wait_deadline=wait_deadline,
            deadline=deadline,
            delete_search_id=delete_search_id,
        )

    def _engine_for(self, call: _Call) -> Engine:
        return Engine(
            call,
            now=self.clock.now,
            monotonic=self.clock.monotonic,
            draw=self.random,
            typed_status=lambda response: self._typed_body(cast("Response", response))[0],
            retry_after=lambda response: parse_retry_after(
                cast("Response", response), now=self.clock.now()
            ),
            meta=lambda response, key: self._decode_response(
                cast("Response", response), idempotency_key=key
            ),
            raise_response_error=lambda response: self._raise_response_error(
                cast("Response", response),
                method=call.method,
                path=call.path,
                attempts=call.attempt_number,
                request_ids=call.request_ids,
                ray_ids=call.ray_ids,
                idempotency_key=call.idempotency_key,
                search_state=call.search_state,
                search_id=call.search_id,
            ),
            raise_unexpected=lambda response, cause: self._raise_unexpected(
                cast("Response", response),
                method=call.method,
                path=call.path,
                attempts=call.attempt_number,
                request_ids=call.request_ids,
                ray_ids=call.ray_ids,
                idempotency_key=call.idempotency_key,
                search_state=call.search_state,
                cause=cause,
            ),
        )

    def request_sync(
        self,
        client: httpx2.Client,
        method: str,
        path: str,
        *,
        body: dict[str, object] | None = None,
        idempotency_key: str | None = None,
        request_timeout: float | None,
        deadline: _Deadline | None,
        max_retries: int | None = None,
        search_state: _SearchState | None = None,
        search_id: str | None = None,
        is_post: bool = False,
        async_state: dict[str, bool] | None = None,
        async_decider: Callable[[float], bool] | None = None,
        poll: bool = False,
        conflict_deadline: _Deadline | None = None,
        delete_search_id: str | None = None,
        wait_deadline: _Deadline | None = None,
    ) -> tuple[Response, ResponseMeta]:
        """Send one logical request with the contract's retry policy.

        Args:
            client: The httpx2 client.
            method: The HTTP method.
            path: The request path.
            body: The JSON body.
            idempotency_key: The idempotency key.
            request_timeout: The per-attempt bound to headers; ``None`` uses 30 s.
            deadline: The overall call bound.
            max_retries: Overrides the configured retry budget.
            search_state: The search call's state.
            search_id: The search being waited on.
            is_post: Whether this is POST /search.
            async_state: The mutable async-mode flag.
            async_decider: Decides whether a retry sends ``async``.
            poll: Whether this is a wait-for-search poll.
            conflict_deadline: The 409 budget bound.
            delete_search_id: The search a DELETE targets.
            wait_deadline: The wait-timeout bound.

        Returns:
            The successful response and its metadata.
        """
        call = self._call_from_options(
            method,
            path,
            body=body,
            idempotency_key=idempotency_key,
            request_timeout=request_timeout,
            deadline=deadline,
            max_retries=max_retries,
            search_state=search_state,
            search_id=search_id,
            is_post=is_post,
            async_state=async_state,
            async_decider=async_decider,
            poll=poll,
            conflict_deadline=conflict_deadline,
            delete_search_id=delete_search_id,
            wait_deadline=wait_deadline,
        )
        drive = self._engine_for(call).run()
        effect: Effect = next(drive)
        while True:
            cause: Sent | Slept
            if isinstance(effect, Sleep):
                self._sleep(effect.seconds)
                cause = Slept()
            else:
                cause = self._send_sync(client, call, effect)
            try:
                effect = drive.send(cause)
            except StopIteration as stop:
                return cast("tuple[Response, ResponseMeta]", stop.value)

    def _send_sync(self, client: httpx2.Client, call: _Call, effect: Send) -> Sent:
        """Perform one ``Send`` effect with a sync httpx2 client.

        Args:
            client: The httpx2 client.
            call: The call state.
            effect: The send effect.

        Returns:
            The attempt's result.

        Raises:
            httpx2.ReadTimeout: If the response headers arrive after the request timeout.
        """  # noqa: DOC503 - re-raised into the transport error boundary
        sent_at = self.clock.now()
        started = self.clock.monotonic()
        try:
            http_request = client.build_request(
                call.method,
                self._url(call.path),
                json=effect.body,
                headers=self._headers(post=call.is_post, idempotency_key=call.idempotency_key),
                timeout=self._attempt_headers(effect.timeout),
            )
            raw = client.send(http_request, stream=True, follow_redirects=False)
            if self.clock.monotonic() - started > effect.timeout + LOCAL_OVERHEAD_GRACE:
                raw.close()
                raise httpx2.ReadTimeout(  # noqa: TRY003, TRY301 - the boundary is here
                    "response headers arrived after the request timeout"
                )
        except httpx2.TimeoutException as exc:
            return Sent(None, timed_out=True, error=exc, sent_at=sent_at)
        except httpx2.HTTPError as exc:
            return Sent(None, timed_out=False, error=exc, sent_at=sent_at)
        except Exception as exc:  # noqa: BLE001 - injected transports may raise their own type
            return Sent(None, timed_out=False, error=exc, sent_at=sent_at)
        try:
            response = self._read_response(
                raw,
                method=call.method,
                path=call.path,
                deadline=call.deadline,
                wait_deadline=call.wait_deadline,
            )
        except _BodyTimeout as exc:
            return Sent(exc.response, timed_out=True, error=exc.cause, sent_at=sent_at)
        except _BodyFailure as exc:
            return Sent(exc.response, timed_out=False, error=exc.cause, sent_at=sent_at)
        response.arrived_at = self.clock.now()
        if self._needs_delete_confirmation(call, response):
            confirmed = self._confirm_deleted_sync(
                client,
                call.delete_search_id or "",
                request_timeout=effect.timeout,
                deadline=call.deadline,
            )
            return Sent(
                response, timed_out=False, error=None, sent_at=sent_at, confirmed_deleted=confirmed
            )
        return Sent(response, timed_out=False, error=None, sent_at=sent_at)

    async def request_async(
        self,
        client: httpx2.AsyncClient,
        method: str,
        path: str,
        *,
        body: dict[str, object] | None = None,
        idempotency_key: str | None = None,
        request_timeout: float | None,
        max_retries: int | None = None,
        search_state: _SearchState | None = None,
        search_id: str | None = None,
        is_post: bool = False,
        async_state: dict[str, bool] | None = None,
        async_decider: Callable[[float], bool] | None = None,
        poll: bool = False,
        conflict_deadline: _Deadline | None = None,
        delete_search_id: str | None = None,
        wait_deadline: _Deadline | None = None,
    ) -> tuple[Response, ResponseMeta]:
        """Send one logical request for asyncio; cancellation is native.

        Args:
            client: The httpx2 async client.
            method: The HTTP method.
            path: The request path.
            body: The JSON body.
            idempotency_key: The idempotency key.
            request_timeout: The per-attempt bound to headers; ``None`` uses 30 s.
            max_retries: Overrides the configured retry budget.
            search_state: The search call's state.
            search_id: The search being waited on.
            is_post: Whether this is POST /search.
            async_state: The mutable async-mode flag.
            async_decider: Decides whether a retry sends ``async``.
            poll: Whether this is a wait-for-search poll.
            conflict_deadline: The 409 budget bound.
            delete_search_id: The search a DELETE targets.
            wait_deadline: The wait-timeout bound.

        Returns:
            The successful response and its metadata.
        """
        call = self._call_from_options(
            method,
            path,
            body=body,
            idempotency_key=idempotency_key,
            request_timeout=request_timeout,
            deadline=None,
            max_retries=max_retries,
            search_state=search_state,
            search_id=search_id,
            is_post=is_post,
            async_state=async_state,
            async_decider=async_decider,
            poll=poll,
            conflict_deadline=conflict_deadline,
            delete_search_id=delete_search_id,
            wait_deadline=wait_deadline,
        )
        drive = self._engine_for(call).run()
        effect: Effect = next(drive)
        while True:
            cause: Sent | Slept
            if isinstance(effect, Sleep):
                await self._async_sleep(effect.seconds)
                cause = Slept()
            else:
                cause = await self._send_async(client, call, effect)
            try:
                effect = drive.send(cause)
            except StopIteration as stop:
                return cast("tuple[Response, ResponseMeta]", stop.value)

    async def _send_async(self, client: httpx2.AsyncClient, call: _Call, effect: Send) -> Sent:
        """Perform one ``Send`` effect with an async httpx2 client.

        Args:
            client: The httpx2 async client.
            call: The call state.
            effect: The send effect.

        Returns:
            The attempt's result.

        Raises:
            httpx2.ReadTimeout: If the response headers arrive after the request timeout.
        """  # noqa: DOC503 - re-raised into the transport error boundary
        sent_at = self.clock.now()
        started = self.clock.monotonic()
        try:
            http_request = client.build_request(
                call.method,
                self._url(call.path),
                json=effect.body,
                headers=self._headers(post=call.is_post, idempotency_key=call.idempotency_key),
                timeout=self._attempt_headers(effect.timeout),
            )
            raw = await client.send(http_request, stream=True, follow_redirects=False)
            if self.clock.monotonic() - started > effect.timeout + LOCAL_OVERHEAD_GRACE:
                await raw.aclose()
                raise httpx2.ReadTimeout(  # noqa: TRY003, TRY301 - the boundary is here
                    "response headers arrived after the request timeout"
                )
        except httpx2.TimeoutException as exc:
            return Sent(None, timed_out=True, error=exc, sent_at=sent_at)
        except httpx2.HTTPError as exc:
            return Sent(None, timed_out=False, error=exc, sent_at=sent_at)
        except Exception as exc:  # noqa: BLE001 - injected transports may raise their own type
            return Sent(None, timed_out=False, error=exc, sent_at=sent_at)
        try:
            response = await self._read_response_async(
                raw,
                method=call.method,
                path=call.path,
                wait_deadline=call.wait_deadline,
            )
        except _BodyTimeout as exc:
            return Sent(exc.response, timed_out=True, error=exc.cause, sent_at=sent_at)
        except _BodyFailure as exc:
            return Sent(exc.response, timed_out=False, error=exc.cause, sent_at=sent_at)
        response.arrived_at = self.clock.now()
        if self._needs_delete_confirmation(call, response):
            confirmed = await self._confirm_deleted_async(
                client,
                call.delete_search_id or "",
                request_timeout=effect.timeout,
            )
            return Sent(
                response, timed_out=False, error=None, sent_at=sent_at, confirmed_deleted=confirmed
            )
        return Sent(response, timed_out=False, error=None, sent_at=sent_at)

    def _needs_delete_confirmation(self, call: _Call, response: Response) -> bool:
        return (
            call.method == "DELETE"
            and response.status == 404
            and call.attempt_number > 1
            and call.last_failure_retryable
            and call.delete_search_id is not None
            and self._typed_body(response)[0] == "not_found"
        )

    async def _async_sleep(self, seconds: float) -> None:
        if self._async_sleep_seam is not None:
            await self._async_sleep_seam(seconds)
            return
        import asyncio

        if seconds > 0:
            await asyncio.sleep(seconds)

    def _read_response(
        self,
        raw: httpx2.Response,
        *,
        method: str,
        path: str,
        deadline: _Deadline | None = None,
        wait_deadline: _Deadline | None = None,
    ) -> Response:
        self._apply_body_timeout(raw, deadline=deadline, wait_deadline=wait_deadline)
        try:
            body = self._read_body_bytes(raw, deadline=deadline, wait_deadline=wait_deadline)
        except httpx2.TimeoutException as exc:
            raise _BodyTimeout(self._response_from_raw(raw, b"", method, path), exc) from exc
        except httpx2.DecodingError as exc:
            raise _BodyFailure(self._response_from_raw(raw, b"", method, path), exc) from exc
        except httpx2.HTTPError as exc:
            raise _BodyFailure(self._response_from_raw(raw, b"", method, path), exc) from exc
        return self._response_from_raw(raw, body, method, path)

    async def _read_response_async(
        self,
        raw: httpx2.Response,
        *,
        method: str,
        path: str,
        wait_deadline: _Deadline | None = None,
    ) -> Response:
        self._apply_body_timeout(raw, deadline=None, wait_deadline=wait_deadline)
        try:
            body = await self._read_body_bytes_async(raw, wait_deadline=wait_deadline)
        except httpx2.TimeoutException as exc:
            raise _BodyTimeout(self._response_from_raw(raw, b"", method, path), exc) from exc
        except httpx2.DecodingError as exc:
            raise _BodyFailure(self._response_from_raw(raw, b"", method, path), exc) from exc
        except httpx2.HTTPError as exc:
            raise _BodyFailure(self._response_from_raw(raw, b"", method, path), exc) from exc
        return self._response_from_raw(raw, body, method, path)

    @staticmethod
    def _read_body_bytes(
        raw: httpx2.Response,
        *,
        deadline: _Deadline | None = None,
        wait_deadline: _Deadline | None = None,
    ) -> bytes:
        """Read a response body, checking compressed framing for completeness.

        Args:
            raw: The raw.
            deadline: The call's overall bound.
            wait_deadline: The wait-timeout bound.

        Returns:
            The result.

        Raises:
            httpx2.DecodingError: When the gzip stream has no end-of-stream marker.
        """
        if raw.is_stream_consumed:
            # Mock and in-memory transports hand back an already-decoded response.
            return raw.read()
        encoding = raw.headers.get("Content-Encoding", "").lower()
        if encoding not in {"", "identity", "gzip", "x-gzip"}:
            # The HTTP stack decodes br, zstd and combined encodings; reading raw would hand
            # compressed bytes to the JSON decoder.
            chunks: list[bytes] = []
            for chunk in raw.iter_bytes():
                Transport._check_body_bounds(deadline, wait_deadline)
                chunks.append(chunk)
            return b"".join(chunks)
        chunks = []
        for chunk in raw.iter_raw():
            Transport._check_body_bounds(deadline, wait_deadline)
            chunks.append(chunk)
        if encoding in {"", "identity"}:
            return b"".join(chunks)
        compressed = b"".join(chunks)
        decompressor = zlib.decompressobj(zlib.MAX_WBITS | 16)
        try:
            body = decompressor.decompress(compressed) + decompressor.flush()
        except zlib.error as exc:
            msg = "the gzip body is corrupt"
            raise httpx2.DecodingError(msg) from exc
        if not decompressor.eof:
            msg = "gzip stream ended before its end-of-stream marker"
            raise httpx2.DecodingError(msg)
        return body

    @staticmethod
    async def _read_body_bytes_async(
        raw: httpx2.Response, *, wait_deadline: _Deadline | None = None
    ) -> bytes:
        """Async form of ``_read_body_bytes``.

        Args:
            raw: The raw.
            wait_deadline: The wait-timeout bound.

        Returns:
            The result.

        Raises:
            httpx2.DecodingError: When the gzip stream has no end-of-stream marker.
        """
        if raw.is_stream_consumed:
            return await raw.aread()
        encoding = raw.headers.get("Content-Encoding", "").lower()
        if encoding not in {"", "identity", "gzip", "x-gzip"}:
            chunks: list[bytes] = []
            async for chunk in raw.aiter_bytes():
                Transport._check_body_bounds(None, wait_deadline)
                chunks.append(chunk)
            return b"".join(chunks)
        chunks = []
        async for chunk in raw.aiter_raw():
            Transport._check_body_bounds(None, wait_deadline)
            chunks.append(chunk)
        if encoding in {"", "identity"}:
            return b"".join(chunks)
        compressed = b"".join(chunks)
        decompressor = zlib.decompressobj(zlib.MAX_WBITS | 16)
        try:
            body = decompressor.decompress(compressed) + decompressor.flush()
        except zlib.error as exc:
            msg = "the gzip body is corrupt"
            raise httpx2.DecodingError(msg) from exc
        if not decompressor.eof:
            msg = "gzip stream ended before its end-of-stream marker"
            raise httpx2.DecodingError(msg)
        return body

    @staticmethod
    def _check_body_bounds(deadline: _Deadline | None, wait_deadline: _Deadline | None) -> None:
        """Raise a timeout when an overall bound passes during a body read.

        Args:
            deadline: The call's overall bound.
            wait_deadline: The wait-timeout bound.

        Raises:
            httpx2.ReadTimeout: When either bound has passed.
        """
        for bound in (deadline, wait_deadline):
            if bound is not None and bound.expired():
                msg = "the body read passed the call's overall bound"
                raise httpx2.ReadTimeout(msg)

    def _apply_body_timeout(
        self,
        raw: httpx2.Response,
        *,
        deadline: _Deadline | None,
        wait_deadline: _Deadline | None,
    ) -> None:
        """Set the read timeout to the earliest of the inactivity and overall bounds.

        Args:
            raw: The raw response.
            deadline: The call's overall bound.
            wait_deadline: The wait-timeout bound.
        """
        request = getattr(raw, "request", None)
        if request is None:
            return
        extensions = cast("dict[str, object]", request.extensions)
        timeouts = cast("dict[str, object] | None", extensions.get("timeout"))
        if isinstance(timeouts, dict):
            limits = [self.body_inactivity_limit]
            for bound in (deadline, wait_deadline):
                if bound is not None:
                    remaining = bound.remaining()
                    if remaining is not None:
                        limits.append(remaining)
            timeouts["read"] = max(0.001, min(limits))

    def _response_from_raw(
        self, raw: httpx2.Response, body: bytes, method: str, path: str
    ) -> Response:
        return Response(
            status=raw.status_code,
            headers=[
                (key.decode("latin-1"), value.decode("latin-1")) for key, value in raw.headers.raw
            ],
            body=body,
            request_method=method,
            request_path=path,
            arrived_at=self.clock.now(),
        )

    def _confirm_deleted_sync(
        self,
        client: httpx2.Client,
        search_id: str,
        *,
        request_timeout: float,
        deadline: _Deadline | None,
    ) -> bool:
        """After a retried DELETE's typed not_found, confirm deletion with one GET.

        Args:
            client: The client.
            search_id: The search id.
            request_timeout: The request timeout.
            deadline: The deadline.

        Returns:
            The result.
        """
        try:
            response, _ = self.request_sync(
                client,
                "GET",
                f"/search/{search_id}",
                request_timeout=request_timeout,
                deadline=deadline,
                max_retries=0,
            )
            wire = self._body_json(response)
            if not isinstance(wire, dict):
                return False
            typed = cast("dict[str, object]", wire)
            return typed.get("deleted") is True
        except Exception:  # noqa: BLE001 - the caller raises the DELETE's not_found instead
            return False

    async def _confirm_deleted_async(
        self,
        client: httpx2.AsyncClient,
        search_id: str,
        *,
        request_timeout: float,
    ) -> bool:
        """Async form of ``_confirm_deleted_sync``.

        Args:
            client: The client.
            search_id: The search id.
            request_timeout: The request timeout.

        Returns:
            The result.
        """
        try:
            response, _ = await self.request_async(
                client,
                "GET",
                f"/search/{search_id}",
                request_timeout=request_timeout,
                max_retries=0,
            )
            wire = self._body_json(response)
            if not isinstance(wire, dict):
                return False
            typed = cast("dict[str, object]", wire)
            return typed.get("deleted") is True
        except Exception:  # noqa: BLE001
            return False


@final
class _BodyTimeout(Exception):
    """A body read that crossed the request's time limit."""

    def __init__(self, response: Response, cause: BaseException) -> None:
        """Create a body-timeout marker.

        Args:
            response: The partial response read so far.
            cause: The stack's timeout exception.
        """
        super().__init__()
        self.response: Response = response
        self.cause: BaseException = cause


@final
class _BodyFailure(Exception):
    """A body read that failed after response headers arrived."""

    def __init__(self, response: Response, cause: BaseException) -> None:
        """Create a body-failure marker.

        Args:
            response: The partial response read so far.
            cause: The stack's exception.
        """
        super().__init__()
        self.response: Response = response
        self.cause: BaseException = cause
