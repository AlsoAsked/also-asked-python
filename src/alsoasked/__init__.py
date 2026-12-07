"""The Python client for the AlsoAsked API v1.1.

Create a client with ``AlsoAskedClient.from_env()``, which reads ``ALSOASKED_API_KEY``, or
``AsyncAlsoAskedClient.from_env()`` for asyncio. Catch errors through the package namespace, for
example ``except alsoasked.ValidationError``, because other libraries use some of the same names.
"""

from alsoasked._async_client import AsyncAlsoAskedClient
from alsoasked._client import AlsoAskedClient
from alsoasked._enums import (
    Environment,
    PlanType,
    QueryStatus,
    SearchStatus,
    WebhookEventType,
    WebhookFormat,
    WebhookVerificationReason,
)
from alsoasked._errors import (
    AlsoAskedError,
    APIConnectionError,
    APIError,
    APITimeoutError,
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
    SearchDeletedError,
    SearchOutcomeUnknownError,
    SearchWaitTimeoutError,
    ServerError,
    UnexpectedResponseError,
    UnknownEndpointError,
    ValidationError,
    WebhookBodyTooLargeError,
    WebhookMalformedBodyError,
    WebhookVerificationError,
)
from alsoasked._locales import Language, Region
from alsoasked._models import (
    Account,
    Coordinates,
    FieldError,
    Query,
    RateLimit,
    ResponseMeta,
    Result,
    Search,
    SearchInputs,
    SearchPage,
    SearchSummary,
    WebhookEvent,
)
from alsoasked._webhooks import verify_webhook

__all__ = [
    "APIConnectionError",
    "APIError",
    "APITimeoutError",
    "Account",
    "AlsoAskedClient",
    "AlsoAskedError",
    "AsyncAlsoAskedClient",
    "AuthenticationError",
    "BadRequestError",
    "ConfigurationError",
    "Coordinates",
    "Environment",
    "FieldError",
    "IdempotencyKeyMismatchError",
    "InsufficientCreditsError",
    "InsufficientPlanError",
    "InvalidArgumentError",
    "Language",
    "MethodNotAllowedError",
    "NotFoundError",
    "PlanType",
    "Query",
    "QueryStatus",
    "RateLimit",
    "RateLimitError",
    "Region",
    "ResponseMeta",
    "Result",
    "Search",
    "SearchDeletedError",
    "SearchInputs",
    "SearchOutcomeUnknownError",
    "SearchPage",
    "SearchStatus",
    "SearchSummary",
    "SearchWaitTimeoutError",
    "ServerError",
    "UnexpectedResponseError",
    "UnknownEndpointError",
    "ValidationError",
    "WebhookBodyTooLargeError",
    "WebhookEvent",
    "WebhookEventType",
    "WebhookFormat",
    "WebhookMalformedBodyError",
    "WebhookVerificationError",
    "WebhookVerificationReason",
    "testing",
    "verify_webhook",
]

from alsoasked import testing as testing
