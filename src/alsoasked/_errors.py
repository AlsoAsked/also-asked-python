"""The error classes.

Every class extends ``AlsoAskedError``; classes for API responses extend ``APIError``. The fields
are plain attributes. A class's fields include its parents' fields. The stack's exception is only
``__cause__``, never an attribute.
"""

import datetime as dt
import sys
from typing import Required, TypedDict, Unpack, cast

if sys.version_info >= (3, 12):
    from typing import override  # pragma: no cover - 3.11 floor
else:
    from typing_extensions import override

from alsoasked._models import FieldError, RateLimit, Search, SearchInputs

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


def _resolve_request_id(request_id: str | None, request_ids: tuple[str, ...]) -> str | None:
    return request_id if request_id is not None else (request_ids[-1] if request_ids else None)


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
            message: The message the error carries.
            retryable: Whether sending this exact call again is safe.
            request_id: The last ``X-Request-Id`` seen, or ``None``.
            ray_id: The last Cloudflare Ray ID seen, or ``None``.
            credits: The account's credits from the last response's header.
            rate_limit: The rate limit from the last response's headers.
            retry_after: The last response's ``Retry-After`` in seconds.
            search_id: The search ID when the call was waiting on a known search.
            cause: The stack's exception, attached only as ``__cause__``.
        """
        super().__init__(message)
        self.message: str = message
        self.retryable: bool = retryable
        self.request_id: str | None = request_id
        self.ray_id: str | None = ray_id
        self.credits: int | None = credits
        self.rate_limit: RateLimit | None = rate_limit
        self.retry_after: float | None = retry_after
        self.search_id: str | None = search_id
        if cause is not None:
            self.__cause__: BaseException | None = cause

    @override
    def __reduce__(self) -> tuple[object, tuple[object, ...], dict[str, object]]:
        """Rebuild from the instance state; ``__cause__`` never travels with it.

        Returns:
            The class, its constructor-free argument, and the secret-free state.
        """
        return (_rebuild_error, (type(self), self.message), self.__getstate__())

    @override
    def __getstate__(self) -> dict[str, object]:
        """Return the instance state; the transport cause lives in ``__cause__``, not here.

        Returns:
            Every instance attribute.
        """
        return dict(cast("dict[str, object]", self.__dict__))

    @override
    def __setstate__(self, state: dict[str, object] | None) -> None:
        """Restore state written by ``__getstate__``.

        Args:
            state: The pickled state.
        """
        if state is None:
            return
        self.__dict__.update(state)
        Exception.__init__(self, self.message)

    @override
    def __str__(self) -> str:
        """Return the message, which never contains either secret.

        Returns:
            The message.
        """
        return self.message

    @override
    def __repr__(self) -> str:
        """Return a representation without secrets.

        Returns:
            The class name and the message.
        """
        return f"{type(self).__name__}({self.message!r})"


class ConfigurationError(AlsoAskedError):
    """The configuration is invalid, so nothing was sent.

    A bad API key, an unknown key prefix, an environment mismatch, a bad base URL or a blank
    webhook signing key. Raised at construction or before anything is sent. Never retryable.
    """

    def __init__(self, message: str) -> None:
        """Create a configuration error.

        Args:
            message: The message the error carries.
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
            argument: The name of the invalid argument.
            message: The message the error carries.
        """
        text = message if message is not None else f"Invalid argument {argument}."
        super().__init__(text, retryable=False)
        self.argument: str = argument


class APIError(AlsoAskedError):
    """An error response from the API, or any response the SDK has no more specific class for.

    Retryable for a 5xx except 525 and 526, unless ``perform_search`` raises it once its search
    exists. An untyped 404 or 405 didn't come from the API: check
    the base URL and the method. An untyped 403 was blocked before it reached the API.
    """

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
        allow: str | None = None,
        field_errors: tuple[FieldError, ...] = (),
    ) -> None:
        """Create an API error from the last response and the attempts before it.

        Args:
            message: The message the error carries.
            status_code: The HTTP status code of the last response.
            type: The error type from the body's ``status`` field.
            request_ids: Every request ID seen, in order.
            ray_ids: Every Ray ID seen, in order.
            attempts: The number of attempts sent.
            idempotency_key: The idempotency key the call sent.
            content_type: The last response's ``Content-Type`` for an untyped body.
            body_excerpt: A text excerpt of an untyped body.
            retryable: Whether sending this exact call again is safe.
            retry_after: The last response's ``Retry-After`` in seconds.
            request_id: The last ``X-Request-Id`` seen.
            ray_id: The last Cloudflare Ray ID seen.
            credits: The account's credits from the last response's header.
            rate_limit: The rate limit from the last response's headers.
            search_id: The search ID when the call was waiting on a known search.
            cause: The stack's exception, attached only as ``__cause__``.
            allow: The ``Allow`` header for a 405.
            field_errors: The rejected fields for a validation error.
        """
        super().__init__(
            message,
            retryable=retryable,
            request_id=_resolve_request_id(request_id, request_ids),
            ray_id=ray_id,
            credits=credits,
            rate_limit=rate_limit,
            retry_after=retry_after,
            search_id=search_id,
            cause=cause,
        )
        self.type: str | None = type
        self.status_code: int = status_code
        self.request_ids: tuple[str, ...] = tuple(request_ids)
        self.ray_ids: tuple[str, ...] = tuple(ray_ids)
        self.attempts: int = attempts
        self.idempotency_key: str | None = idempotency_key
        self.content_type: str | None = content_type
        self.body_excerpt: str | None = body_excerpt
        self.allow: str | None = allow
        self.field_errors: tuple[FieldError, ...] = field_errors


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


class ValidationError(APIError):
    """The server rejected an input (``validation``, 422), with the fields in ``field_errors``.

    Its name is also used by pydantic, Django and jsonschema, so catch it as
    ``alsoasked.ValidationError``. Never retryable.
    """


class IdempotencyKeyMismatchError(APIError):
    """The idempotency key was already used for a different search (``idempotency_key_mismatch``).

    Resend with the same terms in the same order and the same options, or use a new key.
    Never retryable.
    """


class _APIErrorFields(TypedDict, total=False):
    status_code: Required[int]
    type: str | None
    request_ids: tuple[str, ...]
    ray_ids: tuple[str, ...]
    attempts: int
    idempotency_key: str | None
    content_type: str | None
    body_excerpt: str | None
    retryable: bool
    retry_after: float | None
    request_id: str | None
    ray_id: str | None
    credits: int | None
    rate_limit: RateLimit | None
    search_id: str | None
    cause: BaseException | None
    allow: str | None
    field_errors: tuple[FieldError, ...]


class RateLimitError(APIError):
    """The rate limit was reached (``rate_limit_exceeded``, or any 429).

    ``retry_after`` says how long to wait. Retryable, unless ``perform_search`` raises it once its
    search exists.
    """

    def __init__(
        self,
        message: str,
        *,
        page: int | None = None,
        **kwargs: Unpack[_APIErrorFields],
    ) -> None:
        """Create a rate-limit error, optionally carrying the page to resume from.

        Args:
            message: The message the error carries.
            page: The page to resume ``iterate_searches`` from.
            **kwargs: The API error fields.
        """
        super().__init__(message, **kwargs)
        self.page: int | None = page


class ServerError(APIError):
    """The API failed with a typed ``internal_server`` error (500).

    The request that got it created no charged search, or had its incomplete terms set to
    ``error`` and refunded. Retryable, unless ``perform_search`` raises it once its search exists.
    """


class UnexpectedResponseError(AlsoAskedError):
    """A 3xx response, or a complete 2xx body that isn't JSON or doesn't decode.

    The SDK never follows redirects. Never retryable.
    """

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
            message: The message the error carries.
            status_code: The HTTP status code of the last response.
            request_ids: Every request ID seen, in order.
            ray_ids: Every Ray ID seen, in order.
            attempts: The number of attempts sent.
            idempotency_key: The idempotency key the call sent.
            content_type: The last response's ``Content-Type`` for an untyped body.
            body_excerpt: A text excerpt of an untyped body.
            location: The ``Location`` of a 3xx response.
            request_id: The last ``X-Request-Id`` seen.
            ray_id: The last Cloudflare Ray ID seen.
            credits: The account's credits from the last response's header.
            rate_limit: The rate limit from the last response's headers.
            retry_after: The last response's ``Retry-After`` in seconds.
            search_id: The search ID when the call was waiting on a known search.
            cause: The stack's exception, attached only as ``__cause__``.
        """
        super().__init__(
            message,
            retryable=False,
            request_id=_resolve_request_id(request_id, request_ids),
            ray_id=ray_id,
            credits=credits,
            rate_limit=rate_limit,
            retry_after=retry_after,
            search_id=search_id,
            cause=cause,
        )
        self.status_code: int = status_code
        self.request_ids: tuple[str, ...] = tuple(request_ids)
        self.ray_ids: tuple[str, ...] = tuple(ray_ids)
        self.attempts: int = attempts
        self.idempotency_key: str | None = idempotency_key
        self.content_type: str | None = content_type
        self.body_excerpt: str | None = body_excerpt
        self.location: str | None = location


