"""The response models (plan sections 2.1 and 2.4).

Every model is a frozen, slotted dataclass. Enum-valued fields keep the raw string the server sent;
compare them with the constants in ``SearchStatus``, ``QueryStatus`` and the other enums. Lists are
tuples, and a null list on the wire decodes to an empty tuple. Unknown fields are ignored.
"""

import dataclasses
import datetime as dt
from collections.abc import Iterator
from typing import final

from alsoasked._enums import SearchStatus

__all__ = [
    "Account",
    "Coordinates",
    "FieldError",
    "Query",
    "RateLimit",
    "ResponseMeta",
    "Result",
    "Search",
    "SearchInputs",
    "SearchPage",
    "SearchSummary",
    "WebhookEvent",
]

_COMPLETE_STATUSES = frozenset({SearchStatus.SUCCESS, SearchStatus.NO_RESULTS, SearchStatus.ERROR})
_RUNNING_STATUSES = frozenset(
    {SearchStatus.QUEUEING, SearchStatus.PENDING, SearchStatus.RUNNING, SearchStatus.FETCHING}
)


@final
@dataclasses.dataclass(frozen=True, slots=True, kw_only=True)
class Coordinates:
    """A point that localises a search, as an input and on ``Search.coordinates``.

    Pass it as the ``coordinates`` input of ``perform_search`` and ``start_search``. NaN and
    infinite values raise ``InvalidArgumentError`` naming ``coordinates``; the server checks the
    ranges.

    Attributes:
        latitude: The latitude in degrees, from -90 to 90.
        longitude: The longitude in degrees, from -180 to 180.
    """

    latitude: float
    longitude: float


@final
@dataclasses.dataclass(frozen=True, slots=True, kw_only=True)
class SearchInputs:
    """The terms and inputs ``POST /search`` sent, on ``SearchOutcomeUnknownError.search_inputs``.

    It holds what the request body carried, never headers. Pass it back with the error's
    ``idempotency_key`` to get the search without paying twice; an input the call didn't set is
    ``None`` and stays unset::

        try:
            search = client.perform_search(["coffee", "tea"], language=alsoasked.Language.EN)
        except alsoasked.SearchOutcomeUnknownError as error:
            inputs = error.search_inputs
            search = client.perform_search(
                inputs.terms,
                language=inputs.language,
                region=inputs.region,
                depth=inputs.depth,
                fresh=inputs.fresh,
                notify_webhooks=inputs.notify_webhooks,
                coordinates=inputs.coordinates,
                idempotency_key=error.idempotency_key,
            )

    Resend before ``error.retry_before``, with the terms in the same order.

    Attributes:
        terms: The terms in the order sent; one term is a tuple of one.
        language: The language code sent, or ``None`` when the call didn't set it.
        region: The region code sent, or ``None`` when the call didn't set it.
        depth: The depth sent, or ``None`` when the call didn't set it.
        fresh: The ``fresh`` input sent, or ``None`` when the call didn't set it.
        notify_webhooks: The ``notify_webhooks`` input sent, or ``None`` when the call didn't
            set it.
        coordinates: The coordinates sent, or ``None`` when the call didn't set them.
    """

    terms: tuple[str, ...]
    language: str | None
    region: str | None
    depth: int | None
    fresh: bool | None
    notify_webhooks: bool | None
    coordinates: Coordinates | None


@final
@dataclasses.dataclass(frozen=True, slots=True, kw_only=True)
class RateLimit:
    """The rate limit from a response's ``X-RateLimit-*`` headers.

    It is absent (``None``) wherever any of the three headers is missing; it is never zero-filled.

    Attributes:
        limit: The number of requests allowed in the window.
        remaining: The number of requests left in the window.
        reset_at: When the window ends. It isn't a retry time; for that, read ``retry_after``
            on a ``RateLimitError``.
    """

    limit: int
    remaining: int
    reset_at: dt.datetime


@final
@dataclasses.dataclass(frozen=True, slots=True, kw_only=True)
class ResponseMeta:
    """What a response's headers say about the request, on ``meta`` of every returned object.

    It is excluded from equality, and objects parsed from webhook events have none. For
    ``perform_search`` and ``wait_for_search`` it is the last response's, with
    ``idempotency_key`` and ``replayed`` carried over from the POST.

    Attributes:
        request_id: The response's ``X-Request-Id``, an opaque string; ``None`` when the
            response had none (for example an edge response).
        ray_id: The response's ``CF-Ray``, or ``None``.
        credits: The account's credits after the request, from the response header, or ``None``.
        rate_limit: The rate limit from the ``X-RateLimit-*`` headers, or ``None``.
        idempotency_key: The idempotency key sent with ``POST /search``; ``None`` on other calls.
        replayed: ``True`` when the server returned the search already created under the key
            (``Idempotent-Replayed: true``).
    """

    request_id: str | None
    ray_id: str | None
    credits: int | None
    rate_limit: RateLimit | None
    idempotency_key: str | None
    replayed: bool


