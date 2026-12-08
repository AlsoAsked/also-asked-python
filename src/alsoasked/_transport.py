"""The HTTP transport: configuration, requests, retries, deadlines and errors.

This is the only module, apart from the clients that declare ``http_client``, allowed to import
``httpx2``. Every request sets the absolute URL, headers, timeout and ``follow_redirects=False``;
no httpx2 exception escapes the public API (plan sections 2.2, 2.3 and 3).
"""

import asyncio
import dataclasses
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
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field
from typing import Final, NoReturn, cast, final

import httpx2

from alsoasked._bounded import attempt_window, is_bounded
from alsoasked._call import (
    _Call,  # pyright: ignore[reportPrivateUsage]
    _Deadline,  # pyright: ignore[reportPrivateUsage]
    _SearchState,  # pyright: ignore[reportPrivateUsage]
)
from alsoasked._codec import DecodeError, decode_field_errors, decode_response_json
from alsoasked._decoding import BodyDecodeError, BodyDecoder, UnsupportedEncodingError
from alsoasked._defaults import (
    BODY_INACTIVITY_LIMIT,
    POLL_GAPS,
    POLL_INTERVAL,
    REQUEST_TIMEOUT_OTHER,
    SERVER_SYNCHRONOUS_WAIT,
    START_SEARCH_CONFLICT_BUDGET,
    defaults_dump,
)
from alsoasked._engine import (
    Effect,
    Engine,
    Send,
    Sent,
    Sleep,
    Slept,
)
from alsoasked._enums import Environment
from alsoasked._errors import (
    AlsoAskedError,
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
    ServerError,
    UnexpectedResponseError,
    UnknownEndpointError,
    ValidationError,
)
from alsoasked._failures import outcome_unknown_error, unexpected_response_error
from alsoasked._messages import RequestIdentity, body_excerpt, decode_failure_message
from alsoasked._models import Coordinates, FieldError, RateLimit, ResponseMeta
from alsoasked._version import __version__

