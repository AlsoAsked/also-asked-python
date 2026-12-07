"""The error classes (plan section 2.5).

Every class extends ``AlsoAskedError``; classes for API responses extend ``APIError``. The fields
are read-only properties. A class's fields include its parents' fields. The stack's exception is
only ``__cause__`` (plan section 2.2), never an attribute.
"""

import datetime as dt
import json
import sys
from typing import TypedDict, cast

if sys.version_info >= (3, 12):
    from typing import override  # pyright: ignore[reportUnreachable]  # pragma: no cover - 3.11 floor
else:
    from typing_extensions import override

from alsoasked._models import FieldError, RateLimit, Search, SearchInputs


class _ErrorState(TypedDict, total=False):
    """The secret-free pickling state; response-specific keys are present only on their class.

    Attributes:
        message: The message.
        retryable: The retryable.
        request_id: The request id.
        ray_id: The ray id.
        credits: The credits.
        rate_limit: The rate limit.
        retry_after: The retry after.
        search_id: The search id.
        type: The type.
        status_code: The status code.
        request_ids: The request ids.
        ray_ids: The ray ids.
        attempts: The attempts.
        idempotency_key: The idempotency key.
        content_type: The content type.
        body_excerpt: The body excerpt.
        extra: The extra.
        search_inputs: The search inputs.
        first_sent_at: The first sent at.
        retry_before: The retry before.
    """

    message: str
    retryable: bool
    request_id: str | None
    ray_id: str | None
    credits: int | None
    rate_limit: RateLimit | None
    retry_after: float | None
    search_id: str | None
    type: str | None
    status_code: int
    request_ids: tuple[str, ...]
    ray_ids: tuple[str, ...]
    attempts: int
    idempotency_key: str | None
    content_type: str | None
    body_excerpt: str | None
    extra: dict[str, object]
    search_inputs: SearchInputs
    first_sent_at: dt.datetime
    retry_before: dt.datetime


__all__ = [
    "APIConnectionError",
    "APIError",
    "APITimeoutError",
    "AlsoAskedError",
    "AuthenticationError",
    "BadRequestError",
    "ConfigurationError",
    "IdempotencyKeyMismatchError",
    "InsufficientCreditsError",
    "InsufficientPlanError",
    "InvalidArgumentError",
    "MethodNotAllowedError",
    "NotFoundError",
    "RateLimitError",
    "SearchDeletedError",
    "SearchOutcomeUnknownError",
    "SearchWaitTimeoutError",
    "ServerError",
    "UnexpectedResponseError",
    "UnknownEndpointError",
    "ValidationError",
    "WebhookBodyTooLargeError",
    "WebhookMalformedBodyError",
    "WebhookVerificationError",
]