class APIConnectionError(AlsoAskedError):
    """No response arrived after the retries, or a 2xx body was cut off.

    A connect, reset or TLS failure. The stack's exception is ``__cause__``. Retryable, unless
    ``perform_search`` raises it once its search exists.
    """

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
            message: The message the error carries.
            request_ids: Every request ID seen, in order.
            ray_ids: Every Ray ID seen, in order.
            attempts: The number of attempts sent.
            idempotency_key: The idempotency key the call sent.
            search_id: The search ID when the call was waiting on a known search.
            retryable: Whether sending this exact call again is safe.
            cause: The stack's exception, attached only as ``__cause__``.
            request_id: The last ``X-Request-Id`` seen.
            ray_id: The last Cloudflare Ray ID seen.
            credits: The account's credits from the last response's header.
            rate_limit: The rate limit from the last response's headers.
            retry_after: The last response's ``Retry-After`` in seconds.
        """
        super().__init__(
            message,
            retryable=retryable,
            request_id=_resolve_request_id(request_id, request_ids),
            ray_id=ray_id,
            credits=credits,
            rate_limit=rate_limit,
            retry_after=retry_after,
            search_id=search_id,
            cause=cause,
        )
        self.request_ids: tuple[str, ...] = tuple(request_ids)
        self.ray_ids: tuple[str, ...] = tuple(ray_ids)
        self.attempts: int = attempts
        self.idempotency_key: str | None = idempotency_key


class APITimeoutError(APIConnectionError):
    """A time limit expired with no response. Retryable, unless ``perform_search`` raises it.

    ``request_timeout``, the body inactivity limit or ``deadline`` expired. A call whose
    ``deadline`` had passed before its first attempt sent nothing and has ``attempts`` 0.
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
            message: The message the error carries.
            idempotency_key: The idempotency key to resend with.
            search_inputs: The terms and inputs as sent in the request body.
            first_sent_at: When the first attempt was sent.
            retry_before: The time to resend by: 24 hours after the first attempt.
            attempts: The number of attempts sent.
            request_ids: Every request ID seen, in order.
            ray_ids: Every Ray ID seen, in order.
            cause: The stack's exception, attached only as ``__cause__``.
            request_id: The last ``X-Request-Id`` seen.
            ray_id: The last Cloudflare Ray ID seen.
            credits: The account's credits from the last response's header.
            rate_limit: The rate limit from the last response's headers.
            retry_after: The last response's ``Retry-After`` in seconds.
            search_id: The search ID when the call was waiting on a known search.
        """
        super().__init__(
            message,
            retryable=False,
            request_id=_resolve_request_id(request_id, request_ids),
            ray_id=ray_id,
            credits=credits,
            rate_limit=rate_limit,
            retry_after=retry_after,
            search_id=search_id,
            cause=cause,
        )
        self.idempotency_key: str = idempotency_key
        self.search_inputs: SearchInputs = search_inputs
        self.first_sent_at: dt.datetime = first_sent_at
        self.retry_before: dt.datetime = retry_before
        self.request_ids: tuple[str, ...] = tuple(request_ids)
        self.ray_ids: tuple[str, ...] = tuple(ray_ids)
        self.attempts: int = attempts


class SearchWaitTimeoutError(AlsoAskedError):
    """``wait_timeout`` or ``deadline`` passed while the search was still running.

    The search is still running: call ``wait_for_search(error.search_id)`` to keep waiting, and
    don't perform it again. Never retryable.
    """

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
            message: The message the error carries.
            search_id: The search ID being waited on.
            last_search: The last search seen while waiting.
            idempotency_key: The idempotency key the call sent.
            request_ids: Every request ID seen, in order.
            ray_ids: Every Ray ID seen, in order.
            request_id: The last ``X-Request-Id`` seen.
            ray_id: The last Cloudflare Ray ID seen.
            credits: The account's credits from the last response's header.
            rate_limit: The rate limit from the last response's headers.
            retry_after: The last response's ``Retry-After`` in seconds.
        """
        super().__init__(
            message,
            retryable=False,
            request_id=_resolve_request_id(request_id, request_ids),
            ray_id=ray_id,
            credits=credits,
            rate_limit=rate_limit,
            retry_after=retry_after,
            search_id=search_id,
        )
        _ = ray_ids
        self.last_search: Search | None = last_search
        self.idempotency_key: str | None = idempotency_key


