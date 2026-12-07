"""The error classes (plan section 2.5).

Every class extends ``AlsoAskedError``; classes for API responses extend ``APIError``. The fields
are read-only properties. A class's fields include its parents' fields.
"""

import datetime as dt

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


class AlsoAskedError(Exception):
    """The base of every error the SDK raises.

    Catch it to handle every SDK error in one place. The stack's own exception, if any, is only
    ``__cause__``; it is never kept in an attribute, because it holds the request headers.
    """

    @property
    def message(self) -> str:
        """The message. It never contains the API key or the webhook signing key.

        Raises:
            NotImplementedError: Always; this is the signature-only stub.
        """
        raise NotImplementedError

    @property
    def retryable(self) -> bool:
        """Whether sending this exact call again is safe.

        Raises:
            NotImplementedError: Always; this is the signature-only stub.
        """
        raise NotImplementedError

    @property
    def request_id(self) -> str | None:
        """The last ``X-Request-Id`` seen, or ``None`` when no response had one.

        Raises:
            NotImplementedError: Always; this is the signature-only stub.
        """
        raise NotImplementedError

    @property
    def ray_id(self) -> str | None:
        """The last Cloudflare Ray ID seen, or ``None``.

        Raises:
            NotImplementedError: Always; this is the signature-only stub.
        """
        raise NotImplementedError

    @property
    def credits(self) -> int | None:
        """The account's credits from the last response's header, or ``None``.

        Raises:
            NotImplementedError: Always; this is the signature-only stub.
        """
        raise NotImplementedError

    @property
    def rate_limit(self) -> RateLimit | None:
        """The rate limit from the last response's headers, or ``None``.

        Raises:
            NotImplementedError: Always; this is the signature-only stub.
        """
        raise NotImplementedError

    @property
    def retry_after(self) -> float | None:
        """The last response's ``Retry-After`` in seconds, or ``None``.

        Raises:
            NotImplementedError: Always; this is the signature-only stub.
        """
        raise NotImplementedError

    @property
    def search_id(self) -> str | None:
        """The search ID when the call was waiting on a known search, or ``None``.

        Raises:
            NotImplementedError: Always; this is the signature-only stub.
        """
        raise NotImplementedError


class ConfigurationError(AlsoAskedError):
    """The configuration is invalid, so nothing was sent.

    A bad API key, an unknown key prefix, an environment mismatch, a bad base URL or a blank
    webhook signing key. Raised at construction or before anything is sent. Never retryable.
    """


class InvalidArgumentError(AlsoAskedError):
    """A call argument failed a local check, so nothing was sent.

    For example empty ``terms``, a ``set`` of terms, NaN coordinates or a malformed search ID or
    idempotency key. Never retryable.
    """

    @property
    def argument(self) -> str:
        """The name of the argument that failed the local check.

        Raises:
            NotImplementedError: Always; this is the signature-only stub.
        """
        raise NotImplementedError


class APIError(AlsoAskedError):
    """An error response from the API, or any response the SDK has no more specific class for.

    Retryable for a 5xx except 525 and 526. An untyped 404 or 405 didn't come from the API: check
    the base URL and the method. An untyped 403 was blocked before it reached the API.
    """

    @property
    def type(self) -> str | None:
        """The error type from the body's ``status`` field, or ``None`` for an untyped body.

        Raises:
            NotImplementedError: Always; this is the signature-only stub.
        """
        raise NotImplementedError

    @property
    def status_code(self) -> int:
        """The HTTP status code of the last response.

        Raises:
            NotImplementedError: Always; this is the signature-only stub.
        """
        raise NotImplementedError

    @property
    def request_ids(self) -> tuple[str, ...]:
        """Every request ID seen, in order.

        Raises:
            NotImplementedError: Always; this is the signature-only stub.
        """
        raise NotImplementedError

    @property
    def ray_ids(self) -> tuple[str, ...]:
        """Every Ray ID seen, in order.

        Raises:
            NotImplementedError: Always; this is the signature-only stub.
        """
        raise NotImplementedError

    @property
    def attempts(self) -> int:
        """The number of attempts sent.

        Raises:
            NotImplementedError: Always; this is the signature-only stub.
        """
        raise NotImplementedError

    @property
    def idempotency_key(self) -> str | None:
        """The idempotency key the call sent, or ``None`` when it sent none.

        Raises:
            NotImplementedError: Always; this is the signature-only stub.
        """
        raise NotImplementedError

    @property
    def content_type(self) -> str | None:
        """The last response's ``Content-Type`` for an untyped body, or ``None``.

        Raises:
            NotImplementedError: Always; this is the signature-only stub.
        """
        raise NotImplementedError

    @property
    def body_excerpt(self) -> str | None:
        """A text excerpt of an untyped body, at most 500 code points, or ``None``.

        Raises:
            NotImplementedError: Always; this is the signature-only stub.
        """
        raise NotImplementedError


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
        """The response's ``Allow`` header, or ``None``.

        Raises:
            NotImplementedError: Always; this is the signature-only stub.
        """
        raise NotImplementedError