class AlsoAskedError(Exception):
    """The base of every error the SDK raises.

    Catch it to handle every SDK error in one place. The stack's own exception, if any, is only
    ``__cause__``; it is never kept in an attribute, because it holds the request headers.
    """

    def __init__(
        self,
        message: str,
        *,
        retryable: bool = False,
        request_id: str | None = None,
        ray_id: str | None = None,
        credits: int | None = None,
        rate_limit: RateLimit | None = None,
        retry_after: float | None = None,
        search_id: str | None = None,
        cause: BaseException | None = None,
    ) -> None:
        """Create an error; ``cause`` is attached only as ``__cause__``.

        Args:
            message: The message.
            retryable: The retryable.
            request_id: The request id.
            ray_id: The ray id.
            credits: The credits.
            rate_limit: The rate limit.
            retry_after: The retry after.
            search_id: The search id.
            cause: The cause.
        """
        super().__init__(message)
        self._message: str = message
        self._retryable: bool = retryable
        self._request_id: str | None = request_id
        self._ray_id: str | None = ray_id
        self._credits: int | None = credits
        self._rate_limit: RateLimit | None = rate_limit
        self._retry_after: float | None = retry_after
        self._search_id: str | None = search_id
        if cause is not None:
            self.__cause__: BaseException | None = cause

    @override
    def __reduce__(self) -> tuple[object, tuple[object, ...], _ErrorState]:
        """Rebuild from public state, never from the transport cause or headers.

        Returns:
            The result.
        """
        return (_rebuild_error, (type(self), self._message), self.__getstate__())

    @override
    def __getstate__(self) -> _ErrorState:
        """Return picklable state without the transport cause or its request headers.

        Returns:
            The result.
        """
        return {
            "message": self._message,
            "retryable": self._retryable,
            "request_id": self._request_id,
            "ray_id": self._ray_id,
            "credits": self._credits,
            "rate_limit": self._rate_limit,
            "retry_after": self._retry_after,
            "search_id": self._search_id,
        }

    @override
    def __setstate__(self, state: dict[str, object] | None) -> None:
        """Restore state written by ``__getstate__``.

        Args:
            state: The state.
        """
        if state is None:
            return
        typed = cast("_ErrorState", cast("object", state))
        self._message = typed.get("message", self._message)
        self._retryable = typed.get("retryable", self._retryable)
        self._request_id = typed.get("request_id")
        self._ray_id = typed.get("ray_id")
        self._credits = typed.get("credits")
        self._rate_limit = typed.get("rate_limit")
        self._retry_after = typed.get("retry_after")
        self._search_id = typed.get("search_id")
        self._restore_response_state(typed)
        Exception.__init__(self, self._message)

    def _restore_response_state(self, state: _ErrorState) -> None:
        """Restore fields that only response errors carry.

        Args:
            state: The state.
        """
        _ = state

    @override
    def __str__(self) -> str:
        """Return the message, which never contains either secret.

        Returns:
            The result.
        """
        return self._message

    @override
    def __repr__(self) -> str:
        """Return a representation without secrets.

        Returns:
            The result.
        """
        return f"{type(self).__name__}({self._message!r})"

    @property
    def message(self) -> str:
        """The message. It never contains the API key or the webhook signing key."""
        return self._message

    @property
    def retryable(self) -> bool:
        """Whether sending this exact call again is safe."""
        return self._retryable

    @property
    def request_id(self) -> str | None:
        """The last ``X-Request-Id`` seen, or ``None`` when no response had one."""
        return self._request_id

    @property
    def ray_id(self) -> str | None:
        """The last Cloudflare Ray ID seen, or ``None``."""
        return self._ray_id

    @property
    def credits(self) -> int | None:
        """The account's credits from the last response's header, or ``None``."""
        return self._credits

    @property
    def rate_limit(self) -> RateLimit | None:
        """The rate limit from the last response's headers, or ``None``."""
        return self._rate_limit

    @property
    def retry_after(self) -> float | None:
        """The last response's ``Retry-After`` in seconds, or ``None``."""
        return self._retry_after

    @property
    def search_id(self) -> str | None:
        """The search ID when the call was waiting on a known search, or ``None``."""
        return self._search_id


class ConfigurationError(AlsoAskedError):
    """The configuration is invalid, so nothing was sent.

    A bad API key, an unknown key prefix, an environment mismatch, a bad base URL or a blank
    webhook signing key. Raised at construction or before anything is sent. Never retryable.
    """

    def __init__(self, message: str) -> None:
        """Create a configuration error.

        Args:
            message: The message.
        """
        super().__init__(message, retryable=False)


class InvalidArgumentError(AlsoAskedError):
    """A call argument failed a local check, so nothing was sent.

    For example empty ``terms``, a ``set`` of terms, NaN coordinates or a malformed search ID or
    idempotency key. Never retryable.
    """

    def __init__(self, argument: str, message: str | None = None) -> None:
        """Create an argument error naming the Python parameter.

        Args:
            argument: The argument.
            message: The message.
        """
        text = message if message is not None else f"Invalid argument {argument}."
        super().__init__(text, retryable=False)
        self._argument: str = argument

    @property
    def argument(self) -> str:
        """The name of the argument that failed the local check."""
        return self._argument


