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
    seconds: float | None
    monotonic: Callable[[], float]
    end: float | None = None

    def __post_init__(self) -> None:
        self.end = None if self.seconds is None else self.monotonic() + max(0.0, self.seconds)

    def remaining(self) -> float | None:
        if self.end is None:
            return None
        return max(0.0, self.end - self.monotonic())

    def expired(self) -> bool:
        remaining = self.remaining()
        return remaining is not None and remaining <= 0.0


@dataclass(slots=True)
class SearchState:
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
    status: int
    request_ids: tuple[str, ...]
    ray_ids: tuple[str, ...]
    attempts: int
    arrived_at: float

    def header(self, name: str) -> str | None: ...

    def identifier(self, name: str) -> str | None: ...


class CallOptions(TypedDict, total=False):
    body: dict[str, object] | None
    idempotency_key: str | None
    request_timeout: float | None
    max_retries: int | None
    max_retry_wait: float | None
    timeout_is_default: bool | None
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
        if self.first_attempt_unbounded_by_wait and attempt <= 1:
            return None
        return self.wait_deadline

    def record(self, response: ResponseLike) -> None:
        request_id = response.identifier("X-Request-Id")
        ray_id = response.identifier("CF-Ray")
        if request_id:
            self.request_ids.append(request_id)
        if ray_id:
            self.ray_ids.append(ray_id)

    def mark_ambiguous(self) -> None:
        if self.is_post:
            self.ambiguous = True
            if self.search_state is not None:
                self.search_state.ambiguous = True

    def mark_async(self) -> None:
        if self.search_state is not None and self.ambiguous:
            self.search_state.async_retry = True
