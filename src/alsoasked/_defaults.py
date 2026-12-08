"""The SDK's defaults, matching ``contract/defaults.json`` (plan section 2.6)."""

from typing import Final

REQUEST_TIMEOUT_SYNC_POST: Final[float] = 130.0
REQUEST_TIMEOUT_OTHER: Final[float] = 30.0
MAX_RETRIES: Final[int] = 2
MAX_RETRY_WAIT: Final[float] = 60.0
WAIT_TIMEOUT: Final[float] = 1200.0
BACKOFF_BASE: Final[float] = 1.0
BACKOFF_CAP: Final[float] = 8.0
CONFLICT_MINIMUM_WAIT: Final[float] = 1.0
CONFLICT_INTERVAL_CAP: Final[float] = 30.0
START_SEARCH_CONFLICT_BUDGET: Final[float] = 15.0
BODY_INACTIVITY_LIMIT: Final[float] = 30.0
SERVER_SYNCHRONOUS_WAIT: Final[float] = 90.0
ASYNC_FIRST_MARGIN: Final[float] = 10.0
POLL_GAPS: Final[tuple[float, ...]] = (5.0, 10.0, 20.0, 40.0)
POLL_INTERVAL: Final[float] = 60.0
BODY_EXCERPT_LIMIT: Final[int] = 500
WEBHOOK_MAX_BODY_BYTES: Final[int] = 1073741824
WEBHOOK_TOLERANCE: Final[float] = 300.0
IDEMPOTENCY_KEY_RETENTION: Final[float] = 86400.0
IDEMPOTENCY_KEY_CLAIM_TIMEOUT: Final[float] = 360.0
ITERATE_SEARCHES_COUNT: Final[int] = 100
BODY_READ_CHUNK: Final[int] = 65536


def defaults_dump() -> dict[str, object]:
    """Return the values the conformance construction check compares with ``defaults.json``.

    Returns:
        The defaults keyed by their contract names.
    """
    return {
        "requestTimeout": {
            "synchronousPerformSearchPost": REQUEST_TIMEOUT_SYNC_POST,
            "other": REQUEST_TIMEOUT_OTHER,
        },
        "maxRetries": MAX_RETRIES,
        "maxRetryWait": MAX_RETRY_WAIT,
        "waitTimeout": WAIT_TIMEOUT,
        "backoffBase": BACKOFF_BASE,
        "backoffCap": BACKOFF_CAP,
        "retryAfterJitter": [0, 1],
        "conflictMinimumWait": CONFLICT_MINIMUM_WAIT,
        "conflictIntervalCap": CONFLICT_INTERVAL_CAP,
        "startSearchConflictBudget": START_SEARCH_CONFLICT_BUDGET,
        "bodyInactivityLimit": BODY_INACTIVITY_LIMIT,
        "serverSynchronousWait": SERVER_SYNCHRONOUS_WAIT,
        "asyncFirstMargin": ASYNC_FIRST_MARGIN,
        "pollGaps": list(POLL_GAPS),
        "pollInterval": POLL_INTERVAL,
        "bodyExcerptLength": BODY_EXCERPT_LIMIT,
        "webhookMaxBodyBytes": WEBHOOK_MAX_BODY_BYTES,
        "webhookTolerance": WEBHOOK_TOLERANCE,
        "idempotencyKeyRetention": IDEMPOTENCY_KEY_RETENTION,
        "idempotencyKeyClaimTimeout": IDEMPOTENCY_KEY_CLAIM_TIMEOUT,
        "iterateSearchesCount": ITERATE_SEARCHES_COUNT,
    }