class APIError(AlsoAskedError):
    """An error response from the API, or any response the SDK has no more specific class for.

    Retryable for a 5xx except 525 and 526. An untyped 404 or 405 didn't come from the API: check
    the base URL and the method. An untyped 403 was blocked before it reached the API.
    """

    _type: str | None
    _status_code: int
    _request_ids: tuple[str, ...]
    _ray_ids: tuple[str, ...]
    _attempts: int
    _idempotency_key: str | None
    _content_type: str | None
    _body_excerpt: str | None
    _extra: dict[str, object]

    def __init__(
        self,
        message: str,
        *,
        status_code: int,
        type: str | None = None,
        request_ids: tuple[str, ...] = (),
        ray_ids: tuple[str, ...] = (),
        attempts: int = 0,
        idempotency_key: str | None = None,
        content_type: str | None = None,
        body_excerpt: str | None = None,
        retryable: bool = False,
        retry_after: float | None = None,
        request_id: str | None = None,
        ray_id: str | None = None,
        credits: int | None = None,
        rate_limit: RateLimit | None = None,
        search_id: str | None = None,
        cause: BaseException | None = None,
        extra: dict[str, object] | None = None,
    ) -> None:
        """Create an API error from the last response and the attempts before it.

        Args:
            message: The message.
            status_code: The status code.
            type: The type.
            request_ids: The request ids.
            ray_ids: The ray ids.
            attempts: The attempts.
            idempotency_key: The idempotency key.
            content_type: The content type.
            body_excerpt: The body excerpt.
            retryable: The retryable.
            retry_after: The retry after.
            request_id: The request id.
            ray_id: The ray id.
            credits: The credits.
            rate_limit: The rate limit.
            search_id: The search id.
            cause: The cause.
            extra: The extra.
        """
        super().__init__(
            message,
            retryable=retryable,
            request_id=request_id
            if request_id is not None
            else (request_ids[-1] if request_ids else None),
            ray_id=ray_id,
            credits=credits,
            rate_limit=rate_limit,
            retry_after=retry_after,
            search_id=search_id,
            cause=cause,
        )
        self._type = type
        self._status_code = status_code
        self._request_ids = request_ids
        self._ray_ids = ray_ids
        self._attempts = attempts
        self._idempotency_key = idempotency_key
        self._content_type = content_type
        self._body_excerpt = body_excerpt
        self._extra = extra or {}

    @override
    def __getstate__(self) -> _ErrorState:
        """Return the response fields as well as the common state.

        Returns:
            The result.
        """
        return cast(
            "_ErrorState",
            cast(
                "object",
                {
                    **super().__getstate__(),
                    "type": self._type,
                    "status_code": self._status_code,
                    "request_ids": self._request_ids,
                    "ray_ids": self._ray_ids,
                    "attempts": self._attempts,
                    "idempotency_key": self._idempotency_key,
                    "content_type": self._content_type,
                    "body_excerpt": self._body_excerpt,
                    "extra": self._extra,
                },
            ),
        )

    @override
    def _restore_response_state(self, state: _ErrorState) -> None:
        """Restore the response fields.

        Args:
            state: The state.
        """
        self._type = state.get("type")
        self._status_code = state.get("status_code", 0)
        self._request_ids = state.get("request_ids", ())
        self._ray_ids = state.get("ray_ids", ())
        self._attempts = state.get("attempts", 0)
        self._idempotency_key = state.get("idempotency_key")
        self._content_type = state.get("content_type")
        self._body_excerpt = state.get("body_excerpt")
        self._extra = state.get("extra", {})

    @property
    def type(self) -> str | None:
        """The error type from the body's ``status`` field, or ``None`` for an untyped body."""
        return self._type

    @property
    def status_code(self) -> int:
        """The HTTP status code of the last response."""
        return self._status_code

    @property
    def request_ids(self) -> tuple[str, ...]:
        """Every request ID seen, in order."""
        return self._request_ids

    @property
    def ray_ids(self) -> tuple[str, ...]:
        """Every Ray ID seen, in order."""
        return self._ray_ids

    @property
    def attempts(self) -> int:
        """The number of attempts sent."""
        return self._attempts

    @property
    def idempotency_key(self) -> str | None:
        """The idempotency key the call sent, or ``None`` when it sent none.

        Returns:
            The result.
        """
        return self._idempotency_key

    @property
    def content_type(self) -> str | None:
        """The last response's ``Content-Type`` for an untyped body, or ``None``."""
        return self._content_type

    @property
    def body_excerpt(self) -> str | None:
        """A text excerpt of an untyped body, at most 500 code points, or ``None``."""
        return self._body_excerpt


