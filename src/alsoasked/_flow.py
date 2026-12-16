"""The client steps the sync and asyncio clients share: building bodies and reading responses.

Nothing here performs I/O, so the two clients differ only in how they send and sleep.
"""

import dataclasses
from collections.abc import Callable
from typing import Literal, overload

from alsoasked._call import Deadline, SearchState
from alsoasked._codec import (
    DecodeError,
    decode_account,
    decode_page,
    decode_response_json,
    decode_search,
)
from alsoasked._defaults import ASYNC_FIRST_MARGIN, SERVER_SYNCHRONOUS_WAIT
from alsoasked._errors import InvalidArgumentError, SearchWaitTimeoutError, UnexpectedResponseError
from alsoasked._failures import deleted_error, unexpected_response_error, wait_timeout_error
from alsoasked._locales import Language, Region
from alsoasked._messages import (
    RequestIdentity,
    body_excerpt,
    decode_failure_message,
    redact_identity,
    redact_meta,
)
from alsoasked._models import (
    Account,
    Coordinates,
    ResponseMeta,
    Search,
    SearchInputs,
    SearchPage,
)
from alsoasked._response import Response, parse_retry_after


def response_json(response: Response) -> object:
    """Decode a response body as JSON.

    Args:
        response: The response the server sent.

    Returns:
        The decoded value.
    """
    return decode_response_json(response.body, response.unsupported_encoding)


def response_identity(
    response: Response, method: str, path: str, *, known_search_id: str | None = None
) -> RequestIdentity:
    """Identify the request a received response answered.

    Args:
        response: The response, with the IDs of its call's attempts.
        method: The HTTP method.
        path: The request path without its query.
        known_search_id: The search ``perform_search`` created, when the response is a poll's.

    Returns:
        The identity for the request-ID sentence.
    """
    return redact_identity(
        RequestIdentity(
            response.request_ids,
            response.ray_ids,
            method,
            path,
            last_response_at=response.arrived_at,
            known_search_id=known_search_id,
        ),
        response.secret,
    )


def unexpected_decode(
    response: Response,
    meta: ResponseMeta,
    *,
    method: str,
    path: str,
    cause: BaseException,
    key: str | None = None,
    resend_key: str | None = None,
    search_id: str | None = None,
    search_known: bool = False,
) -> UnexpectedResponseError:
    """Build the error for a 2xx body that doesn't decode.

    Args:
        response: The response the server sent.
        meta: The response's metadata.
        method: The HTTP method.
        path: The request path without its query.
        cause: The decoding error.
        key: The idempotency key of the call, if any.
        resend_key: The key of a POST whose earlier attempt had an unknown outcome, if so.
        search_id: The search the call waits for, if it is a poll.
        search_known: Whether the call is ``perform_search``, whose message then says the search
            was created.

    Returns:
        The error.
    """
    identity = response_identity(
        response, method, path, known_search_id=search_id if search_known else None
    )
    meta = redact_meta(meta, response.secret)
    return unexpected_response_error(
        decode_failure_message(
            response.status,
            identity,
            resend_key=resend_key,
            encoding=response.unsupported_encoding,
        ),
        status=response.status,
        identity=identity,
        meta=meta,
        attempts=response.attempts,
        key=key,
        content_type=response.display_header("Content-Type"),
        excerpt=body_excerpt(response.body, response.secret),
        retry_after=parse_retry_after(response, now=response.arrived_at),
        search_id=search_id,
        cause=cause,
    )


@overload
def decode_or_unexpected(
    response: Response, meta: ResponseMeta, kind: Literal["account"], *, method: str, path: str
) -> Account: ...
@overload
def decode_or_unexpected(
    response: Response, meta: ResponseMeta, kind: Literal["page"], *, method: str, path: str
) -> SearchPage: ...
@overload
def decode_or_unexpected(
    response: Response, meta: ResponseMeta, kind: Literal["search"], *, method: str, path: str
) -> Search: ...
def decode_or_unexpected(
    response: Response, meta: ResponseMeta, kind: str, *, method: str, path: str
) -> Account | SearchPage | Search:
    """Decode a successful body, turning any malformed 2xx into ``UnexpectedResponseError``.

    Args:
        response: The response the server sent.
        meta: The response's metadata.
        kind: ``account``, ``page`` or ``search``.
        method: The HTTP method.
        path: The request path without its query.

    Returns:
        The decoded model.

    Raises:
        UnexpectedResponseError: If the body doesn't decode.
    """  # noqa: DOC503 - ``unexpected_decode`` builds the error
    wire: object = None
    try:
        wire = response_json(response)
        if kind == "account":
            return decode_account(wire, meta=meta)
        if kind == "page":
            return decode_page(wire, meta=meta)
        return decode_search(wire, meta=meta)
    except (DecodeError, RecursionError) as exc:
        raise unexpected_decode(
            response,
            meta,
            method=method,
            path=path,
            cause=exc,
        ) from exc


