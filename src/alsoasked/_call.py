"""Per-logical-request state shared by the sync and async drivers.

One ``Call`` belongs to one logical request, so a shared client stays safe by construction: the
idempotency key is made once, the retry and conflict budgets live here, and the ambiguity marker
has one home.
"""

import datetime as dt
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Protocol, TypedDict

from alsoasked._defaults import MAX_RETRIES, MAX_RETRY_WAIT, REQUEST_TIMEOUT_OTHER
from alsoasked._messages import RequestIdentity
from alsoasked._models import ResponseMeta, Search, SearchInputs


@dataclass(slots=True)
class Deadline:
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
class SearchState:
    """Mutable state for one search call's POST and subsequent wait.

    Attributes:
        idempotency_key: The key the POST sends; ``None`` for a wait on a known search.
        search_inputs: The original search inputs; ``None`` for a wait on a known search.
        first_sent_at: When the POST was first sent.
        search_id: The search the POST created, once known.
        ambiguous: Whether a POST may have created and charged a search.
        conflict_budget_exhausted: Whether the 409 budget ended the call.
        last_response_conflict: Whether the request's last response was the typed
            ``idempotency_key_in_progress`` 409.
        replayed: Whether the server replayed an existing search.
        last_search: The latest search resource.
        last_meta: The latest response metadata.
        last_retry_after: The latest response's ``Retry-After`` in seconds, read as it arrived.
        last_identity: The request that got the call's last response or attempt, once one was sent.
        async_first: Whether the first POST uses ``async: true``.
        async_retry: Whether a retried POST must use ``async: true``.
        performing: Whether the call is ``perform_search`` waiting for its search, so that the
            error of a poll says the search exists and isn't retryable.
    """

    idempotency_key: str | None
    search_inputs: SearchInputs | None
    first_sent_at: dt.datetime
    search_id: str | None = None
    ambiguous: bool = False
    conflict_budget_exhausted: bool = False
    last_response_conflict: bool = False
    replayed: bool = False
    last_search: Search | None = None
    last_meta: ResponseMeta | None = None
    last_retry_after: float | None = None
    last_identity: RequestIdentity | None = None
    async_first: bool = False
    async_retry: bool = False
    performing: bool = False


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
        """Return a header's value, case-insensitively, when it occurs exactly once.

        Args:
            name: The header name.

        Returns:
            The value, or ``None`` when absent or repeated.
        """

    def identifier(self, name: str) -> str | None:
        """Return an ``X-Request-Id`` or ``CF-Ray`` value that holds no comma.

        Args:
            name: The header name.

        Returns:
            The value, or ``None`` when absent, repeated or joined.
        """


class CallOptions(TypedDict, total=False):
    """The per-request options a call site sets; every other ``Call`` field is transport state.

    Attributes:
        body: The JSON body.
        idempotency_key: The key the call sends as Idempotency-Key, if any.
        request_timeout: The per-attempt bound to headers; unset uses the client's setting or 30 s.
        max_retries: Overrides the configured retry budget.
        search_state: The search call's state.
        search_id: The search being waited on.
        is_post: Whether this is POST /search.
        async_decider: Decides whether a retry sends ``async``.
        poll: Whether this is a wait-for-search poll.
        conflict_deadline: The 409 budget bound.
        delete_search_id: The search a DELETE targets.
        wait_deadline: The wait-timeout bound.
        first_attempt_unbounded_by_wait: Whether the wait-timeout bound leaves the first
            attempt's time to headers and body read alone, as for ``wait_for_search``'s first GET.
    """

    body: dict[str, object] | None
    idempotency_key: str | None
    request_timeout: float | None
    max_retries: int | None
    search_state: SearchState | None
    search_id: str | None
    is_post: bool
    async_decider: Callable[[float], bool] | None
    poll: bool
    conflict_deadline: Deadline | None
    delete_search_id: str | None
    wait_deadline: Deadline | None
    first_attempt_unbounded_by_wait: bool


@dataclass(slots=True)
class Call:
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
        first_attempt_unbounded_by_wait: Whether ``wait_deadline`` leaves the first attempt alone.
        deadline: The overall call bound, sync only.
        delete_search_id: The search a DELETE targets.
        request_ids: Every request ID seen.
        ray_ids: Every Ray ID seen.
        attempt_number: Attempts sent.
        retry_number: Retries used from the no-response/5xx/429 budget.
        conflict_attempt: 409 attempts seen.
        rate_streak: The 429s in a row the latest attempt ended, for a poll's backoff.
        last_failure_retryable: Whether an earlier attempt was lost or failed other than by 429.
        ambiguous: Whether an attempt may have created and charged a search.
        last_attempt_at: When the last attempt was sent, as wall-clock seconds.
        last_response_at: When the last response arrived, as wall-clock seconds.
        last_response_meta: The metadata of the request's last response, whole or not, which an
            error without a response of its own carries.
        last_response_retry_after: That response's ``Retry-After`` in seconds, read as it arrived.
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
    search_state: SearchState | None = None
    search_id: str | None = None
    async_decider: Callable[[float], bool] | None = None
    conflict_deadline: Deadline | None = None
    wait_deadline: Deadline | None = None
    first_attempt_unbounded_by_wait: bool = False
    deadline: Deadline | None = None
    delete_search_id: str | None = None
    request_ids: list[str] = field(default_factory=list)
    ray_ids: list[str] = field(default_factory=list)
    attempt_number: int = 0
    retry_number: int = 0
    conflict_attempt: int = 0
    rate_streak: int = 0
    last_failure_retryable: bool = False
    ambiguous: bool = False
    last_attempt_at: float | None = None
    last_response_at: float | None = None
    last_response_meta: ResponseMeta | None = None
    last_response_retry_after: float | None = None

    def identity(self) -> RequestIdentity:
        """Return the facts that identify this call's request in an error message.

        Returns:
            The identity.
        """
        state = self.search_state
        known = state.search_id if self.poll and state is not None and state.performing else None
        return RequestIdentity(
            request_ids=tuple(self.request_ids),
            ray_ids=tuple(self.ray_ids),
            method=self.method,
            path=self.path.partition("?")[0],
            last_response_at=self.last_response_at,
            last_attempt_at=self.last_attempt_at,
            not_sent=self.attempt_number == 0,
            known_search_id=known,
        )

    def wait_bound(self, attempt: int) -> Deadline | None:
        """Return the wait-timeout bound of an attempt.

        ``wait_for_search``'s first GET isn't capped by the wait timeout: its first attempt's time
        to headers and body read answer only to the request timeout and the deadline.

        Args:
            attempt: The 1-based attempt number.

        Returns:
            The bound, or ``None`` when it doesn't apply to the attempt.
        """
        if self.first_attempt_unbounded_by_wait and attempt <= 1:
            return None
        return self.wait_deadline

    def record(self, response: ResponseLike) -> None:
        """Record a response's request and Ray IDs.

        Args:
            response: A response with ``header``.
        """
        request_id = response.identifier("X-Request-Id")
        ray_id = response.identifier("CF-Ray")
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