class AuthenticationError(APIError):
    """The API key is missing or wrong, or its API access is turned off.

    The error types ``missing_api_key``, ``api_access_disabled`` and ``invalid_api_key``. Never
    retryable.
    """


class InsufficientPlanError(APIError):
    """The account's plan doesn't include API access (``insufficient_plan``). Never retryable."""


class InsufficientCreditsError(APIError):
    """The account has too few credits (``insufficient_credits``). Never retryable."""


class BadRequestError(APIError):
    """The server couldn't read the request body (``invalid_body``). Never retryable."""


class NotFoundError(APIError):
    """The search isn't in the search history (``not_found``). Never retryable."""


class UnknownEndpointError(APIError):
    """No endpoint exists at the path (``unknown_endpoint``).

    Usually a base URL without the API version; include it, for example
    https://alsoaskedapi.com/v1.1. Never retryable.
    """


class MethodNotAllowedError(APIError):
    """The endpoint doesn't accept the method (``method_not_allowed``). Never retryable."""

    @property
    def allow(self) -> str | None:
        """The response's ``Allow`` header, or ``None``."""
        return cast("str | None", self._extra.get("allow"))


class ValidationError(APIError):
    """The server rejected an input (``validation``, 422), with the fields in ``field_errors``.

    Its name is also used by pydantic, Django and jsonschema, so catch it as
    ``alsoasked.ValidationError``. Never retryable.
    """

    @property
    def field_errors(self) -> tuple[FieldError, ...]:
        """The fields the server rejected, with wire field names; empty when absent."""
        return cast("tuple[FieldError, ...]", self._extra.get("field_errors", ()))


class IdempotencyKeyMismatchError(APIError):
    """The idempotency key was already used for a different search (``idempotency_key_mismatch``).

    Resend with the same terms in the same order and the same options, or use a new key.
    Never retryable.
    """


class RateLimitError(APIError):
    """The rate limit was reached (``rate_limit_exceeded``, or any 429).

    ``retry_after`` says how long to wait. Retryable.
    """

    def _set_resume_page(self, page: int) -> None:
        """Record the page to resume ``iterate_searches`` from.

        This is called by the client's iterator, which is outside this class; the method stays
        private so it isn't part of the frozen error surface.

        Args:
            page: The page that was rate limited.
        """
        self._extra: dict[str, object] = {**self._extra, "page": page}

    @property
    def page(self) -> int | None:
        """The page to resume ``iterate_searches`` from, or ``None`` outside it."""
        return cast("int | None", self._extra.get("page"))


class ServerError(APIError):
    """The API failed with a typed ``internal_server`` error (500).

    The request that got it created no charged search, or had its incomplete terms set to
    ``error`` and refunded. Retryable.
    """


