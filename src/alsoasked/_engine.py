"""The sans-IO retry engine (plan section 2.6).

The engine is written once. It yields ``Send`` and ``Sleep`` effects and receives ``Sent`` and
``Slept`` results, so the sync and async HTTP drivers only perform I/O. The retry budget, the 409
conflict budget, the deadline bounds, the response-class policy and the error construction live
here, so the two drivers cannot drift.
"""

import datetime as dt
from collections.abc import Callable, Generator
from dataclasses import dataclass
from http import HTTPStatus
from typing import Final, Literal, NoReturn, final

from alsoasked._call import (
    ResponseLike,
    _Call,  # pyright: ignore[reportPrivateUsage]
    _SearchState,  # pyright: ignore[reportPrivateUsage]
)
from alsoasked._defaults import IDEMPOTENCY_KEY_RETENTION, REQUEST_TIMEOUT_OTHER
from alsoasked._errors import (
    APIConnectionError,
    APITimeoutError,
    SearchOutcomeUnknownError,
    SearchWaitTimeoutError,
)
from alsoasked._messages import request_suffix, rfc3339
from alsoasked._models import ResponseMeta
from alsoasked._policy import Done, Raise, Retry, backoff, bounded_delay, classify


@dataclass(frozen=True, slots=True)
class Send:
    """Send one attempt.

    Attributes:
        body: The JSON body to send.
        timeout: The per-phase timeout in seconds.
    """

    body: dict[str, object] | None
    timeout: float


@dataclass(frozen=True, slots=True)
class Sleep:
    """Sleep before the next attempt.

    Attributes:
        seconds: The bounded sleep.
    """

    seconds: float


@dataclass(frozen=True, slots=True)
class Sent:
    """The result of one attempt.

    Attributes:
        response: The response, or ``None`` when no complete response arrived.
        timed_out: Whether the attempt ended in a timeout.
        error: The transport exception, if any.
        sent_at: When the attempt was sent.
        confirmed_deleted: Whether a DELETE's confirmation GET proved the delete.
    """

    response: ResponseLike | None
    timed_out: bool
    error: BaseException | None
    sent_at: float
    confirmed_deleted: bool = False


@dataclass(frozen=True, slots=True)
class Slept:
    """The result of a sleep effect."""


Effect = Send | Sleep
Cause = Sent | Slept
_RETRIED: Final = True


