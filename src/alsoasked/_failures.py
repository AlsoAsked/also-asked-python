"""Builders for the errors more than one code path raises, so each is written once.

The engine, the transport and both clients raise the same outcome-unknown, wait-timeout, deleted
and undecodable-response errors; every one is built here from the same inputs.
"""

import datetime as dt

from alsoasked._call import SearchState
from alsoasked._defaults import IDEMPOTENCY_KEY_RETENTION
from alsoasked._errors import (
    AlsoAskedError,
    SearchDeletedError,
    SearchOutcomeUnknownError,
    SearchWaitTimeoutError,
    UnexpectedResponseError,
)
from alsoasked._messages import (
    RequestIdentity,
    deleted_message,
    outcome_unknown_message,
    wait_timeout_message,
)
from alsoasked._models import ResponseMeta, Search


def forbid_resend(error: AlsoAskedError) -> None:
    """Make an error of ``perform_search`` not retryable once its search exists.

    Calling ``perform_search`` again makes a new key and so a second search; the way on is
    ``wait_for_search``. The error keeps its class, type, status and other fields.

    Args:
        error: The error ``perform_search`` is about to raise from its wait.
    """
    error._retryable = False  # noqa: SLF001  # pyright: ignore[reportPrivateUsage]


def outcome_unknown_error(
    state: SearchState,
    *,
    attempts: int,
    identity: RequestIdentity,
    meta: ResponseMeta | None,
    retry_after: float | None,
    cause: BaseException | None,
) -> SearchOutcomeUnknownError:
    """Build the error for a POST whose outcome is unknown.

    Args:
        state: The search state.
        attempts: The attempts sent.
        identity: The request the error belongs to.
        meta: The last response's metadata, if a response arrived.
        retry_after: The last response's Retry-After, if any.
        cause: The error that left the outcome unknown.

    Returns:
        The error.

    Raises:
        RuntimeError: If the state belongs to a wait on a known search, which has no POST.
    """
    if state.idempotency_key is None or state.search_inputs is None:  # pragma: no cover
        msg = "an unknown outcome needs the POST's key and inputs"
        raise RuntimeError(msg)
    return SearchOutcomeUnknownError(
        outcome_unknown_message(
            key=state.idempotency_key,
            first_sent_at=state.first_sent_at,
            conflict=state.conflict_budget_exhausted,
            attempts=attempts,
            identity=identity,
        ),
        idempotency_key=state.idempotency_key,
        search_inputs=state.search_inputs,
        first_sent_at=state.first_sent_at,
        retry_before=state.first_sent_at + dt.timedelta(seconds=IDEMPOTENCY_KEY_RETENTION),
        attempts=attempts,
        request_ids=identity.request_ids,
        ray_ids=identity.ray_ids,
        cause=cause,
        request_id=meta.request_id if meta else None,
        ray_id=meta.ray_id if meta else None,
        credits=meta.credits if meta else None,
        rate_limit=meta.rate_limit if meta else None,
        retry_after=retry_after,
        search_id=state.search_id,
    )


def wait_timeout_error(
    search_id: str,
    *,
    key: str | None,
    last_search: Search | None,
    identity: RequestIdentity | None,
    meta: ResponseMeta | None,
    retry_after: float | None = None,
) -> SearchWaitTimeoutError:
    """Build the error for a wait that outlived its bound.

    Args:
        search_id: The search that is still running.
        key: The idempotency key of the call, if any.
        last_search: The last search resource seen.
        identity: The request the error belongs to, or ``None`` when no request was sent.
        meta: The last response's metadata, if any.
        retry_after: The last response's Retry-After, if any.

    Returns:
        The error.
    """
    return SearchWaitTimeoutError(
        wait_timeout_message(search_id, identity),
        search_id=search_id,
        last_search=last_search,
        idempotency_key=key,
        request_ids=identity.request_ids if identity else (),
        ray_ids=identity.ray_ids if identity else (),
        request_id=meta.request_id if meta else None,
        ray_id=meta.ray_id if meta else None,
        credits=meta.credits if meta else None,
        rate_limit=meta.rate_limit if meta else None,
        retry_after=retry_after,
    )


def deleted_error(
    search_id: str,
    *,
    key: str | None,
    identity: RequestIdentity,
    meta: ResponseMeta,
    while_waiting: bool,
    retry_after: float | None = None,
) -> SearchDeletedError:
    """Build the error for a search that is deleted.

    Args:
        search_id: The deleted search.
        key: The idempotency key of the call, if any.
        identity: The request the error belongs to.
        meta: The response's metadata.
        while_waiting: Whether the search was deleted during a wait, not replayed deleted.
        retry_after: The response's ``Retry-After``, if any.

    Returns:
        The error.
    """
    return SearchDeletedError(
        deleted_message(search_id, identity, while_waiting=while_waiting),
        search_id=search_id,
        idempotency_key=key,
        request_ids=identity.request_ids,
        ray_ids=identity.ray_ids,
        request_id=meta.request_id,
        ray_id=meta.ray_id,
        credits=meta.credits,
        rate_limit=meta.rate_limit,
        retry_after=retry_after,
    )


def unexpected_response_error(
    message: str,
    *,
    status: int,
    identity: RequestIdentity,
    meta: ResponseMeta,
    attempts: int,
    key: str | None,
    content_type: str | None,
    excerpt: str,
    location: str | None = None,
    retry_after: float | None = None,
    search_id: str | None = None,
    cause: BaseException | None = None,
) -> UnexpectedResponseError:
    """Build the error for a response the SDK can't use.

    Args:
        message: The message, built with the request-ID sentence.
        status: The HTTP status.
        identity: The request the error belongs to.
        meta: The response's metadata.
        attempts: The attempts sent.
        key: The idempotency key of the call, if any.
        content_type: The response's Content-Type.
        excerpt: The body excerpt.
        location: The Location header of a redirect.
        retry_after: The response's Retry-After, if any.
        search_id: The search the call concerns, if known.
        cause: The decoding error, if any.

    Returns:
        The error.
    """
    return UnexpectedResponseError(
        message,
        status_code=status,
        request_ids=identity.request_ids,
        ray_ids=identity.ray_ids,
        attempts=attempts,
        idempotency_key=key,
        content_type=content_type,
        body_excerpt=excerpt,
        location=location,
        request_id=meta.request_id,
        ray_id=meta.ray_id,
        credits=meta.credits,
        rate_limit=meta.rate_limit,
        retry_after=retry_after,
        search_id=search_id,
        cause=cause,
    )