class UnexpectedResponseError(AlsoAskedError):
    """A 3xx response, or a complete 2xx body that isn't JSON or doesn't decode.

    The SDK never follows redirects. Never retryable.
    """

    _status_code: int
    _request_ids: tuple[str, ...]
    _ray_ids: tuple[str, ...]
    _attempts: int
    _idempotency_key: str | None
    _content_type: str | None
    _body_excerpt: str | None
    _location: str | None

    def __init__(
        self,
        message: str,
        *,
        status_code: int,
        request_ids: tuple[str, ...] = (),
        ray_ids: tuple[str, ...] = (),
        attempts: int = 0,
        idempotency_key: str | None = None,
        content_type: str | None = None,
        body_excerpt: str | None = None,
        location: str | None = None,
        request_id: str | None = None,
        ray_id: str | None = None,
        credits: int | None = None,
        rate_limit: RateLimit | None = None,
        retry_after: float | None = None,
        search_id: str | None = None,
        cause: BaseException | None = None,
    ) -> None:
        """Create an unexpected-response error.

        Args:
            message: The message.
            status_code: The status code.
            request_ids: The request ids.
            ray_ids: The ray ids.
            attempts: The attempts.
            idempotency_key: The idempotency key.
            content_type: The content type.
            body_excerpt: The body excerpt.
            location: The location.
            request_id: The request id.
            ray_id: The ray id.
            credits: The credits.
            rate_limit: The rate limit.
            retry_after: The retry after.
            search_id: The search id.
            cause: The cause.
        """
        super().__init__(
            message,
            retryable=False,
            request_id=request_id
            if request_id is not None
            else (request_ids[-1] if request_ids else None),
            ray_id=ray_id,
            credits=credits,
            rate_limit=rate_limit,
            retry_after=retry_after,
            search_id=search_id,
            cause=cause,
        )
        self._status_code = status_code
        self._request_ids = request_ids
        self._ray_ids = ray_ids
        self._attempts = attempts
        self._idempotency_key = idempotency_key
        self._content_type = content_type
        self._body_excerpt = body_excerpt
        self._location = location

    @property
    def status_code(self) -> int:
        """The HTTP status code of the last response."""
        return self._status_code

    @property
    def request_ids(self) -> tuple[str, ...]:
        """Every request ID seen, in order."""
        return self._request_ids

    @property
    def ray_ids(self) -> tuple[str, ...]:
        """Every Ray ID seen, in order."""
        return self._ray_ids

    @property
    def attempts(self) -> int:
        """The number of attempts sent."""
        return self._attempts

    @property
    def idempotency_key(self) -> str | None:
        """The idempotency key the call sent, or ``None`` when it sent none.

        Returns:
            The result.
        """
        return self._idempotency_key

    @property
    def content_type(self) -> str | None:
        """The last response's ``Content-Type`` for an untyped body, or ``None``."""
        return self._content_type

    @property
    def body_excerpt(self) -> str | None:
        """A text excerpt of an untyped body, at most 500 code points, or ``None``."""
        return self._body_excerpt

    @property
    def location(self) -> str | None:
        """The ``Location`` of a 3xx response, or ``None``."""
        return self._location


class APIConnectionError(AlsoAskedError):
    """No response arrived after the retries, or a 2xx body was cut off.

    A connect, reset or TLS failure. The stack's exception is ``__cause__``. Retryable.
    """

    _request_ids: tuple[str, ...]
    _ray_ids: tuple[str, ...]
    _attempts: int
    _idempotency_key: str | None

    def __init__(
        self,
        message: str,
        *,
        request_ids: tuple[str, ...] = (),
        ray_ids: tuple[str, ...] = (),
        attempts: int = 0,
        idempotency_key: str | None = None,
        search_id: str | None = None,
        retryable: bool = True,
        cause: BaseException | None = None,
        request_id: str | None = None,
        ray_id: str | None = None,
        credits: int | None = None,
        rate_limit: RateLimit | None = None,
        retry_after: float | None = None,
    ) -> None:
        """Create a connection error.

        Args:
            message: The message.
            request_ids: The request ids.
            ray_ids: The ray ids.
            attempts: The attempts.
            idempotency_key: The idempotency key.
            search_id: The search id.
            retryable: The retryable.
            cause: The cause.
            request_id: The request id.
            ray_id: The ray id.
            credits: The credits.
            rate_limit: The rate limit.
            retry_after: The retry after.
        """
        super().__init__(
            message,
            retryable=retryable,
            request_id=request_id
            if request_id is not None
            else (request_ids[-1] if request_ids else None),
            ray_id=ray_id,
            credits=credits,
            rate_limit=rate_limit,
            retry_after=retry_after,
            search_id=search_id,
            cause=cause,
        )
        self._request_ids = request_ids
        self._ray_ids = ray_ids
        self._attempts = attempts
        self._idempotency_key = idempotency_key

    @property
    def request_ids(self) -> tuple[str, ...]:
        """Every request ID seen, in order."""
        return self._request_ids

    @property
    def ray_ids(self) -> tuple[str, ...]:
        """Every Ray ID seen, in order."""
        return self._ray_ids

    @property
    def attempts(self) -> int:
        """The number of attempts sent."""
        return self._attempts

    @property
    def idempotency_key(self) -> str | None:
        """The idempotency key the call sent, or ``None`` when it sent none.

        Returns:
            The result.
        """
        return self._idempotency_key