__all__ = [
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
    clock: _Clock = field(default_factory=_Clock, compare=False)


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
            The result.
        """
        lower = name.lower()
        for key, value in self.headers:
            if key.lower() == lower:
                return value
        return None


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
        api_key: The AlsoAsked API key.
        environment: The environment the API key and base URL belong to.
        base_url: The base URL, including the API version.
        request_timeout: The per-attempt time-to-headers limit in seconds.
        max_retries: The retry budget for no-response, 5xx and 429 attempts.
        max_retry_wait: The longest 429 Retry-After, in seconds, the client sleeps for.
        user_agent_suffix: Text appended to the User-Agent after a space.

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
        search_id: The ID of the search the call is about.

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
        key: The idempotency key.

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
        terms: The search terms, in order.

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
        coordinates: The point that localises the search, if any.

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
        response: The response the server sent.
        now: The current wall-clock time.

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
        response: The response the server sent.
        idempotency_key: The key the call sends as Idempotency-Key, if any.
        replayed: Whether the server replayed an earlier response for the key.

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
            config: The client's resolved configuration.
            clock: The clock seam, real time unless a test replaces it.
            randomness: The random source for retry jitter.
            key_factory: The function that makes a new idempotency key.
            body_inactivity_limit: The longest gap, in seconds, without body bytes.
            async_sleep: The async sleep function, replaced in tests.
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
        return decode_response_json(response.body, response.unsupported_encoding)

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
        identity: RequestIdentity | None = None,
    ) -> NoReturn:
        """Classify a response and raise the contract's error, with the message suffix.

        Args:
            response: The response the server sent.
            method: The HTTP method.
            path: The request path.
            attempts: The number of attempts made so far.
            request_ids: The X-Request-Id values seen so far.
            ray_ids: The CF-Ray values seen so far.
            idempotency_key: The key the call sends as Idempotency-Key, if any.
            search_state: The search call's state, if this is part of a search.
            search_id: The ID of the search the call is about.
            identity: The request the error belongs to; built from the other arguments when
                omitted.

        Raises:
            error: When the operation raises ``error``.
        """
        if identity is None:
            identity = self._identity_for(response, method, path, request_ids, ray_ids)
        body_type, body = self._typed_body(response)
        status = response.status
        if 300 <= status < 400:
            self._raise_unexpected(
                response,
                method=method,
                path=path,
                attempts=attempts,
                request_ids=identity.request_ids,
                ray_ids=identity.ray_ids,
                idempotency_key=idempotency_key,
                search_state=search_state,
                identity=identity,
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
            if not identity.ray_ids:
                identity = dataclasses.replace(identity, ray_ids=(cast("str", body["ray_id"]),))
        retryable = status >= 500 and status not in {525, 526}
        cls: type[APIError]
        allow: str | None = None
        field_errors: tuple[FieldError, ...] = ()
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
            allow = response.header("Allow") if body_type == "method_not_allowed" else None
            field_errors = (
                decode_field_errors(body.get("errors") if body else None)
                if body_type in {"validation", "idempotency_key_mismatch"}
                else ()
            )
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
        elif cls is RateLimitError and not (
            typed_message is None and self._states_wait(response, body, retry_after)
        ):
            if retry_after is None:
                message += " The response had no Retry-After; wait before retrying."
            else:
                message += f" Retry after {math.ceil(retry_after)} seconds."
        message += identity.suffix
        if search_state is not None:
            search_state.last_meta = meta
            search_state.last_identity = identity
        error = cls(
            message,
            status_code=status,
            type=body_type,
            request_ids=identity.request_ids,
            ray_ids=identity.ray_ids,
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
            allow=allow,
            field_errors=field_errors,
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
                    request_ids=identity.request_ids,
                    ray_ids=identity.ray_ids,
                    response=response,
                    attempts=attempts,
                    identity=identity,
                )
        raise error

    @staticmethod
    def _states_wait(
        response: Response, body: dict[str, object] | None, retry_after: float | None
    ) -> bool:
        """Return whether Cloudflare's untyped 429 message already states the wait.

        Args:
            response: The response the server sent.
            body: The decoded JSON body, if any.
            retry_after: The parsed ``Retry-After`` in seconds.

        Returns:
            True when the message carries its own "Retry after" sentence.
        """
        return (
            response.status == 429
            and retry_after is not None
            and body is not None
            and isinstance(body.get("status"), int)
        )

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

    @staticmethod
    def _identity_for(
        response: Response,
        method: str,
        path: str,
        request_ids: Sequence[str],
        ray_ids: Sequence[str],
    ) -> RequestIdentity:
        return RequestIdentity(
            tuple(request_ids),
            tuple(ray_ids),
            method,
            path,
            last_response_at=response.arrived_at,
        )

    def _unexpected_error(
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
        identity: RequestIdentity | None = None,
    ) -> UnexpectedResponseError:
        if identity is None:
            identity = self._identity_for(response, method, path, request_ids, ray_ids)
        if 300 <= response.status < 400:
            location = response.header("Location")
            message = (
                f"The API redirected to {location}; redirects are never followed."
                if location is not None
                else "The API redirected without a Location header; redirects are never followed."
            )
            message += identity.suffix
        else:
            resend_key = (
                (search_state.idempotency_key or "")
                if search_state is not None and search_state.ambiguous
                else None
            )
            message = decode_failure_message(
                response.status,
                identity,
                resend_key=resend_key,
                encoding=response.unsupported_encoding,
            )
        return unexpected_response_error(
            message,
            status=response.status,
            identity=identity,
            meta=self._decode_response(response, idempotency_key=idempotency_key),
            attempts=attempts,
            key=idempotency_key,
            content_type=self._content_type(response),
            excerpt=self._body_excerpt(response.body),
            location=response.header("Location"),
            retry_after=parse_retry_after(response, now=self.clock.now()),
            search_id=search_state.search_id if search_state else None,
            cause=cause,
        )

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
        identity: RequestIdentity | None = None,
    ) -> NoReturn:
        error = self._unexpected_error(
            response,
            method=method,
            path=path,
            attempts=attempts,
            request_ids=request_ids,
            ray_ids=ray_ids,
            idempotency_key=idempotency_key,
            search_state=search_state,
            cause=cause,
            identity=identity,
        )
        if (
            300 <= response.status < 400
            and search_state is not None
            and search_state.ambiguous
            and idempotency_key is not None
        ):
            self._raise_outcome_unknown(
                search_state,
                error,
                method=method,
                path=path,
                request_ids=request_ids,
                ray_ids=ray_ids,
                response=response,
                attempts=attempts,
                identity=identity,
            )
        raise error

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
        identity: RequestIdentity | None = None,
    ) -> NoReturn:
        if identity is None:
            identity = RequestIdentity(
                tuple(request_ids),
                tuple(ray_ids),
                method,
                path,
                last_response_at=response.arrived_at if response is not None else None,
                last_attempt_at=state.first_sent_at.timestamp() if response is None else None,
            )
        raise outcome_unknown_error(
            state,
            attempts=attempts if attempts is not None else max(1, len(request_ids)),
            identity=identity,
            meta=(
                self._decode_response(response, idempotency_key=state.idempotency_key)
                if response is not None
                else None
            ),
            retry_after=parse_retry_after(response, now=self.clock.now()) if response else None,
            cause=last_error,
        )

    # -- request loops --------------------------------------------------------

    def _attempt_headers(self, limit: float) -> httpx2.Timeout:
        """Build an httpx2 timeout: the read limit applies through response headers.

        Args:
            limit: The time-to-headers limit in seconds.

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
            request_timeout=REQUEST_TIMEOUT_OTHER if request_timeout is None else request_timeout,
            timeout_is_default=self.config.request_timeout is None,
            max_retries=self.config.max_retries if max_retries is None else max_retries,
            max_retry_wait=self.config.max_retry_wait,
            search_state=search_state,
            search_id=search_id,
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
                identity=call.identity(),
            ),
        )

    @staticmethod
    def _without_request(sent: Sent) -> Sent:
        """Swap an httpx2 error for a copy that holds no request, so ``X-Api-Key`` can't leak.

        The copy keeps the message, ``__cause__`` and traceback. A type that can't be built from
        its message alone becomes ``httpx2.TransportError``.

        Args:
            sent: The attempt's result.

        Returns:
            ``sent``, with a sanitised error when the stack's exception carried the request.
        """
        error = sent.error
        if not isinstance(error, httpx2.HTTPError):
            return sent
        try:
            clean: httpx2.HTTPError = type(error)(str(error))
        except TypeError:
            clean = httpx2.TransportError(str(error))
        clean.__cause__ = error.__cause__
        clean.__traceback__ = error.__traceback__
        return dataclasses.replace(sent, error=clean)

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
            idempotency_key: The key the call sends as Idempotency-Key, if any.
            request_timeout: The per-attempt bound to headers; ``None`` uses 30 s.
            deadline: The overall call bound.
            max_retries: Overrides the configured retry budget.
            search_state: The search call's state.
            search_id: The search being waited on.
            is_post: Whether this is POST /search.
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
                cause = self._without_request(self._send_sync(client, call, effect))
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
            with attempt_window(effect.timeout):
                raw = client.send(http_request, stream=True, follow_redirects=False)
            # A client the caller injected only limits each socket read, so headers that trickle
            # in can arrive late; the client the SDK created is bounded in total.
            late = self.clock.monotonic() - started > effect.timeout + LOCAL_OVERHEAD_GRACE
            if late and not is_bounded(client):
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
            idempotency_key: The key the call sends as Idempotency-Key, if any.
            request_timeout: The per-attempt bound to headers; ``None`` uses 30 s.
            max_retries: Overrides the configured retry budget.
            search_state: The search call's state.
            search_id: The search being waited on.
            is_post: Whether this is POST /search.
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
                cause = self._without_request(await self._send_async(client, call, effect))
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
        """
        sent_at = self.clock.now()
        try:
            http_request = client.build_request(
                call.method,
                self._url(call.path),
                json=effect.body,
                headers=self._headers(post=call.is_post, idempotency_key=call.idempotency_key),
                timeout=self._attempt_headers(effect.timeout),
            )
            async with asyncio.timeout(effect.timeout):
                raw = await client.send(http_request, stream=True, follow_redirects=False)
        except TimeoutError as exc:
            # The attempt's total time to the response headers passed; a per-read timeout inside
            # httpx2 never fires while bytes keep arriving.
            timeout = httpx2.ReadTimeout(
                "the response headers took longer than the request timeout"
            )
            timeout.__cause__ = exc
            return Sent(None, timed_out=True, error=timeout, sent_at=sent_at)
        except httpx2.TimeoutException as exc:
            return Sent(None, timed_out=True, error=exc, sent_at=sent_at)
        except httpx2.HTTPError as exc:
            return Sent(None, timed_out=False, error=exc, sent_at=sent_at)
        except Exception as exc:  # noqa: BLE001 - injected transports may raise their own type
            return Sent(None, timed_out=False, error=exc, sent_at=sent_at)
        try:
            response = await self._read_response_async(
                raw,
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
        if seconds > 0:
            await asyncio.sleep(seconds)

    def _read_response(
        self,
        raw: httpx2.Response,
        *,
        deadline: _Deadline | None = None,
        wait_deadline: _Deadline | None = None,
    ) -> Response:
        self._apply_body_timeout(raw, deadline=deadline, wait_deadline=wait_deadline)
        try:
            # A sync client the SDK created also caps each read at the time the call has left.
            with attempt_window(_least_remaining(deadline, wait_deadline)):
                body = self._read_body_bytes(raw, deadline=deadline, wait_deadline=wait_deadline)
        except UnsupportedEncodingError as exc:
            return self._response_from_raw(raw, exc.body, unsupported_encoding=exc.encoding)
        except httpx2.TimeoutException as exc:
            raise _BodyTimeout(self._response_from_raw(raw, b""), exc) from exc
        except (httpx2.HTTPError, BodyDecodeError) as exc:
            raise _BodyFailure(self._response_from_raw(raw, b""), exc) from exc
        return self._response_from_raw(raw, body)

    async def _read_response_async(
        self,
        raw: httpx2.Response,
        *,
        wait_deadline: _Deadline | None = None,
    ) -> Response:
        self._apply_body_timeout(raw, deadline=None, wait_deadline=wait_deadline)
        try:
            async with asyncio.timeout(_least_remaining(wait_deadline)):
                body = await self._read_body_bytes_async(raw, wait_deadline=wait_deadline)
        except UnsupportedEncodingError as exc:
            return self._response_from_raw(raw, exc.body, unsupported_encoding=exc.encoding)
        except TimeoutError as exc:
            timeout = httpx2.ReadTimeout("the body read passed the call's overall bound")
            raise _BodyTimeout(self._response_from_raw(raw, b""), timeout) from exc
        except httpx2.TimeoutException as exc:
            raise _BodyTimeout(self._response_from_raw(raw, b""), exc) from exc
        except (httpx2.HTTPError, BodyDecodeError) as exc:
            raise _BodyFailure(self._response_from_raw(raw, b""), exc) from exc
        return self._response_from_raw(raw, body)

    @staticmethod
    def _read_body_bytes(
        raw: httpx2.Response,
        *,
        deadline: _Deadline | None = None,
        wait_deadline: _Deadline | None = None,
    ) -> bytes:
        """Read a response body raw and decode it, proving a compressed stream finished.

        Args:
            raw: The raw response.
            deadline: The call's overall bound.
            wait_deadline: The wait-timeout bound.

        Returns:
            The decoded body.

        Raises:
            UnsupportedEncodingError: With the undecoded body, when no decoder handles the
                response's Content-Encoding.
        """
        if raw.is_stream_consumed:
            # Mock and in-memory transports hand back an already-decoded response.
            return raw.read()
        try:
            decoder = BodyDecoder(raw.headers.get("Content-Encoding"))
        except UnsupportedEncodingError as exc:
            chunks: list[bytes] = []
            for chunk in raw.iter_raw():
                Transport._check_body_bounds(deadline, wait_deadline)
                chunks.append(chunk)
            exc.body = b"".join(chunks)
            raise
        decoded: list[bytes] = []
        for chunk in raw.iter_raw():
            Transport._check_body_bounds(deadline, wait_deadline)
            decoded.append(decoder.feed(chunk))
        decoded.append(decoder.finish())
        return b"".join(decoded)

    @staticmethod
    async def _read_body_bytes_async(
        raw: httpx2.Response, *, wait_deadline: _Deadline | None = None
    ) -> bytes:
        """Async form of ``_read_body_bytes``.

        Args:
            raw: The raw response.
            wait_deadline: The wait-timeout bound.

        Returns:
            The decoded body.

        Raises:
            UnsupportedEncodingError: With the undecoded body, when no decoder handles the
                response's Content-Encoding.
        """
        if raw.is_stream_consumed:
            return await raw.aread()
        try:
            decoder = BodyDecoder(raw.headers.get("Content-Encoding"))
        except UnsupportedEncodingError as exc:
            chunks: list[bytes] = []
            async for chunk in raw.aiter_raw():
                Transport._check_body_bounds(None, wait_deadline)
                chunks.append(chunk)
            exc.body = b"".join(chunks)
            raise
        decoded: list[bytes] = []
        async for chunk in raw.aiter_raw():
            Transport._check_body_bounds(None, wait_deadline)
            decoded.append(decoder.feed(chunk))
        decoded.append(decoder.finish())
        return b"".join(decoded)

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
        self, raw: httpx2.Response, body: bytes, *, unsupported_encoding: str | None = None
    ) -> Response:
        return Response(
            unsupported_encoding=unsupported_encoding,
            status=raw.status_code,
            headers=[
                (key.decode("latin-1"), value.decode("latin-1")) for key, value in raw.headers.raw
            ],
            body=body,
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
            client: The httpx2 client to send with.
            search_id: The ID of the search the call is about.
            request_timeout: The per-attempt time-to-headers limit in seconds.
            deadline: The call's overall deadline, if any.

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
        except (DecodeError, UnicodeDecodeError, json.JSONDecodeError, AlsoAskedError):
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
            client: The httpx2 client to send with.
            search_id: The ID of the search the call is about.
            request_timeout: The per-attempt time-to-headers limit in seconds.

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
        except (DecodeError, UnicodeDecodeError, json.JSONDecodeError, AlsoAskedError):
            return False


def _least_remaining(*bounds: _Deadline | None) -> float | None:
    """Return the shortest time left on the active bounds.

    Args:
        *bounds: The deadlines that apply; ``None`` entries are skipped.

    Returns:
        The seconds left, or ``None`` when no bound is active.
    """
    left = [r for bound in bounds if bound is not None and (r := bound.remaining()) is not None]
    return max(0.0, min(left)) if left else None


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