@final
class Engine:
    """Run one logical request through the retry policy."""

    def __init__(
        self,
        call: _Call,
        *,
        now: Callable[[], float],
        draw: Callable[[], float],
        typed_status: Callable[[ResponseLike], str | None],
        retry_after: Callable[[ResponseLike], float | None],
        meta: Callable[[ResponseLike, str | None], ResponseMeta],
        raise_response_error: Callable[[ResponseLike], NoReturn],
    ) -> None:
        """Create an engine.

        Args:
            call: The call state.
            now: The wall clock.
            draw: A random value in [0, 1).
            typed_status: Reads the body's ``status`` field.
            retry_after: Parses the response's Retry-After.
            meta: Builds response metadata.
            raise_response_error: Raises the contract's error for a response.
        """
        self.call: _Call = call
        self.now: Callable[[], float] = now
        self.draw: Callable[[], float] = draw
        self._typed_status: Callable[[ResponseLike], str | None] = typed_status
        self._retry_after: Callable[[ResponseLike], float | None] = retry_after
        self._meta: Callable[[ResponseLike, str | None], ResponseMeta] = meta
        self._raise_response_error: Callable[[ResponseLike], NoReturn] = raise_response_error

    def run(self) -> Generator[Effect, Cause, tuple[ResponseLike, ResponseMeta]]:
        """Drive the request to a result or raise the contract's error.

        Yields:
            Effect: ``Send`` and ``Sleep`` effects.

        Returns:
            The successful response and its metadata.

        Raises:
            TypeError: If a driver returns anything other than ``Sent``.
        """
        call = self.call
        while True:
            self._raise_if_bounded()
            call.attempt_number += 1
            sent = yield self._send_effect()
            if not isinstance(sent, Sent):
                msg = "the driver must return Sent"
                raise TypeError(msg)
            response = sent.response
            if response is not None:
                call.record(response)
                if call.search_state is not None:
                    call.search_state.last_request_ids = tuple(call.request_ids)
                    call.search_state.last_ray_ids = tuple(call.ray_ids)
                outcome = yield from self._handle_response(sent, response)
                if outcome is True:
                    continue
                if outcome is not None:
                    return outcome
            yield from self._retry_connection(sent, response)

    def _handle_response(
        self, sent: Sent, response: ResponseLike
    ) -> Generator[Effect, Cause, tuple[ResponseLike, ResponseMeta] | Literal[True] | None]:
        """Handle a response that arrived, complete or with a broken body.

        Args:
            sent: The attempt result.
            response: The response.

        Yields:
            Effect: A ``Sleep`` effect before the next attempt.

        Returns:
            The successful result, ``True`` when the policy already retried, or ``None`` when the
            attempt produced no complete response.
        """
        if sent.error is None:
            if sent.confirmed_deleted:
                self._finish(response)
                return response, self._meta(response, self.call.idempotency_key)
            action = self._classify(response)
            if isinstance(action, Done):
                self._finish(response)
                return response, self._meta(response, self.call.idempotency_key)
            if isinstance(action, Retry):
                yield from self._retry(action, response)
                return _RETRIED
            self._raise_response_error(response)
        if response.status >= HTTPStatus.BAD_REQUEST:
            action = self._classify(response)
            if isinstance(action, Retry):
                yield from self._retry(action, response)
                return _RETRIED
            self._raise_response_error(response)
        return None

    def _retry_connection(
        self, sent: Sent, response: ResponseLike | None
    ) -> Generator[Effect, Cause, None]:
        """Handle an attempt that produced no complete response.

        Args:
            sent: The attempt result.
            response: The partial response, if any.

        Yields:
            Effect: A ``Sleep`` effect before the next attempt.
        """
        call = self.call
        call.mark_ambiguous()
        call.last_failure_retryable = True
        self._raise_if_bounded()
        if call.retry_number >= call.max_retries:
            self._raise_connection(sent)
        call.retry_number += 1
        sleep, cut = bounded_delay(
            backoff(call.retry_number, self.draw()),
            [call.deadline, call.conflict_deadline, call.wait_deadline],
        )
        yield Sleep(sleep)
        if cut:
            self._raise_deadline_expired(response)
        call.mark_async()

    # -- effects -------------------------------------------------------------

    def _send_effect(self) -> Send:
        call = self.call
        limits = [
            remaining
            for bound in (call.deadline, call.wait_deadline)
            if bound is not None and (remaining := bound.remaining()) is not None
        ]
        remaining = max(0.0, min(limits)) if limits else None
        timeout = (
            call.request_timeout if remaining is None else min(call.request_timeout, remaining)
        )
        timeout = max(0.001, timeout)
        body = call.body
        if call.is_post and call.search_state is not None:
            state = call.search_state
            async_value = state.async_retry or state.async_first
            if call.async_decider is not None and not async_value:
                async_value = call.async_decider(timeout)
            body = {**(body or {}), "async": async_value}
            if async_value and call.timeout_is_default:
                timeout = min(timeout, REQUEST_TIMEOUT_OTHER)
        return Send(body=body, timeout=timeout)

    def _classify(self, response: ResponseLike) -> Done | Retry | Raise:
        call = self.call
        return classify(
            response.status,
            typed_status=self._typed_status(response),
            is_post=call.is_post,
            poll=call.poll,
            retry_after=self._retry_after(response),
            retry_number=call.retry_number + 1,
            conflict_attempt=call.conflict_attempt + 1,
            max_retry_wait=call.max_retry_wait,
            draw=self.draw,
        )

    # -- retries -------------------------------------------------------------

    def _retry(self, action: Retry, response: ResponseLike) -> Generator[Effect, Cause, None]:
        call = self.call
        call.last_failure_retryable = not action.rate_limited
        if action.ambiguous:
            call.mark_ambiguous()
            call.mark_async()
        if action.conflict:
            call.conflict_attempt += 1
            if call.search_state is not None:
                call.search_state.conflict_seen = True
                if call.conflict_deadline is not None and call.conflict_deadline.expired():
                    call.search_state.conflict_budget_exhausted = True
        elif call.poll and action.rate_limited:
            pass
        else:
            call.retry_number += 1
            if call.retry_number > call.max_retries:
                self._raise_response_error(response)
        sleep, cut = bounded_delay(
            action.delay,
            [call.deadline, call.conflict_deadline, call.wait_deadline],
        )
        yield Sleep(sleep)
        if cut:
            if action.conflict and call.search_state is not None:
                call.search_state.conflict_budget_exhausted = True
            self._raise_deadline_expired(response)

    # -- finishing and errors ------------------------------------------------

    def _finish(self, response: ResponseLike) -> None:
        call = self.call
        response.request_ids = tuple(call.request_ids)
        response.ray_ids = tuple(call.ray_ids)
        response.attempts = call.attempt_number
        if call.search_state is not None:
            call.search_state.last_request_ids = tuple(call.request_ids)
            call.search_state.last_ray_ids = tuple(call.ray_ids)

    def _raise_if_bounded(self) -> None:
        for bound in (self.call.deadline, self.call.wait_deadline):
            if bound is not None and bound.expired():
                self._raise_deadline_expired(None)

    def _raise_deadline_expired(self, response: ResponseLike | None) -> NoReturn:
        call = self.call
        if call.search_state is not None and (call.search_state.ambiguous or call.ambiguous):
            self._raise_outcome_unknown(response)
        known_id = call.search_id or (call.search_state.search_id if call.search_state else None)
        if known_id is not None:
            meta = self._meta(response, call.idempotency_key) if response is not None else None
            state_meta = call.search_state.last_meta if call.search_state else None
            effective = meta if meta is not None else state_meta
            message = (
                f"Search {known_id} is still running. "
                f'Call wait_for_search("{known_id}") to keep waiting; '
                "don't perform it again."
            )
            raise SearchWaitTimeoutError(
                message,
                search_id=known_id,
                last_search=call.search_state.last_search if call.search_state else None,
                idempotency_key=call.idempotency_key,
                request_ids=tuple(call.request_ids),
                ray_ids=tuple(call.ray_ids),
                request_id=effective.request_id if effective else None,
                ray_id=effective.ray_id if effective else None,
                credits=effective.credits if effective else None,
                rate_limit=effective.rate_limit if effective else None,
                retry_after=self._retry_after(response) if response is not None else None,
            )
        if response is not None and response.status == HTTPStatus.TOO_MANY_REQUESTS:
            self._raise_response_error(response)
        message = "The call's deadline passed before a response arrived."
        message += request_suffix(
            call.request_ids,
            call.ray_ids,
            method=call.method,
            path=call.path,
            last_response_at=response.arrived_at if response is not None else None,
            last_attempt_at=self.now(),
        )
        raise APITimeoutError(
            message,
            request_ids=tuple(call.request_ids),
            ray_ids=tuple(call.ray_ids),
            attempts=call.attempt_number,
            idempotency_key=call.idempotency_key,
            search_id=known_id,
        )

    def _raise_connection(self, sent: Sent) -> NoReturn:
        call = self.call
        if call.is_post and call.search_state is not None and call.ambiguous:
            error = APIConnectionError(
                "The request timed out."
                if sent.timed_out
                else "No response from the AlsoAsked API.",
                request_ids=tuple(call.request_ids),
                ray_ids=tuple(call.ray_ids),
                attempts=call.attempt_number,
                idempotency_key=call.idempotency_key,
                search_id=call.search_state.search_id,
                cause=sent.error,
            )
            self._raise_outcome_unknown(sent.response, cause=error)
        self._raise_connection_error(sent)

    def _raise_connection_error(self, sent: Sent) -> NoReturn:
        call = self.call
        cls = APITimeoutError if sent.timed_out else APIConnectionError
        message = (
            "The request timed out." if sent.timed_out else "No response from the AlsoAsked API."
        )
        response = sent.response
        meta = self._meta(response, call.idempotency_key) if response is not None else None
        message += request_suffix(
            call.request_ids,
            call.ray_ids,
            method=call.method,
            path=call.path,
            last_response_at=response.arrived_at if response is not None else None,
            last_attempt_at=sent.sent_at,
        )
        raise cls(
            message,
            request_ids=tuple(call.request_ids),
            ray_ids=tuple(call.ray_ids),
            attempts=call.attempt_number,
            idempotency_key=call.idempotency_key,
            search_id=call.search_id
            or (call.search_state.search_id if call.search_state else None),
            cause=sent.error,
            request_id=meta.request_id if meta else None,
            ray_id=meta.ray_id if meta else None,
            credits=meta.credits if meta else None,
            rate_limit=meta.rate_limit if meta else None,
        )

    def _raise_outcome_unknown(
        self, response: ResponseLike | None, *, cause: BaseException | None = None
    ) -> NoReturn:
        call = self.call
        state = call.search_state
        if state is None:  # pragma: no cover - only called for search calls
            msg = "outcome-unknown needs search state"
            raise RuntimeError(msg)
        retry_before = state.first_sent_at + dt.timedelta(seconds=IDEMPOTENCY_KEY_RETENTION)
        message = outcome_unknown_message(
            state=state,
            attempt_number=call.attempt_number,
            request_ids=tuple(call.request_ids),
            ray_ids=tuple(call.ray_ids),
            method=call.method,
            path=call.path,
            response=response,
            last_attempt_at=state.first_sent_at.timestamp() if response is None else None,
        )
        meta = self._meta(response, state.idempotency_key) if response is not None else None
        raise SearchOutcomeUnknownError(
            message,
            idempotency_key=state.idempotency_key or "",
            search_inputs=state.search_inputs,
            first_sent_at=state.first_sent_at,
            retry_before=retry_before,
            attempts=call.attempt_number,
            request_ids=tuple(call.request_ids),
            ray_ids=tuple(call.ray_ids),
            cause=cause,
            request_id=meta.request_id if meta else None,
            ray_id=meta.ray_id if meta else None,
            credits=meta.credits if meta else None,
            rate_limit=meta.rate_limit if meta else None,
            retry_after=self._retry_after(response) if response is not None else None,
            search_id=state.search_id,
        )