class APITimeoutError(APIConnectionError):
    """A time limit expired with no response. Retryable.

    ``request_timeout``, the body inactivity limit or ``deadline`` expired.
    """


class SearchOutcomeUnknownError(AlsoAskedError):
    """``POST /search`` ended without a usable response after an ambiguous attempt.

    The search may have been created and charged. To get it without paying twice, call
    ``perform_search`` again with the same terms in the same order, the same options and
    ``idempotency_key=error.idempotency_key`` before ``error.retry_before``; ``search_inputs``
    holds the terms and options as sent, and ``SearchInputs`` shows the resend. ``retryable`` is
    false, because calling ``perform_search`` again without the key can create and charge a
    second search.
    """

    _idempotency_key: str | None
    _search_inputs: SearchInputs
    _first_sent_at: dt.datetime
    _retry_before: dt.datetime
    _attempts: int
    _request_ids: tuple[str, ...]
    _ray_ids: tuple[str, ...]

    def __init__(
        self,
        message: str,
        *,
        idempotency_key: str,
        search_inputs: SearchInputs,
        first_sent_at: dt.datetime,
        retry_before: dt.datetime,
        attempts: int,
        request_ids: tuple[str, ...] = (),
        ray_ids: tuple[str, ...] = (),
        cause: BaseException | None = None,
        request_id: str | None = None,
        ray_id: str | None = None,
        credits: int | None = None,
        rate_limit: RateLimit | None = None,
        retry_after: float | None = None,
        search_id: str | None = None,
    ) -> None:
        """Create the outcome-unknown error with its safe-resend data.

        Args:
            message: The message.
            idempotency_key: The idempotency key.
            search_inputs: The search inputs.
            first_sent_at: The first sent at.
            retry_before: The retry before.
            attempts: The attempts.
            request_ids: The request ids.
            ray_ids: The ray ids.
            cause: The cause.
            request_id: The request id.
            ray_id: The ray id.
            credits: The credits.
            rate_limit: The rate limit.
            retry_after: The retry after.
            search_id: The search id.
        """
        super().__init__(
            message,
            retryable=False,
            request_id=request_id
            if request_id is not None
            else (request_ids[-1] if request_ids else None),
            ray_id=ray_id,
            credits=credits,
            rate_limit=rate_limit,
            retry_after=retry_after,
            search_id=search_id,
            cause=cause,
        )
        self._idempotency_key = idempotency_key
        self._search_inputs = search_inputs
        self._first_sent_at = first_sent_at
        self._retry_before = retry_before
        self._attempts = attempts
        self._request_ids = request_ids
        self._ray_ids = ray_ids

    @override
    def __getstate__(self) -> _ErrorState:
        """Return the safe-resend fields as well as the common state.

        Returns:
            The result.
        """
        return cast(
            "_ErrorState",
            cast(
                "object",
                {
                    **super().__getstate__(),
                    "idempotency_key": self._idempotency_key,
                    "search_inputs": self._search_inputs,
                    "first_sent_at": self._first_sent_at,
                    "retry_before": self._retry_before,
                    "attempts": self._attempts,
                    "request_ids": self._request_ids,
                    "ray_ids": self._ray_ids,
                },
            ),
        )

    @override
    def _restore_response_state(self, state: _ErrorState) -> None:
        """Restore the safe-resend fields.

        Args:
            state: The state.
        """
        self._idempotency_key = state.get("idempotency_key")
        self._search_inputs = state.get("search_inputs", self._search_inputs)
        self._first_sent_at = state.get("first_sent_at", self._first_sent_at)
        self._retry_before = state.get("retry_before", self._retry_before)
        self._attempts = state.get("attempts", 0)
        self._request_ids = state.get("request_ids", ())
        self._ray_ids = state.get("ray_ids", ())

    @property
    def idempotency_key(self) -> str:
        """The idempotency key to resend with.

        Returns:
            The result.

        Raises:
            ValueError: When the operation raises ``ValueError``.
        """
        if self._idempotency_key is None:  # pragma: no cover - constructed with a key
            msg = "the idempotency key is missing"
            raise ValueError(msg)
        return self._idempotency_key

    @property
    def search_inputs(self) -> SearchInputs:
        """The terms and inputs as sent in the request body, never headers, for the resend."""
        return self._search_inputs

    @property
    def first_sent_at(self) -> dt.datetime:
        """When the first attempt was sent."""
        return self._first_sent_at

    @property
    def retry_before(self) -> dt.datetime:
        """The time to resend by: 24 hours after the first attempt."""
        return self._retry_before

    @property
    def attempts(self) -> int:
        """The number of attempts sent."""
        return self._attempts

    @property
    def request_ids(self) -> tuple[str, ...]:
        """Every request ID seen, in order."""
        return self._request_ids

    @property
    def ray_ids(self) -> tuple[str, ...]:
        """Every Ray ID seen, in order."""
        return self._ray_ids


