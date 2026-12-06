"""Constants for the API's string values (plan section 2.4).

Every enum-valued property of a model keeps the raw string the server sent, so its type never
changes when the server adds a value. These ``StrEnum`` classes are for comparison: each member
equals its string value, so ``search.status == SearchStatus.SUCCESS`` works on the raw string. A
``match`` on a status needs a default arm.
"""

import enum

__all__ = [
    "Environment",
    "PlanType",
    "QueryStatus",
    "SearchStatus",
    "WebhookEventType",
    "WebhookFormat",
    "WebhookVerificationReason",
]


class SearchStatus(enum.StrEnum):
    """The status of a search, as in ``Search.status`` and ``SearchSummary.status``.

    ``SUCCESS``, ``NO_RESULTS`` and ``ERROR`` are complete; the others mean the search is still
    running. Use ``Search.is_complete`` rather than listing them, because the server can add values.

    Attributes:
        QUEUEING: The search is waiting to be queued.
        PENDING: The search is queued.
        RUNNING: The search is running.
        FETCHING: The search is fetching results.
        ERROR: The search is complete and ended in an error.
        NO_RESULTS: The search is complete and found no results.
        SUCCESS: The search is complete. A query can still have the status ``error``.
    """

    QUEUEING = "queueing"
    PENDING = "pending"
    RUNNING = "running"
    FETCHING = "fetching"
    ERROR = "error"
    NO_RESULTS = "no_results"
    SUCCESS = "success"


class QueryStatus(enum.StrEnum):
    """The status of one term's query, as in ``Query.status``.

    Attributes:
        SUCCESS: The term's query succeeded. Its results can still be empty for older searches.
        NO_RESULTS: The term's query found no results.
        ERROR: The term's query failed.
    """

    SUCCESS = "success"
    NO_RESULTS = "no_results"
    ERROR = "error"


class PlanType(enum.StrEnum):
    """The account's plan, as in ``Account.plan_type``.

    Attributes:
        FREE: The free plan.
        BASIC: The Basic plan.
        LITE: The Lite plan.
        PRO: The Pro plan.
    """

    FREE = "free"
    BASIC = "basic"
    LITE = "lite"
    PRO = "pro"


class Environment(enum.StrEnum):
    """Live or sandbox, as in ``AlsoAskedClient.environment`` and ``WebhookEvent.environment``.

    Attributes:
        LIVE: The live API at https://alsoaskedapi.com/v1.1, used by ``aa-live-`` keys.
        SANDBOX: The sandbox API at https://sandbox.alsoaskedapi.com/v1.1, used by ``aa-sandbox-``
            keys.
    """

    LIVE = "live"
    SANDBOX = "sandbox"


class WebhookFormat(enum.StrEnum):
    """The body format of a webhook event, as in ``WebhookEvent.format``.

    Attributes:
        V1: A body from a search made through API v1, parsed best-effort.
        V1_1: A body from a search made through API v1.1.
    """

    V1 = "v1"
    V1_1 = "v1.1"


class WebhookEventType(enum.StrEnum):
    """The event type of a v1.1 webhook event, as in ``WebhookEvent.type``.

    Branch on ``event.search.status`` rather than on the event type.

    Attributes:
        SEARCH_CREATED: The search was created.
        SEARCH_STARTED: The search started.
        SEARCH_SUCCEEDED: The search is complete.
        SEARCH_FAILED: The search failed.
    """

    SEARCH_CREATED = "search_created"
    SEARCH_STARTED = "search_started"
    SEARCH_SUCCEEDED = "search_succeeded"
    SEARCH_FAILED = "search_failed"


class WebhookVerificationReason(enum.StrEnum):
    """Why a webhook event failed verification, as in ``WebhookVerificationError.reason``.

    Attributes:
        MISSING_HEADER: The signature or timestamp header is missing.
        INVALID_TIMESTAMP: The timestamp header isn't 1 to 12 ASCII digits.
        INVALID_SIGNATURE_FORMAT: The signature header isn't 96 hexadecimal characters.
        SIGNATURE_MISMATCH: The signature doesn't match. The usual cause is a body that was parsed
            and serialised again; pass the raw request body.
        TIMESTAMP_OUTSIDE_TOLERANCE: The event is authentic but more than 300 seconds old or ahead.
    """

    MISSING_HEADER = "missing_header"
    INVALID_TIMESTAMP = "invalid_timestamp"
    INVALID_SIGNATURE_FORMAT = "invalid_signature_format"
    SIGNATURE_MISMATCH = "signature_mismatch"
    TIMESTAMP_OUTSIDE_TOLERANCE = "timestamp_outside_tolerance"