@final
@dataclasses.dataclass(frozen=True, slots=True, kw_only=True)
class FieldError:
    """One entry of a ``ValidationError``'s ``field_errors``.

    Attributes:
        field: The wire name of the field the server rejected, for example ``terms.0``, or
            ``None``.
        message: The server's message for the field.
    """

    field: str | None
    message: str


@final
@dataclasses.dataclass(frozen=True, slots=True, kw_only=True)
class Result:
    """One question in a query's results tree.

    Attributes:
        question: The question the result answers.
        position: The question's position in the tree, one index per level.
        answer_excerpt: The answer's excerpt, or ``None``.
        answer_href: The URL of the answer's page, or ``None``.
        answer_page_title: The title of the answer's page, or ``None``.
        ai_overview: Whether the answer is an AI Overview.
        ai_overview_hrefs: The URLs an AI Overview answer cites.
        ai_overview_page_titles: The titles of the pages an AI Overview answer cites.
        results: The child questions, in order.
    """

    question: str
    position: tuple[int, ...]
    answer_excerpt: str | None
    answer_href: str | None
    answer_page_title: str | None
    ai_overview: bool
    ai_overview_hrefs: tuple[str, ...]
    ai_overview_page_titles: tuple[str, ...]
    results: tuple["Result", ...]

    def results_depth_first(self) -> Iterator["Result"]:
        """Return this result's descendants in pre-order, not including this result.

        Yields:
            Result: Each child, grandchild and so on, each before its children.

        Examples:
            >>> for descendant in result.results_depth_first():
            ...     print(descendant.question)
        """
        for child in self.results:
            yield child
            yield from child.results_depth_first()


@final
@dataclasses.dataclass(frozen=True, slots=True, kw_only=True)
class Query:
    """The results of one term of a search.

    Match queries to your terms by ``term``, not by position: the server trims each term and
    merges terms that are equal after trimming, so a search can have fewer queries than terms.

    Attributes:
        term: The term as the server stored it, with whitespace and invisible characters
            removed from its start and end. Trim your terms the same way before matching.
        status: The query's status, a raw string; compare it with ``QueryStatus``.
        language_fallback: Whether the server fell back to another language, or ``None``.
        region_fallback: Whether the server fell back to another region, or ``None``.
        results: The top-level questions. ``status`` and ``is_success`` are the only signals
            for why the tuple is empty, and a successful query can still have none.
    """

    term: str
    status: str
    language_fallback: bool | None
    region_fallback: bool | None
    results: tuple[Result, ...]

    @property
    def is_success(self) -> bool:
        """Whether ``status`` is ``success``. It doesn't mean there is at least one result.

        Examples:
            >>> query.is_success
            True
        """
        return self.status == "success"

    def results_depth_first(self) -> Iterator[Result]:
        """Return every result in the query's tree in pre-order, so one loop prints them all.

        Yields:
            Result: Every result, each before its children.

        Examples:
            >>> for result in query.results_depth_first():
            ...     print(result.question)
        """
        for result in self.results:
            yield result
            yield from result.results_depth_first()


@final
@dataclasses.dataclass(frozen=True, slots=True, kw_only=True)
class Search:
    """A search, as ``get_search``, ``perform_search`` and webhook events return it.

    A deleted search has ``is_deleted`` set, ``id``, ``created_at`` and ``updated_at`` (the
    deletion time), and ``None`` or empty values elsewhere.

    Attributes:
        id: The search ID.
        language: The language code, a raw string; compare it with ``Language``.
        region: The region code, a raw string; compare it with ``Region``.
        coordinates: The coordinates the search used, or ``None``.
        status: The search's status, a raw string; compare it with ``SearchStatus``.
        deleted: Whether the search was deleted.
        depth: The depth of the results tree, or ``None``.
        cached: Whether the results came from stored results, or ``None``.
        created_at: When the search was created.
        updated_at: When the search last changed (for a deleted search, the deletion time).
        cached_at: When the stored results were fetched, or ``None``.
        queries: One query per unique term. ``is_complete`` and ``is_deleted`` say why it may be
            empty.
        meta: The response metadata, or ``None`` for a search parsed from a webhook event.
    """

    id: str
    language: str | None
    region: str | None
    coordinates: Coordinates | None
    status: str | None
    deleted: bool
    depth: int | None
    cached: bool | None
    created_at: dt.datetime
    updated_at: dt.datetime
    cached_at: dt.datetime | None
    queries: tuple[Query, ...]
    meta: ResponseMeta | None = dataclasses.field(default=None, compare=False)
    _queries_present: bool = dataclasses.field(default=True, repr=False, compare=False, init=True)

    @property
    def is_complete(self) -> bool:
        """Whether the search is complete: ``success``, ``no_results`` or ``error``.

        For a status this SDK version doesn't know, it is true when the server sent the
        queries, the same rule ``wait_for_search`` stops on.

        Examples:
            >>> search.is_complete
            True
        """
        if self.status in _COMPLETE_STATUSES:
            return True
        if self.status in _RUNNING_STATUSES:
            return False
        return self._queries_present

    @property
    def is_deleted(self) -> bool:
        """Whether the search was deleted.

        Examples:
            >>> search.is_deleted
            False
        """
        return self.deleted

    def results_depth_first(self) -> Iterator[Result]:
        """Return every result of every query in pre-order, so one loop prints every question.

        Yields:
            Result: Every result, query by query, each before its children.

        Examples:
            >>> for result in search.results_depth_first():
            ...     print(result.question)
        """
        for query in self.queries:
            yield from query.results_depth_first()