class SearchWaitTimeoutError(AlsoAskedError):
    """``wait_timeout`` or ``deadline`` passed while the search was still running.

    The search is still running: call ``wait_for_search(error.search_id)`` to keep waiting, and
    don't perform it again. Never retryable.
    """

    _last_search: Search | None
    _idempotency_key: str | None

    def __init__(
        self,
        message: str,
        *,
        search_id: str | None,
        last_search: Search | None,
        idempotency_key: str | None,
        request_ids: tuple[str, ...] = (),
        ray_ids: tuple[str, ...] = (),
        request_id: str | None = None,
        ray_id: str | None = None,
        credits: int | None = None,
        rate_limit: RateLimit | None = None,
        retry_after: float | None = None,
    ) -> None:
        """Create a wait-timeout error.

        Args:
            message: The message.
            search_id: The search id.
            last_search: The last search.
            idempotency_key: The idempotency key.
            request_ids: The request ids.
            ray_ids: The ray ids.
            request_id: The request id.
            ray_id: The ray id.
            credits: The credits.
            rate_limit: The rate limit.
            retry_after: The retry after.
        """
        super().__init__(
            message,
            retryable=False,
            request_id=request_id
            if request_id is not None
            else (request_ids[-1] if request_ids else None),
            ray_id=ray_id,
            credits=credits,
            rate_limit=rate_limit,
            retry_after=retry_after,
            search_id=search_id,
        )
        self._last_search = last_search
        self._idempotency_key = idempotency_key
        _ = (request_ids, ray_ids)

    @property
    def last_search(self) -> Search | None:
        """The last search seen while waiting, or ``None``."""
        return self._last_search

    @property
    def idempotency_key(self) -> str | None:
        """The idempotency key the call sent, or ``None`` when it sent none.

        Returns:
            The result.
        """
        return self._idempotency_key


class SearchDeletedError(AlsoAskedError):
    """The search was deleted while waiting for it. Perform a new search to get results."""

    _idempotency_key: str | None

    def __init__(
        self,
        message: str,
        *,
        search_id: str | None,
        idempotency_key: str | None = None,
        request_ids: tuple[str, ...] = (),
        ray_ids: tuple[str, ...] = (),
        request_id: str | None = None,
        ray_id: str | None = None,
        credits: int | None = None,
        rate_limit: RateLimit | None = None,
    ) -> None:
        """Create a deleted-search error.

        Args:
            message: The message.
            search_id: The search id.
            idempotency_key: The idempotency key.
            request_ids: The request ids.
            ray_ids: The ray ids.
            request_id: The request id.
            ray_id: The ray id.
            credits: The credits.
            rate_limit: The rate limit.
        """
        super().__init__(
            message,
            retryable=False,
            search_id=search_id,
            request_id=request_id
            if request_id is not None
            else (request_ids[-1] if request_ids else None),
            ray_id=ray_id,
            credits=credits,
            rate_limit=rate_limit,
        )
        self._idempotency_key = idempotency_key
        _ = ray_ids

    @property
    def idempotency_key(self) -> str | None:
        """The idempotency key the call sent, or ``None`` when it sent none.

        Returns:
            The result.
        """
        return self._idempotency_key