class ValidationError(APIError):
    """The server rejected an input (``validation``, 422), with the fields in ``field_errors``.

    Its name is also used by pydantic, Django and jsonschema, so catch it as
    ``alsoasked.ValidationError``. Never retryable.
    """

    @property
    def field_errors(self) -> tuple[FieldError, ...]:
        """The fields the server rejected, with wire field names; empty when absent.

        Raises:
            NotImplementedError: Always; this is the signature-only stub.
        """
        raise NotImplementedError


class IdempotencyKeyMismatchError(APIError):
    """The idempotency key was already used for a different search (``idempotency_key_mismatch``).

    Resend with the same terms in the same order and the same options, or use a new key.
    Never retryable.
    """


class RateLimitError(APIError):
    """The rate limit was reached (``rate_limit_exceeded``, or any 429).

    ``retry_after`` says how long to wait. Retryable.
    """

    @property
    def page(self) -> int | None:
        """The page to resume ``iterate_searches`` from, or ``None`` outside it.

        Raises:
            NotImplementedError: Always; this is the signature-only stub.
        """
        raise NotImplementedError


class ServerError(APIError):
    """The API failed with a typed ``internal_server`` error (500).

    The request that got it created no charged search, or had its incomplete terms set to
    ``error`` and refunded. Retryable.
    """


class UnexpectedResponseError(AlsoAskedError):
    """A 3xx response, or a complete 2xx body that isn't JSON or doesn't decode.

    The SDK never follows redirects. Never retryable.
    """

    @property
    def status_code(self) -> int:
        """The HTTP status code of the last response.

        Raises:
            NotImplementedError: Always; this is the signature-only stub.
        """
        raise NotImplementedError

    @property
    def request_ids(self) -> tuple[str, ...]:
        """Every request ID seen, in order.

        Raises:
            NotImplementedError: Always; this is the signature-only stub.
        """
        raise NotImplementedError

    @property
    def ray_ids(self) -> tuple[str, ...]:
        """Every Ray ID seen, in order.

        Raises:
            NotImplementedError: Always; this is the signature-only stub.
        """
        raise NotImplementedError

    @property
    def attempts(self) -> int:
        """The number of attempts sent.

        Raises:
            NotImplementedError: Always; this is the signature-only stub.
        """
        raise NotImplementedError

    @property
    def idempotency_key(self) -> str | None:
        """The idempotency key the call sent, or ``None`` when it sent none.

        Raises:
            NotImplementedError: Always; this is the signature-only stub.
        """
        raise NotImplementedError

    @property
    def content_type(self) -> str | None:
        """The last response's ``Content-Type`` for an untyped body, or ``None``.

        Raises:
            NotImplementedError: Always; this is the signature-only stub.
        """
        raise NotImplementedError

    @property
    def body_excerpt(self) -> str | None:
        """A text excerpt of an untyped body, at most 500 code points, or ``None``.

        Raises:
            NotImplementedError: Always; this is the signature-only stub.
        """
        raise NotImplementedError

    @property
    def location(self) -> str | None:
        """The ``Location`` of a 3xx response, or ``None``.

        Raises:
            NotImplementedError: Always; this is the signature-only stub.
        """
        raise NotImplementedError