@final
@dataclasses.dataclass(frozen=True, slots=True, kw_only=True)
class SearchSummary:
    """One item of the search history, from ``list_searches`` and ``iterate_searches``.

    The API reference calls this schema ``Search``. It has the terms but no queries; call
    ``get_search`` for the results. Deleted searches appear too, with ``is_deleted`` set.

    Attributes:
        id: The search ID.
        language: The language code, a raw string; compare it with ``Language``.
        region: The region code, a raw string; compare it with ``Region``.
        coordinates: The coordinates the search used, or ``None``.
        status: The search's status, a raw string; compare it with ``SearchStatus``.
        deleted: Whether the search was deleted.
        depth: The depth of the results tree, or ``None``.
        cached: Whether the results came from stored results, or ``None``.
        created_at: When the search was created.
        updated_at: When the search last changed (for a deleted search, the deletion time).
        cached_at: When the stored results were fetched, or ``None``.
        terms: The terms, in order.
    """

    id: str
    language: str | None
    region: str | None
    coordinates: Coordinates | None
    status: str | None
    deleted: bool
    depth: int | None
    cached: bool | None
    created_at: dt.datetime
    updated_at: dt.datetime
    cached_at: dt.datetime | None
    terms: tuple[str, ...]

    @property
    def is_deleted(self) -> bool:
        """Whether the search was deleted.

        Examples:
            >>> summary.is_deleted
            False
        """
        return self.deleted


@final
@dataclasses.dataclass(frozen=True, slots=True, kw_only=True)
class SearchPage:
    """One page of the search history, from ``list_searches``.

    Attributes:
        results: The searches on this page, newest first.
        total: The number of searches in the history.
        page: The page number.
        meta: The response metadata; its ``rate_limit`` paces a long walk.
    """

    results: tuple[SearchSummary, ...]
    total: int
    page: int
    meta: ResponseMeta = dataclasses.field(compare=False)


@final
@dataclasses.dataclass(frozen=True, slots=True, kw_only=True)
class Account:
    """The account the API key belongs to, from ``get_account``.

    Its repr leaves out ``email`` and ``name``.

    Attributes:
        id: The account ID.
        name: The account holder's name.
        email: The account's email address.
        plan_type: The plan, a raw string; compare it with ``PlanType``.
        credits: The spendable total: ``plan_credits`` plus ``pay_as_you_go_credits``.
        plan_credits: The plan's credits, the wire field ``web_credits``.
        pay_as_you_go_credits: The pay-as-you-go credits, the wire field ``api_credits``.
        credits_reset_at: When the plan's credits next reset.
        registered_at: When the account was registered.
        meta: The response metadata.
    """

    id: str
    name: str = dataclasses.field(repr=False)
    email: str = dataclasses.field(repr=False)
    plan_type: str
    credits: int
    plan_credits: int
    pay_as_you_go_credits: int
    credits_reset_at: dt.datetime
    registered_at: dt.datetime
    meta: ResponseMeta = dataclasses.field(compare=False)


@final
@dataclasses.dataclass(frozen=True, slots=True, kw_only=True)
class WebhookEvent:
    """A verified webhook event, from ``verify_webhook``.

    Dedupe on ``event_id`` and process idempotently on ``search.id`` plus ``search.status``.
    Branch on ``search.status``, never on ``type``.

    Attributes:
        event_id: The event ID, the same on every retry; ``None`` for a v1 body.
        format: The body format, a raw string; compare it with ``WebhookFormat``.
        type: The event type from the signed body, a raw string compared with
            ``WebhookEventType``; ``None`` for a v1 body.
        environment: ``live`` or ``sandbox`` from the signed body, compared with
            ``Environment``; ``None`` for a v1 body. Ignore events from the other environment.
        search: The search, the same type ``get_search`` returns, with no ``meta``.
    """

    event_id: str | None
    format: str
    type: str | None
    environment: str | None
    search: Search