class WebhookVerificationError(AlsoAskedError):
    """A webhook event failed verification; answer the request with 401.

    ``reason`` says which check failed.
    """

    def __init__(self, reason: str, message: str) -> None:
        """Create a verification error.

        Args:
            reason: The reason.
            message: The message.
        """
        super().__init__(message, retryable=False)
        self._reason: str = reason

    @property
    def reason(self) -> str:
        """Why verification failed, a raw string; compare it with ``WebhookVerificationReason``."""
        return self._reason


class WebhookMalformedBodyError(AlsoAskedError):
    """An authentic webhook body that is empty, not a JSON object or can't be decoded.

    Answer the request with a 2xx and log it, because a retry rebuilds the same body.
    """

    def __init__(self, message: str) -> None:
        """Create a malformed-body error.

        Args:
            message: The message.
        """
        super().__init__(message, retryable=False)


class WebhookBodyTooLargeError(AlsoAskedError):
    """A webhook body read went past its body cap; answer the request with 413 and log it."""

    def __init__(self, max_body_bytes: int) -> None:
        """Create a body-cap error.

        Args:
            max_body_bytes: The max body bytes.
        """
        super().__init__(
            f"The webhook body is larger than the {max_body_bytes} byte limit.", retryable=False
        )
        self._max_body_bytes: int = max_body_bytes

    @property
    def max_body_bytes(self) -> int:
        """The body cap in bytes that the read went past."""
        return self._max_body_bytes


def _rebuild_error(cls: type[AlsoAskedError], message: str) -> AlsoAskedError:
    """Create an error of ``cls`` for ``__reduce__`` without calling its constructor.

    Args:
        cls: The error class to create.
        message: The message.

    Returns:
        The error instance.
    """
    obj = cls.__new__(cls)
    Exception.__init__(obj, message)
    state: dict[str, object] = {
        "_message": message,
        "_retryable": False,
        "_request_id": None,
        "_ray_id": None,
        "_credits": None,
        "_rate_limit": None,
        "_retry_after": None,
        "_search_id": None,
    }
    if isinstance(obj, APIError):
        state.update(
            _type=None,
            _status_code=0,
            _request_ids=(),
            _ray_ids=(),
            _attempts=0,
            _idempotency_key=None,
            _content_type=None,
            _body_excerpt=None,
            _extra={},
        )
    elif isinstance(obj, SearchOutcomeUnknownError):
        state.update(
            _idempotency_key=None,
            _search_inputs=SearchInputs(
                terms=(),
                language=None,
                region=None,
                depth=None,
                fresh=None,
                notify_webhooks=None,
                coordinates=None,
            ),
            _first_sent_at=dt.datetime.fromtimestamp(0, tz=dt.UTC),
            _retry_before=dt.datetime.fromtimestamp(0, tz=dt.UTC),
            _attempts=0,
            _request_ids=(),
            _ray_ids=(),
        )
    for name, value in state.items():
        setattr(obj, name, value)
    return obj


def error_json(error: AlsoAskedError) -> str:
    """Serialise an error's public fields without its cause (test and conformance helper).

    Args:
        error: The error.

    Returns:
        The result.
    """
    fields: dict[str, object] = {
        "class": type(error).__name__,
        "message": error.message,
        "retryable": error.retryable,
        "requestId": error.request_id,
        "rayId": error.ray_id,
        "credits": error.credits,
        "rateLimit": None
        if error.rate_limit is None
        else {
            "limit": error.rate_limit.limit,
            "remaining": error.rate_limit.remaining,
            "resetAt": error.rate_limit.reset_at.isoformat(),
        },
        "retryAfter": error.retry_after,
        "searchId": error.search_id,
    }
    if isinstance(error, APIError):
        fields.update(
            type=error.type,
            statusCode=error.status_code,
            requestIds=error.request_ids,
            rayIds=error.ray_ids,
            attempts=error.attempts,
            idempotencyKey=error.idempotency_key,
            contentType=error.content_type,
            bodyExcerpt=error.body_excerpt,
        )
    return json.dumps(fields, sort_keys=True, default=str)
