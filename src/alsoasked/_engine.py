"""The sans-IO retry engine.

The engine is written once. It yields ``Send`` and ``Sleep`` effects and receives ``Sent`` and
``Slept`` results, so the sync and async HTTP drivers only perform I/O. The retry budget, the 409
conflict budget, the deadline bounds, the response-class policy and the error construction live
here, so the two drivers cannot drift.
"""

from collections.abc import Callable, Generator
from dataclasses import dataclass
from http import HTTPStatus
from typing import Final, Literal, NoReturn, final

from alsoasked._call import (
    Call,
    Deadline,
    ResponseLike,
)
from alsoasked._defaults import REQUEST_TIMEOUT_OTHER
from alsoasked._errors import (
    AlsoAskedError,
    APIConnectionError,
    APITimeoutError,
    SearchOutcomeUnknownError,
)
from alsoasked._failures import outcome_unknown_error, wait_timeout_error
from alsoasked._messages import redact_identity, redact_meta
from alsoasked._models import ResponseMeta
from alsoasked._policy import (
    Done,
    Raise,
    Retry,
    backoff,
    bounded_delay,
    classify,
    is_server_error,
)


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


def _no_draw() -> float:
    return 0.0


@final
class Engine:
    """Run one logical request through the retry policy."""

    def __init__(
        self,
        call: Call,
        *,
        now: Callable[[], float],
        draw: Callable[[], float],
        typed_status: Callable[[ResponseLike], str | None],
        retry_after: Callable[[ResponseLike], float | None],
        meta: Callable[[ResponseLike, str | None], ResponseMeta],
        raise_response_error: Callable[[ResponseLike], NoReturn],
        api_key: str = "",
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
            api_key: The client's API key, scrubbed from error text.
        """
        self.call: Call = call
        self.now: Callable[[], float] = now
        self.draw: Callable[[], float] = draw
        self._typed_status: Callable[[ResponseLike], str | None] = typed_status
        self._retry_after: Callable[[ResponseLike], float | None] = retry_after
        self._meta: Callable[[ResponseLike, str | None], ResponseMeta] = meta
        self._raise_response_error: Callable[[ResponseLike], NoReturn] = raise_response_error
        self._api_key: str = api_key
        self._last_sent: Sent | None = None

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
        last: ResponseLike | None = None
        while True:
            self._raise_if_bounded(last)
            call.attempt_number += 1
            sent = yield self._send_effect()
            if not isinstance(sent, Sent):
                msg = "the driver must return Sent"
                raise TypeError(msg)
            response = sent.response
            last = response
            self._last_sent = sent
            call.last_attempt_at = sent.sent_at
            call.rate_streak = (
                call.rate_streak + 1
                if response is not None and response.status == HTTPStatus.TOO_MANY_REQUESTS
                else 0
            )
            if response is not None:
                call.record(response)
                if call.is_post and call.search_state is not None:
                    call.search_state.last_response_conflict = (
                        response.status == HTTPStatus.CONFLICT
                        and self._typed_status(response) == "idempotency_key_in_progress"
                    )
                call.last_response_at = response.arrived_at
                meta = self._meta(response, call.idempotency_key)
                if response.identifier("CF-Ray") is None and meta.ray_id is not None:
                    call.ray_ids.append(meta.ray_id)
                call.last_response_meta = meta
                call.last_response_retry_after = self._retry_after(response)
                self._remember_identity()
                outcome = yield from self._handle_response(sent, response, meta)
                if outcome is True:
                    continue
                if outcome is not None:
                    return outcome
            self._remember_identity()
            yield from self._retry_connection(sent, response)

    def _handle_response(
        self, sent: Sent, response: ResponseLike, meta: ResponseMeta
    ) -> Generator[Effect, Cause, tuple[ResponseLike, ResponseMeta] | Literal[True] | None]:
        """Handle a response that arrived, complete or with a broken body.

        Args:
            sent: The attempt result.
            response: The response the server sent.
            meta: The response's metadata.

        Yields:
            Effect: A ``Sleep`` effect before the next attempt.

        Returns:
            The successful result, ``True`` when the policy already retried, or ``None`` when the
            attempt produced no complete response.
        """
        if sent.error is None:
            if sent.confirmed_deleted:
                self._finish(response)
                return response, meta
            action = self._classify(response)
            if isinstance(action, Done):
                self._finish(response)
                return response, meta
            if isinstance(action, Retry):
                yield from self._retry(action, response)
                return _RETRIED
            self._raise_response_error(response)
        if response.status >= HTTPStatus.MULTIPLE_CHOICES:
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
            [call.deadline, call.wait_deadline],
        )
        yield Sleep(sleep)
        if cut:
            self._raise_deadline_expired(response)
        call.mark_async()

    def _send_effect(self) -> Send:
        call = self.call
        limits = [
            remaining
            for bound in (call.deadline, call.wait_bound(call.attempt_number))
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
        draw = self.draw
        retry_spent = (
            call.retry_number >= call.max_retries
            and response.status != HTTPStatus.CONFLICT
            and not (call.poll and response.status == HTTPStatus.TOO_MANY_REQUESTS)
        )
        if retry_spent:
            # The attempt ends the call, so it draws no jitter; its delay is never slept.
            draw = _no_draw
        # A poll's 429 isn't a retry maxRetries covers, so its backoff counts its run of 429s.
        rate_limited_poll = call.poll and response.status == HTTPStatus.TOO_MANY_REQUESTS
        typed_status = None
        if call.is_post and (
            response.status == HTTPStatus.CONFLICT or is_server_error(response.status)
        ):
            typed_status = self._typed_status(response)
        return classify(
            response.status,
            typed_status=typed_status,
            is_post=call.is_post,
            poll=call.poll,
            retry_after=self._retry_after(response),
            retry_number=call.rate_streak if rate_limited_poll else call.retry_number + 1,
            conflict_attempt=call.conflict_attempt + 1,
            max_retry_wait=call.max_retry_wait,
            draw=draw,
        )

    def _retry(self, action: Retry, response: ResponseLike) -> Generator[Effect, Cause, None]:
        call = self.call
        if not action.rate_limited:
            call.last_failure_retryable = True
        if action.ambiguous:
            call.mark_ambiguous()
            call.mark_async()
        if action.conflict:
            self._spend_conflict()
        elif call.poll and action.rate_limited:
            pass
        else:
            call.retry_number += 1
            if call.retry_number > call.max_retries:
                self._raise_response_error(response)
        # Only a 409's sleep is cut at the conflict budget; 429 and backoff sleeps answer to
        # the wait timeout and the deadline alone (CONTRACT.md, "Retries, timeouts and deadlines").
        bounds: list[Deadline | None] = [call.deadline, call.wait_deadline]
        if action.conflict:
            bounds.append(call.conflict_deadline)
        sleep, cut = bounded_delay(action.delay, bounds)
        yield Sleep(sleep)
        self._after_retry_sleep(action, response, cut=cut)

    def _after_retry_sleep(self, action: Retry, response: ResponseLike, *, cut: bool) -> None:
        if action.conflict:
            if cut or self._expired_bounds(self.call.conflict_deadline):
                if self.call.search_state is not None:
                    self.call.search_state.conflict_budget_exhausted = True
                self._raise_deadline_expired(response)
        elif cut:
            self._raise_deadline_expired(response)

    def _expired_bounds(self, *extra: Deadline | None) -> bool:
        call = self.call
        bounds = (call.deadline, call.wait_bound(call.attempt_number + 1), *extra)
        return any(bound is not None and bound.expired() for bound in bounds)

    def _spend_conflict(self) -> None:
        """Count a conflict wait, and note when the conflict budget ran out."""
        call = self.call
        call.conflict_attempt += 1
        if (
            call.search_state is not None
            and call.conflict_deadline is not None
            and call.conflict_deadline.expired()
        ):
            call.search_state.conflict_budget_exhausted = True

    def _remember_identity(self) -> None:
        """Record which request the call's latest attempt belongs to, for later errors."""
        if self.call.search_state is not None:
            self.call.search_state.last_identity = self.call.identity()

    def _finish(self, response: ResponseLike) -> None:
        call = self.call
        response.request_ids = tuple(call.request_ids)
        response.ray_ids = tuple(call.ray_ids)
        response.attempts = call.attempt_number
        self._remember_identity()

    def _answer(
        self, response: ResponseLike | None, key: str | None
    ) -> tuple[ResponseMeta | None, float | None]:
        """Return the metadata and Retry-After an error carries.

        They are those of the response the error ended on, or for an error without one, those of
        the request's last response.

        Args:
            response: The response the error ended on, or ``None`` when none arrived.
            key: The idempotency key the request sent.

        Returns:
            The metadata, or ``None`` when no attempt got a response, and the Retry-After.
        """
        if response is not None:
            return self._meta(response, key), self._retry_after(response)
        return self.call.last_response_meta, self.call.last_response_retry_after

    def _raise_if_bounded(self, last: ResponseLike | None = None) -> None:
        if self._expired_bounds():
            rate_limited = last is not None and last.status == HTTPStatus.TOO_MANY_REQUESTS
            self._raise_deadline_expired(last if rate_limited else None)

    def _raise_deadline_expired(self, response: ResponseLike | None) -> NoReturn:
        call = self.call
        if call.search_state is not None and (call.search_state.ambiguous or call.ambiguous):
            self._raise_outcome_unknown(response)
        known_id = call.search_id or (call.search_state.search_id if call.search_state else None)
        meta, retry_after = self._answer(response, call.idempotency_key)
        identity = redact_identity(call.identity(), self._api_key)
        if meta is not None:
            meta = redact_meta(meta, self._api_key)
        if known_id is not None:
            state = call.search_state
            state_meta = state.last_meta if state else None
            if state_meta is not None:
                state_meta = redact_meta(state_meta, self._api_key)
            state_retry_after = state.last_retry_after if state else None
            raise wait_timeout_error(
                known_id,
                key=call.idempotency_key,
                last_search=state.last_search if state else None,
                identity=identity if call.attempt_number else None,
                # Before this request's first attempt the last response is the previous poll's;
                # after one, it is this request's last, and a request that got none carries none.
                meta=meta if call.attempt_number else state_meta,
                retry_after=retry_after if call.attempt_number else state_retry_after,
            )
        if response is not None and response.status == HTTPStatus.TOO_MANY_REQUESTS:
            self._raise_response_error(response)
        message = (
            "The call's deadline passed before a response arrived."
            if response is None
            else "The call's deadline passed while waiting to retry."
        ) + identity.suffix
        raise APITimeoutError(
            message,
            request_ids=identity.request_ids,
            ray_ids=identity.ray_ids,
            attempts=call.attempt_number,
            idempotency_key=call.idempotency_key,
            search_id=known_id,
            request_id=meta.request_id if meta else None,
            ray_id=meta.ray_id if meta else None,
            credits=meta.credits if meta else None,
            rate_limit=meta.rate_limit if meta else None,
            retry_after=retry_after,
        )

    def _last_attempt_cause(self, response: ResponseLike | None) -> BaseException | None:
        """Return the error of the call's last attempt, to chain as a cause.

        Args:
            response: The response the error ends on, if any.

        Returns:
            The last response's own error, the connection error of an attempt that got none, or
            ``None`` before any attempt.
        """
        sent = self._last_sent
        if response is None and sent is not None:
            response = sent.response
            if response is None or sent.error is not None:
                return self._connection_error(sent)
        if response is None:
            return None
        try:
            self._raise_response_error(response)
        except SearchOutcomeUnknownError as wrapped:
            # After an ambiguous attempt the response's error comes wrapped; its cause is it.
            return wrapped.__cause__
        except AlsoAskedError as error:
            return error

    def _connection_error(self, sent: Sent) -> APIConnectionError | APITimeoutError:
        """Return the error of an attempt that got no complete response.

        Args:
            sent: The attempt result.

        Returns:
            An ``APITimeoutError`` for a timeout, else an ``APIConnectionError``.
        """
        call = self.call
        cls = APITimeoutError if sent.timed_out else APIConnectionError
        message = (
            "The request timed out." if sent.timed_out else "No response from the AlsoAsked API."
        )
        meta, retry_after = self._answer(sent.response, call.idempotency_key)
        identity = redact_identity(call.identity(), self._api_key)
        if meta is not None:
            meta = redact_meta(meta, self._api_key)
        return cls(
            message + identity.suffix,
            request_ids=identity.request_ids,
            ray_ids=identity.ray_ids,
            attempts=call.attempt_number,
            idempotency_key=call.idempotency_key,
            search_id=call.search_id
            or (call.search_state.search_id if call.search_state else None),
            cause=sent.error,
            request_id=meta.request_id if meta else None,
            ray_id=meta.ray_id if meta else None,
            credits=meta.credits if meta else None,
            rate_limit=meta.rate_limit if meta else None,
            retry_after=retry_after,
        )

    def _raise_connection(self, sent: Sent) -> NoReturn:
        call = self.call
        error = self._connection_error(sent)
        if call.is_post and call.search_state is not None and call.ambiguous:
            self._raise_outcome_unknown(sent.response, cause=error)
        raise error

    def _raise_outcome_unknown(
        self, response: ResponseLike | None, *, cause: BaseException | None = None
    ) -> NoReturn:
        call = self.call
        state = call.search_state
        if state is None:  # pragma: no cover - only called for search calls
            msg = "outcome-unknown needs search state"
            raise RuntimeError(msg)
        meta, retry_after = self._answer(response, state.idempotency_key)
        identity = redact_identity(call.identity(), self._api_key)
        if meta is not None:
            meta = redact_meta(meta, self._api_key)
        if cause is None:
            cause = self._last_attempt_cause(response)
        raise outcome_unknown_error(
            state,
            attempts=call.attempt_number,
            identity=identity,
            meta=meta,
            retry_after=retry_after,
            cause=cause,
        )
