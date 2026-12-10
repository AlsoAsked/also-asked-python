"""Per-logical-request state shared by the sync and async drivers (plan section 2.6).

One ``_Call`` belongs to one logical request, so a shared client stays safe by construction: the
idempotency key is made once, the retry and conflict budgets live here, and the ambiguity marker
has one home.
"""

import datetime as dt
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Protocol

from alsoasked._defaults import MAX_RETRIES, MAX_RETRY_WAIT, REQUEST_TIMEOUT_OTHER
from alsoasked._messages import RequestIdentity
from alsoasked._models import ResponseMeta, Search, SearchInputs


@dataclass(slots=True)
class _Deadline:
    """An optional overall bound on a monotonic clock.

    Attributes:
        seconds: The configured bound, if any.
        monotonic: The monotonic clock.
        end: The monotonic time the bound expires, if any.
    """

    seconds: float | None
    monotonic: Callable[[], float]
    end: float | None = None

    def __post_init__(self) -> None:
        """Start the bound at creation."""
        self.end = None if self.seconds is None else self.monotonic() + max(0.0, self.seconds)

    def remaining(self) -> float | None:
        """Seconds left, or ``None`` when there is no bound.

        Returns:
            The remaining seconds.
        """
        if self.end is None:
            return None
        return max(0.0, self.end - self.monotonic())

    def expired(self) -> bool:
        """Whether the bound has passed.

        Returns:
            True once no time remains.
        """
        remaining = self.remaining()
        return remaining is not None and remaining <= 0.0


@dataclass(slots=True)
class _SearchState:
    """Mutable state for one search call's POST and subsequent wait.

    Attributes:
        idempotency_key: The key the POST sends.
        search_inputs: The original search inputs.
        first_sent_at: When the POST was first sent.
        search_id: The search the POST created, once known.
        ambiguous: Whether a POST may have created and charged a search.
        conflict_seen: Whether a 409 was seen.
        conflict_budget_exhausted: Whether the 409 budget ended the call.
        replayed: Whether the server replayed an existing search.
        last_search: The latest search resource.
        last_meta: The latest response metadata.
        last_identity: The request that got the call's last response or attempt, once one was sent.
        async_first: Whether the first POST uses ``async: true``.
        async_retry: Whether a retried POST must use ``async: true``.
    """

    idempotency_key: str | None
    search_inputs: SearchInputs
    first_sent_at: dt.datetime
    search_id: str | None = None
    ambiguous: bool = False
    conflict_seen: bool = False
    conflict_budget_exhausted: bool = False
    replayed: bool = False
    last_search: Search | None = None
    last_meta: ResponseMeta | None = None
    last_identity: RequestIdentity | None = None
    async_first: bool = False
    async_retry: bool = False


class ResponseLike(Protocol):
    """The response attributes the engine reads.

    Attributes:
        status: The HTTP status.
        request_ids: The x-request-id values.
        ray_ids: The Ray ID values.
        attempts: The attempt number that produced the response.
        arrived_at: When the response arrived.
    """

    status: int
    request_ids: tuple[str, ...]
    ray_ids: tuple[str, ...]
    attempts: int
    arrived_at: float

    def header(self, name: str) -> str | None:
        """Return the first header value, case-insensitively.

        Args:
            name: The header name.

        Returns:
            The value, or ``None`` when absent.
        """


@dataclass(slots=True)
class _Call:
    """One logical request's mutable state.

    Attributes:
        method: The HTTP method.
        path: The request path.
        is_post: Whether this is POST /search.
        poll: Whether this is a wait-for-search poll.
        body: The JSON body, if any.
        idempotency_key: The key this call sends, if any.
        request_timeout: The per-attempt bound to the response headers.
        timeout_is_default: Whether ``request_timeout`` is the client default.
        max_retries: The retry budget for no-response, 5xx and 429 attempts.
        max_retry_wait: The longest 429 sleep.
        search_state: The search call's state, if this is part of a search.
        search_id: The search being waited on, if known.
        async_decider: Decides whether a retry sends ``async``.
        conflict_deadline: The 409 budget bound.
        wait_deadline: The wait-timeout bound.
        deadline: The overall call bound, sync only.
        delete_search_id: The search a DELETE targets.
        request_ids: Every request ID seen.
        ray_ids: Every Ray ID seen.
        attempt_number: Attempts sent.
        retry_number: Retries used from the no-response/5xx/429 budget.
        conflict_attempt: 409 attempts seen.
        last_failure_retryable: Whether an earlier attempt was lost or failed other than by 429.
        ambiguous: Whether an attempt may have created and charged a search.
        last_attempt_at: When the last attempt was sent, as wall-clock seconds.
        last_response_at: When the last response arrived, as wall-clock seconds.
    """

    method: str
    path: str
    is_post: bool = False
    poll: bool = False
    body: dict[str, object] | None = None
    idempotency_key: str | None = None
    request_timeout: float = REQUEST_TIMEOUT_OTHER
    timeout_is_default: bool = True
    max_retries: int = MAX_RETRIES
    max_retry_wait: float = MAX_RETRY_WAIT
    search_state: _SearchState | None = None
    search_id: str | None = None
    async_decider: Callable[[float], bool] | None = None
    conflict_deadline: _Deadline | None = None
    wait_deadline: _Deadline | None = None
    deadline: _Deadline | None = None
    delete_search_id: str | None = None
    request_ids: list[str] = field(default_factory=list)
    ray_ids: list[str] = field(default_factory=list)
    attempt_number: int = 0
    retry_number: int = 0
    conflict_attempt: int = 0
    last_failure_retryable: bool = False
    ambiguous: bool = False
    last_attempt_at: float | None = None
    last_response_at: float | None = None

    def identity(self) -> RequestIdentity:
        """Return the facts that identify this call's request in an error message.

        Returns:
            The identity.
        """
        return RequestIdentity(
            request_ids=tuple(self.request_ids),
            ray_ids=tuple(self.ray_ids),
            method=self.method,
            path=self.path,
            last_response_at=self.last_response_at,
            last_attempt_at=self.last_attempt_at,
        )

    def record(self, response: ResponseLike) -> None:
        """Record a response's request and Ray IDs.

        Args:
            response: A response with ``header``.
        """
        request_id = response.header("X-Request-Id")
        ray_id = response.header("CF-Ray")
        if request_id:
            self.request_ids.append(request_id)
        if ray_id:
            self.ray_ids.append(ray_id)

    def mark_ambiguous(self) -> None:
        """Mark the call and its search state as ambiguous."""
        if self.is_post:
            self.ambiguous = True
            if self.search_state is not None:
                self.search_state.ambiguous = True

    def mark_async(self) -> None:
        """Switch a retried POST to async mode once the outcome is unknown."""
        if self.search_state is not None and self.ambiguous:
            self.search_state.async_retry = True