def search_meta(meta: ResponseMeta, key: str | None, *, replayed: bool) -> ResponseMeta:
    """Return the metadata of a search call, with the key and the replay flag.

    Args:
        meta: The response's metadata.
        key: The idempotency key, if any.
        replayed: Whether the server replayed the POST's earlier response.

    Returns:
        The metadata.
    """
    return dataclasses.replace(meta, idempotency_key=key, replayed=replayed)


def started_search(
    response: Response,
    meta: ResponseMeta,
    state: SearchState,
    key: str,
    *,
    wait: bool,
) -> tuple[Search, bool]:
    """Read the response of ``POST /search`` and update the search state.

    Args:
        response: The response the server sent.
        meta: The response's metadata.
        state: The search state.
        key: The idempotency key the POST sent.
        wait: Whether the caller waits for the search to complete.

    Returns:
        The search, and whether the call is finished (so no wait follows).

    Raises:
        UnexpectedResponseError: If the body doesn't decode.
        SearchDeletedError: If the search was replayed deleted and the caller waits.
    """  # noqa: DOC503 - the error builders build the errors
    wire: object = None
    try:
        wire = response_json(response)
        search = decode_search(wire, meta=search_meta(meta, key, replayed=response.replayed))
    except (DecodeError, RecursionError) as exc:
        raise unexpected_decode(
            response,
            meta,
            method="POST",
            path="/search",
            cause=exc,
            key=key,
            resend_key=key if state.ambiguous else None,
        ) from exc
    retry_after = parse_retry_after(response, now=response.arrived_at)
    if search.is_deleted:
        if not wait:
            return search, True
        raise deleted_error(
            search.id,
            key=key,
            identity=response_identity(response, "POST", "/search"),
            meta=redact_meta(meta, response.secret),
            while_waiting=False,
            retry_after=retry_after,
        )
    state.search_id = search.id
    state.ambiguous = False
    state.last_meta = search.meta
    state.last_retry_after = retry_after
    state.last_search = search
    state.replayed = search.meta.replayed if search.meta is not None else False
    return search, not wait or search.is_complete


def polled_search(
    response: Response, meta: ResponseMeta, state: SearchState, search_id: str
) -> Search | None:
    """Read a poll's response and update the search state.

    Args:
        response: The poll's response.
        meta: The response's metadata.
        state: The search state.
        search_id: The search being waited on.

    Returns:
        The complete search, or ``None`` while it is still running.

    Raises:
        SearchDeletedError: If the search was deleted.
    """  # noqa: DOC503 - the error builders build the errors
    path = f"/search/{search_id}"
    key = state.idempotency_key
    meta = search_meta(meta, key, replayed=state.replayed)
    wire: object = None
    try:
        wire = response_json(response)
        search = decode_search(wire, meta=meta)
    except (DecodeError, RecursionError) as exc:
        raise unexpected_decode(
            response,
            meta,
            method="GET",
            path=path,
            cause=exc,
            key=key,
            search_id=search_id,
            search_known=state.performing,
        ) from exc
    state.last_search = search
    state.last_meta = meta
    state.last_retry_after = parse_retry_after(response, now=response.arrived_at)
    if search.is_deleted:
        raise deleted_error(
            search.id,
            key=key,
            identity=response_identity(response, "GET", path),
            meta=redact_meta(meta, response.secret),
            while_waiting=True,
            retry_after=state.last_retry_after,
        )
    if not search.is_complete:
        return None
    return search