class SearchDeletedError(AlsoAskedError):
    """The search was deleted while waiting for it, or a replayed POST names a deleted search.

    Perform a new search with a new idempotency key to get results.
    """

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
        retry_after: float | None = None,
    ) -> None:
        """Create a deleted-search error.

        Args:
            message: The message the error carries.
            search_id: The deleted search ID.
            idempotency_key: The idempotency key the call sent.
            request_ids: Every request ID seen, in order.
            ray_ids: Every Ray ID seen, in order.
            request_id: The last ``X-Request-Id`` seen.
            ray_id: The last Cloudflare Ray ID seen.
            credits: The account's credits from the last response's header.
            rate_limit: The rate limit from the last response's headers.
            retry_after: The last response's ``Retry-After`` in seconds.
        """
        super().__init__(
            message,
            retryable=False,
            search_id=search_id,
            request_id=_resolve_request_id(request_id, request_ids),
            ray_id=ray_id,
            credits=credits,
            rate_limit=rate_limit,
            retry_after=retry_after,
        )
        _ = ray_ids
        self.idempotency_key: str | None = idempotency_key


class WebhookVerificationError(AlsoAskedError):
    """A webhook event failed verification; answer the request with 401.

    ``reason`` says which check failed.
    """

    def __init__(self, reason: str, message: str) -> None:
        """Create a verification error.

        Args:
            reason: Why verification failed.
            message: The message the error carries.
        """
        super().__init__(message, retryable=False)
        self.reason: str = reason


class WebhookMalformedBodyError(AlsoAskedError):
    """An authentic webhook body that is empty, not a JSON object or can't be decoded.

    Answer the request with a 2xx and log it, because a retry rebuilds the same body.
    """

    def __init__(self, message: str) -> None:
        """Create a malformed-body error.

        Args:
            message: The message the error carries.
        """
        super().__init__(message, retryable=False)


class WebhookBodyTooLargeError(AlsoAskedError):
    """A webhook body read went past its body cap; answer the request with 413 and log it.

    Nothing in this SDK raises it: ``verify_webhook`` takes the body as bytes, so it has no cap.
    The class exists because the contract names it for SDKs whose stream and request forms read
    the body.
    """

    def __init__(self, max_body_bytes: int) -> None:
        """Create a body-cap error.

        Args:
            max_body_bytes: The webhook body cap, in bytes.
        """
        super().__init__(
            f"The webhook body is larger than the {max_body_bytes} byte limit.", retryable=False
        )
        self.max_body_bytes: int = max_body_bytes


def _rebuild_error(cls: type[AlsoAskedError], message: str) -> AlsoAskedError:
    obj = cls.__new__(cls)
    Exception.__init__(obj, message)
    return obj