def outcome_unknown_message(
    *,
    state: _SearchState,
    attempt_number: int,
    request_ids: tuple[str, ...],
    ray_ids: tuple[str, ...],
    method: str,
    path: str,
    response: ResponseLike | None,
    last_attempt_at: float | None,
) -> str:
    """Build the outcome-unknown message used by the engine and the transport.

    Args:
        state: The search state.
        attempt_number: The attempts sent.
        request_ids: The request IDs seen.
        ray_ids: The Ray IDs seen.
        method: The HTTP method.
        path: The request path.
        response: The last response, if any.
        last_attempt_at: When the last attempt was sent, if no response arrived.

    Returns:
        The message with the safe-resend instruction and request-ID sentence.
    """
    retry_before = state.first_sent_at + dt.timedelta(seconds=IDEMPOTENCY_KEY_RETENTION)
    conflict = state.conflict_budget_exhausted
    if conflict:
        detail = (
            ": another request is still using the idempotency key. The search may have been "
            "created and charged. The key becomes usable again within 6 minutes."
        )
    else:
        detail = ". The search may have been created and charged."
    message = (
        f"No usable response from POST /search after {attempt_number} attempts{detail}"
        f" To get the search without paying twice, call "
        f'perform_search(terms, idempotency_key="{state.idempotency_key}") again before '
        f"{rfc3339(retry_before)}, with the same terms in the same order and the same options."
    )
    return message + request_suffix(
        request_ids,
        ray_ids,
        method=method,
        path=path,
        last_response_at=response.arrived_at if response is not None else None,
        last_attempt_at=last_attempt_at,
    )