def wait_timed_out(
    state: SearchState,
    search_id: str,
    *,
    not_sent: bool = False,
    secret: str | None = None,
) -> SearchWaitTimeoutError:
    """Build the error for a wait that outlived its bound.

    Args:
        state: The search state, holding the last request the call sent.
        search_id: The search that is still running.
        not_sent: Whether no request of this wait was sent before its bound passed.
        secret: The client's API key, scrubbed from error text.

    Returns:
        The error.
    """
    identity = state.last_identity
    if not_sent:
        identity = RequestIdentity(
            request_ids=(),
            ray_ids=(),
            method="GET",
            path=f"/search/{search_id}",
            not_sent=True,
        )
    if identity is not None:
        identity = redact_identity(identity, secret)
    meta = None if not_sent or state.last_meta is None else redact_meta(state.last_meta, secret)
    return wait_timeout_error(
        search_id,
        key=state.idempotency_key,
        last_search=None if not_sent else state.last_search,
        identity=identity,
        meta=meta,
        retry_after=None if not_sent else state.last_retry_after,
    )


def check_depth(depth: int | None) -> None:
    """Reject a depth that isn't an integer.

    Args:
        depth: The depth, if any.

    Raises:
        InvalidArgumentError: If it isn't an integer.
    """
    if depth is not None and (isinstance(depth, bool) or not isinstance(depth, int)):  # pyright: ignore[reportUnnecessaryIsInstance]
        msg = "depth must be an integer from 1 to 3."
        raise InvalidArgumentError("depth", msg)


def check_page_count(page: int | None, count: int | None) -> None:
    """Reject a page or count that isn't an integer.

    Args:
        page: The page, if any.
        count: The count, if any.

    Raises:
        InvalidArgumentError: If either isn't an integer.
    """
    if page is not None and (
        isinstance(page, bool) or not isinstance(page, int)  # pyright: ignore[reportUnnecessaryIsInstance]
    ):
        msg = "page must be an integer."
        raise InvalidArgumentError("page", msg)
    if count is not None and (
        isinstance(count, bool) or not isinstance(count, int)  # pyright: ignore[reportUnnecessaryIsInstance]
    ):
        msg = "count must be an integer."
        raise InvalidArgumentError("count", msg)


def async_decider(deadline: Deadline, wait_deadline: Deadline) -> Callable[[float], bool]:
    """Return the function that decides whether a POST asks for an asynchronous search.

    Args:
        deadline: The call's overall bound.
        wait_deadline: The wait-timeout bound.

    Returns:
        The decider, given the attempt's effective timeout.
    """

    def decide(effective_timeout: float) -> bool:
        remaining = [effective_timeout, wait_deadline.remaining(), deadline.remaining()]
        return any(
            value is not None and value < SERVER_SYNCHRONOUS_WAIT + ASYNC_FIRST_MARGIN
            for value in remaining
        )

    return decide


def bounded_sleep(gap: float, deadline: Deadline, wait_deadline: Deadline) -> float:
    """Shorten a poll gap to the time left before a bound.

    Args:
        gap: The poll gap.
        deadline: The call's overall bound.
        wait_deadline: The wait-timeout bound.

    Returns:
        The gap, or the shortest remaining time.
    """
    remaining = [
        value for value in (deadline.remaining(), wait_deadline.remaining()) if value is not None
    ]
    return min(gap, *remaining) if remaining else gap


def search_body(
    terms: tuple[str, ...],
    *,
    language: Language | str | None,
    region: Region | str | None,
    depth: int | None,
    fresh: bool | None,
    notify_webhooks: bool | None,
    coordinates: Coordinates | None,
) -> tuple[dict[str, object], SearchInputs]:
    """Build the ``POST /search`` body and the inputs as sent.

    Args:
        terms: The validated terms.
        language: The language, if any.
        region: The region, if any.
        depth: The depth, if any.
        fresh: Whether to skip the cache, if set.
        notify_webhooks: Whether to notify webhooks, if set.
        coordinates: The coordinates, if any.

    Returns:
        The JSON body and the ``SearchInputs``.
    """
    body: dict[str, object] = {"terms": list(terms)}
    if language is not None:
        body["language"] = str(language)
    if region is not None:
        body["region"] = str(region)
    if depth is not None:
        body["depth"] = depth
    if fresh is not None:
        body["fresh"] = fresh
    if notify_webhooks is not None:
        body["notify_webhooks"] = notify_webhooks
    if coordinates is not None:
        body["latitude"] = coordinates.latitude
        body["longitude"] = coordinates.longitude
    inputs = SearchInputs(
        terms=terms,
        language=None if language is None else str(language),
        region=None if region is None else str(region),
        depth=depth,
        fresh=fresh,
        notify_webhooks=notify_webhooks,
        coordinates=coordinates,
    )
    return body, inputs