class APIConnectionError(AlsoAskedError):
    """No response arrived after the retries, or a 2xx body was cut off.

    A connect, reset or TLS failure. The stack's exception is ``__cause__``. Retryable.
    """

    @property
    def request_ids(self) -> tuple[str, ...]:
        """Every request ID seen, in order.

        Raises:
            NotImplementedError: Always; this is the signature-only stub.
        """
        raise NotImplementedError

    @property
    def ray_ids(self) -> tuple[str, ...]:
        """Every Ray ID seen, in order.

        Raises:
            NotImplementedError: Always; this is the signature-only stub.
        """
        raise NotImplementedError

    @property
    def attempts(self) -> int:
        """The number of attempts sent.

        Raises:
            NotImplementedError: Always; this is the signature-only stub.
        """
        raise NotImplementedError

    @property
    def idempotency_key(self) -> str | None:
        """The idempotency key the call sent, or ``None`` when it sent none.

        Raises:
            NotImplementedError: Always; this is the signature-only stub.
        """
        raise NotImplementedError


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

    @property
    def idempotency_key(self) -> str:
        """The idempotency key to resend with.

        Raises:
            NotImplementedError: Always; this is the signature-only stub.
        """
        raise NotImplementedError

    @property
    def search_inputs(self) -> SearchInputs:
        """The terms and inputs as sent in the request body, never headers, for the resend.

        Raises:
            NotImplementedError: Always; this is the signature-only stub.
        """
        raise NotImplementedError

    @property
    def first_sent_at(self) -> dt.datetime:
        """When the first attempt was sent.

        Raises:
            NotImplementedError: Always; this is the signature-only stub.
        """
        raise NotImplementedError

    @property
    def retry_before(self) -> dt.datetime:
        """The time to resend by: 24 hours after the first attempt.

        Raises:
            NotImplementedError: Always; this is the signature-only stub.
        """
        raise NotImplementedError

    @property
    def attempts(self) -> int:
        """The number of attempts sent.

        Raises:
            NotImplementedError: Always; this is the signature-only stub.
        """
        raise NotImplementedError

    @property
    def request_ids(self) -> tuple[str, ...]:
        """Every request ID seen, in order.

        Raises:
            NotImplementedError: Always; this is the signature-only stub.
        """
        raise NotImplementedError

    @property
    def ray_ids(self) -> tuple[str, ...]:
        """Every Ray ID seen, in order.

        Raises:
            NotImplementedError: Always; this is the signature-only stub.
        """
        raise NotImplementedError


class SearchWaitTimeoutError(AlsoAskedError):
    """``wait_timeout`` or ``deadline`` passed while the search was still running.

    The search is still running: call ``wait_for_search(error.search_id)`` to keep waiting, and
    don't perform it again. Never retryable.
    """

    @property
    def last_search(self) -> Search | None:
        """The last search seen while waiting, or ``None``.

        Raises:
            NotImplementedError: Always; this is the signature-only stub.
        """
        raise NotImplementedError

    @property
    def idempotency_key(self) -> str | None:
        """The idempotency key the call sent, or ``None`` when it sent none.

        Raises:
            NotImplementedError: Always; this is the signature-only stub.
        """
        raise NotImplementedError


class SearchDeletedError(AlsoAskedError):
    """The search was deleted while waiting for it. Perform a new search to get results."""

    @property
    def idempotency_key(self) -> str | None:
        """The idempotency key the call sent, or ``None`` when it sent none.

        Raises:
            NotImplementedError: Always; this is the signature-only stub.
        """
        raise NotImplementedError


class WebhookVerificationError(AlsoAskedError):
    """A webhook event failed verification; answer the request with 401.

    ``reason`` says which check failed.
    """

    @property
    def reason(self) -> str:
        """Why verification failed, a raw string; compare it with ``WebhookVerificationReason``.

        Raises:
            NotImplementedError: Always; this is the signature-only stub.
        """
        raise NotImplementedError


class WebhookMalformedBodyError(AlsoAskedError):
    """An authentic webhook body that is empty, not a JSON object or can't be decoded.

    Answer the request with a 2xx and log it, because a retry rebuilds the same body.
    """


class WebhookBodyTooLargeError(AlsoAskedError):
    """A webhook body read went past its body cap; answer the request with 413 and log it."""

    @property
    def max_body_bytes(self) -> int:
        """The body cap in bytes that the read went past.

        Raises:
            NotImplementedError: Always; this is the signature-only stub.
        """
        raise NotImplementedError
