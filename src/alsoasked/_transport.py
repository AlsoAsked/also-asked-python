"""The request and retry drivers: sending, retrying, deadlines and the delete confirmation.

The configuration, the received response, the error built from it and the body reads live in
``_config``, ``_response``, ``_response_errors`` and ``_body``. This module and the clients that
declare ``http_client`` are the only ones that send with ``httpx2``; ``_body`` reads from its
responses and ``_bounded`` wraps its pools. Every request sets the absolute URL, headers, timeout
and ``follow_redirects=False``; no httpx2 exception escapes the public API (plan sections 2.2, 2.3
and 3).
"""

import asyncio
import dataclasses
import json
import random
import uuid
from collections.abc import Awaitable, Callable
from http import HTTPStatus
from typing import cast, final

import httpx2

from alsoasked._body import BodyFailureError, BodyReader, BodyTimeoutError
from alsoasked._bounded import attempt_window, is_bounded
from alsoasked._call import (
    _Call,  # pyright: ignore[reportPrivateUsage]
    _Deadline,  # pyright: ignore[reportPrivateUsage]
    _SearchState,  # pyright: ignore[reportPrivateUsage]
)
from alsoasked._codec import DecodeError
from alsoasked._config import (
    LOCAL_OVERHEAD_GRACE,
    ClientConfig,
    Clock,
    validate_idempotency_key,
)
from alsoasked._defaults import (
    BODY_INACTIVITY_LIMIT,
    REQUEST_TIMEOUT_OTHER,
    defaults_dump,
)
from alsoasked._engine import (
    Effect,
    Engine,
    Send,
    Sent,
    Sleep,
    Slept,
)
from alsoasked._errors import (
    AlsoAskedError,
)
from alsoasked._models import ResponseMeta
from alsoasked._response import Response, parse_retry_after
from alsoasked._response_errors import ResponseErrors

__all__ = ["Transport"]


@final
class Transport:
    """Shared request execution for the sync and async clients."""

    def __init__(
        self,
        config: ClientConfig,
        *,
        clock: Clock | None = None,
        randomness: Callable[[], float] | None = None,
        key_factory: Callable[[], str] | None = None,
        body_inactivity_limit: float = BODY_INACTIVITY_LIMIT,
        async_sleep: Callable[[float], Awaitable[None]] | None = None,
    ) -> None:
        """Create a transport with internal seams used by conformance tests.

        Args:
            config: The client's resolved configuration.
            clock: The clock seam, real time unless a test replaces it.
            randomness: The random source for retry jitter.
            key_factory: The function that makes a new idempotency key.
            body_inactivity_limit: The longest gap, in seconds, without body bytes.
            async_sleep: The async sleep function, replaced in tests.
        """
        self.config: ClientConfig = config
        self._clock: Clock = clock or config.clock
        self.random: Callable[[], float] = randomness or random.random
        self.key_factory: Callable[[], str] = key_factory or (lambda: str(uuid.uuid4()))
        self.errors: ResponseErrors = ResponseErrors(self._clock)
        self.body: BodyReader = BodyReader(self._clock, body_inactivity_limit)
        self._async_sleep_seam: Callable[[float], Awaitable[None]] | None = async_sleep

    @property
    def clock(self) -> Clock:
        """The clock seam, real time unless a test replaces it."""
        return self._clock

    @clock.setter
    def clock(self, clock: Clock) -> None:
        self._clock = clock
        self.errors.clock = clock
        self.body.clock = clock

    @property
    def body_inactivity_limit(self) -> float:
        """The longest gap, in seconds, without body bytes; tests set it through the seam."""
        return self.body.inactivity_limit

    @body_inactivity_limit.setter
    def body_inactivity_limit(self, seconds: float) -> None:
        self.body.inactivity_limit = seconds

    # -- construction helpers -------------------------------------------------

    def new_idempotency_key(self) -> str:
        """Return a fresh UUID v4, validating the internal key seam.

        Returns:
            The new key.
        """
        return validate_idempotency_key(self.key_factory())

    def next_key_for_call(self) -> str:
        """Return a generated key for a call that didn't supply one.

        Returns:
            The new key.
        """
        return self.new_idempotency_key()

    def defaults_dump(self) -> dict[str, object]:
        """Return the defaults the conformance construction check reads.

        Returns:
            The defaults keyed by their contract names.
        """
        return defaults_dump()

    # -- request primitives ---------------------------------------------------

    def _url(self, path: str) -> str:
        return self.config.base_url + path

    def _headers(self, *, post: bool, idempotency_key: str | None = None) -> dict[str, str]:
        headers = {
            "Accept": "application/json",
            "User-Agent": self.config.user_agent,
            "X-Api-Key": self.config.api_key,
        }
        if post:
            headers["Content-Type"] = "application/json"
            if idempotency_key is not None:
                headers["Idempotency-Key"] = idempotency_key
        return headers

    def _sleep(self, seconds: float) -> None:
        if seconds > 0:
            self.clock.sleep(seconds)

    def _attempt_headers(self, limit: float) -> httpx2.Timeout:
        """Build an httpx2 timeout: the read limit applies through response headers.

        Args:
            limit: The time-to-headers limit in seconds.

        Returns:
            The httpx2 timeout for one attempt.
        """
        effective = max(0.001, limit)
        return httpx2.Timeout(
            effective, connect=effective, read=effective, write=effective, pool=effective
        )

    # -- request loops --------------------------------------------------------

    def _call_from_options(
        self,
        method: str,
        path: str,
        *,
        body: dict[str, object] | None,
        idempotency_key: str | None,
        request_timeout: float | None,
        deadline: _Deadline | None,
        max_retries: int | None,
        search_state: _SearchState | None,
        search_id: str | None,
        is_post: bool,
        async_decider: Callable[[float], bool] | None,
        poll: bool,
        conflict_deadline: _Deadline | None,
        delete_search_id: str | None,
        wait_deadline: _Deadline | None,
    ) -> _Call:
        return _Call(
            method=method,
            path=path,
            is_post=is_post,
            poll=poll,
            body=body,
            idempotency_key=idempotency_key,
            request_timeout=REQUEST_TIMEOUT_OTHER if request_timeout is None else request_timeout,
            timeout_is_default=self.config.request_timeout is None,
            max_retries=self.config.max_retries if max_retries is None else max_retries,
            max_retry_wait=self.config.max_retry_wait,
            search_state=search_state,
            search_id=search_id,
            async_decider=async_decider,
            conflict_deadline=conflict_deadline,
            wait_deadline=wait_deadline,
            deadline=deadline,
            delete_search_id=delete_search_id,
        )

    def _engine_for(self, call: _Call) -> Engine:
        return Engine(
            call,
            now=self.clock.now,
            draw=self.random,
            typed_status=lambda response: self.errors.typed_body(cast("Response", response))[0],
            retry_after=lambda response: parse_retry_after(
                cast("Response", response), now=self.clock.now()
            ),
            meta=lambda response, key: self.errors.decode_response(
                cast("Response", response), idempotency_key=key
            ),
            raise_response_error=lambda response: self.errors.raise_response_error(
                cast("Response", response),
                method=call.method,
                path=call.path,
                attempts=call.attempt_number,
                request_ids=call.request_ids,
                ray_ids=call.ray_ids,
                idempotency_key=call.idempotency_key,
                search_state=call.search_state,
                search_id=call.search_id,
                identity=call.identity(),
            ),
        )

    @staticmethod
    def _without_request(sent: Sent) -> Sent:
        """Swap an httpx2 error for a copy that holds no request, so ``X-Api-Key`` can't leak.

        The copy keeps the message, ``__cause__`` and traceback. A type that can't be built from
        its message alone becomes ``httpx2.TransportError``.

        Args:
            sent: The attempt's result.

        Returns:
            ``sent``, with a sanitised error when the stack's exception carried the request.
        """
        error = sent.error
        if not isinstance(error, httpx2.HTTPError):
            return sent
        try:
            clean: httpx2.HTTPError = type(error)(str(error))
        except TypeError:
            clean = httpx2.TransportError(str(error))
        clean.__cause__ = error.__cause__
        clean.__traceback__ = error.__traceback__
        return dataclasses.replace(sent, error=clean)

    def request_sync(
        self,
        client: httpx2.Client,
        method: str,
        path: str,
        *,
        body: dict[str, object] | None = None,
        idempotency_key: str | None = None,
        request_timeout: float | None,
        deadline: _Deadline | None,
        max_retries: int | None = None,
        search_state: _SearchState | None = None,
        search_id: str | None = None,
        is_post: bool = False,
        async_decider: Callable[[float], bool] | None = None,
        poll: bool = False,
        conflict_deadline: _Deadline | None = None,
        delete_search_id: str | None = None,
        wait_deadline: _Deadline | None = None,
    ) -> tuple[Response, ResponseMeta]:
        """Send one logical request with the contract's retry policy.

        Args:
            client: The httpx2 client.
            method: The HTTP method.
            path: The request path.
            body: The JSON body.
            idempotency_key: The key the call sends as Idempotency-Key, if any.
            request_timeout: The per-attempt bound to headers; ``None`` uses 30 s.
            deadline: The overall call bound.
            max_retries: Overrides the configured retry budget.
            search_state: The search call's state.
            search_id: The search being waited on.
            is_post: Whether this is POST /search.
            async_decider: Decides whether a retry sends ``async``.
            poll: Whether this is a wait-for-search poll.
            conflict_deadline: The 409 budget bound.
            delete_search_id: The search a DELETE targets.
            wait_deadline: The wait-timeout bound.

        Returns:
            The successful response and its metadata.
        """
        call = self._call_from_options(
            method,
            path,
            body=body,
            idempotency_key=idempotency_key,
            request_timeout=request_timeout,
            deadline=deadline,
            max_retries=max_retries,
            search_state=search_state,
            search_id=search_id,
            is_post=is_post,
            async_decider=async_decider,
            poll=poll,
            conflict_deadline=conflict_deadline,
            delete_search_id=delete_search_id,
            wait_deadline=wait_deadline,
        )
        drive = self._engine_for(call).run()
        effect: Effect = next(drive)
        while True:
            cause: Sent | Slept
            if isinstance(effect, Sleep):
                self._sleep(effect.seconds)
                cause = Slept()
            else:
                cause = self._without_request(self._send_sync(client, call, effect))
            try:
                effect = drive.send(cause)
            except StopIteration as stop:
                return cast("tuple[Response, ResponseMeta]", stop.value)

    def _send_sync(self, client: httpx2.Client, call: _Call, effect: Send) -> Sent:
        """Perform one ``Send`` effect with a sync httpx2 client.

        Args:
            client: The httpx2 client.
            call: The call state.
            effect: The send effect.

        Returns:
            The attempt's result.

        Raises:
            httpx2.ReadTimeout: If the response headers arrive after the request timeout.
        """  # noqa: DOC503 - re-raised into the transport error boundary
        sent_at = self.clock.now()
        started = self.clock.monotonic()
        try:
            http_request = client.build_request(
                call.method,
                self._url(call.path),
                json=effect.body,
                headers=self._headers(post=call.is_post, idempotency_key=call.idempotency_key),
                timeout=self._attempt_headers(effect.timeout),
            )
            with attempt_window(effect.timeout):
                raw = client.send(http_request, stream=True, follow_redirects=False)
            # A client the caller injected only limits each socket read, so headers that trickle
            # in can arrive late; the client the SDK created is bounded in total.
            late = self.clock.monotonic() - started > effect.timeout + LOCAL_OVERHEAD_GRACE
            if late and not is_bounded(client):
                raw.close()
                msg = "response headers arrived after the request timeout"
                raise httpx2.ReadTimeout(msg)  # noqa: TRY301 - the boundary is here
        except httpx2.TimeoutException as exc:
            return Sent(None, timed_out=True, error=exc, sent_at=sent_at)
        except httpx2.HTTPError as exc:
            return Sent(None, timed_out=False, error=exc, sent_at=sent_at)
        except Exception as exc:  # noqa: BLE001 - injected transports may raise their own type
            return Sent(None, timed_out=False, error=exc, sent_at=sent_at)
        try:
            response = self.body.read_response(
                raw,
                deadline=call.deadline,
                wait_deadline=call.wait_deadline,
            )
        except BodyTimeoutError as exc:
            return Sent(exc.response, timed_out=True, error=exc.cause, sent_at=sent_at)
        except BodyFailureError as exc:
            return Sent(exc.response, timed_out=False, error=exc.cause, sent_at=sent_at)
        response.arrived_at = self.clock.now()
        if self._needs_delete_confirmation(call, response):
            confirmed = self._confirm_deleted_sync(
                client,
                call.delete_search_id or "",
                request_timeout=effect.timeout,
                deadline=call.deadline,
            )
            return Sent(
                response, timed_out=False, error=None, sent_at=sent_at, confirmed_deleted=confirmed
            )
        return Sent(response, timed_out=False, error=None, sent_at=sent_at)

    async def request_async(
        self,
        client: httpx2.AsyncClient,
        method: str,
        path: str,
        *,
        body: dict[str, object] | None = None,
        idempotency_key: str | None = None,
        request_timeout: float | None,
        max_retries: int | None = None,
        search_state: _SearchState | None = None,
        search_id: str | None = None,
        is_post: bool = False,
        async_decider: Callable[[float], bool] | None = None,
        poll: bool = False,
        conflict_deadline: _Deadline | None = None,
        delete_search_id: str | None = None,
        wait_deadline: _Deadline | None = None,
    ) -> tuple[Response, ResponseMeta]:
        """Send one logical request for asyncio; cancellation is native.

        Args:
            client: The httpx2 async client.
            method: The HTTP method.
            path: The request path.
            body: The JSON body.
            idempotency_key: The key the call sends as Idempotency-Key, if any.
            request_timeout: The per-attempt bound to headers; ``None`` uses 30 s.
            max_retries: Overrides the configured retry budget.
            search_state: The search call's state.
            search_id: The search being waited on.
            is_post: Whether this is POST /search.
            async_decider: Decides whether a retry sends ``async``.
            poll: Whether this is a wait-for-search poll.
            conflict_deadline: The 409 budget bound.
            delete_search_id: The search a DELETE targets.
            wait_deadline: The wait-timeout bound.

        Returns:
            The successful response and its metadata.
        """
        call = self._call_from_options(
            method,
            path,
            body=body,
            idempotency_key=idempotency_key,
            request_timeout=request_timeout,
            deadline=None,
            max_retries=max_retries,
            search_state=search_state,
            search_id=search_id,
            is_post=is_post,
            async_decider=async_decider,
            poll=poll,
            conflict_deadline=conflict_deadline,
            delete_search_id=delete_search_id,
            wait_deadline=wait_deadline,
        )
        drive = self._engine_for(call).run()
        effect: Effect = next(drive)
        while True:
            cause: Sent | Slept
            if isinstance(effect, Sleep):
                await self._async_sleep(effect.seconds)
                cause = Slept()
            else:
                cause = self._without_request(await self._send_async(client, call, effect))
            try:
                effect = drive.send(cause)
            except StopIteration as stop:
                return cast("tuple[Response, ResponseMeta]", stop.value)

    async def _send_async(self, client: httpx2.AsyncClient, call: _Call, effect: Send) -> Sent:
        """Perform one ``Send`` effect with an async httpx2 client.

        Args:
            client: The httpx2 async client.
            call: The call state.
            effect: The send effect.

        Returns:
            The attempt's result.
        """
        sent_at = self.clock.now()
        try:
            http_request = client.build_request(
                call.method,
                self._url(call.path),
                json=effect.body,
                headers=self._headers(post=call.is_post, idempotency_key=call.idempotency_key),
                timeout=self._attempt_headers(effect.timeout),
            )
            async with asyncio.timeout(effect.timeout):
                raw = await client.send(http_request, stream=True, follow_redirects=False)
        except TimeoutError as exc:
            # The attempt's total time to the response headers passed; a per-read timeout inside
            # httpx2 never fires while bytes keep arriving.
            timeout = httpx2.ReadTimeout(
                "the response headers took longer than the request timeout"
            )
            timeout.__cause__ = exc
            return Sent(None, timed_out=True, error=timeout, sent_at=sent_at)
        except httpx2.TimeoutException as exc:
            return Sent(None, timed_out=True, error=exc, sent_at=sent_at)
        except httpx2.HTTPError as exc:
            return Sent(None, timed_out=False, error=exc, sent_at=sent_at)
        except Exception as exc:  # noqa: BLE001 - injected transports may raise their own type
            return Sent(None, timed_out=False, error=exc, sent_at=sent_at)
        try:
            response = await self.body.read_response_async(
                raw,
                wait_deadline=call.wait_deadline,
            )
        except BodyTimeoutError as exc:
            return Sent(exc.response, timed_out=True, error=exc.cause, sent_at=sent_at)
        except BodyFailureError as exc:
            return Sent(exc.response, timed_out=False, error=exc.cause, sent_at=sent_at)
        response.arrived_at = self.clock.now()
        if self._needs_delete_confirmation(call, response):
            confirmed = await self._confirm_deleted_async(
                client,
                call.delete_search_id or "",
                request_timeout=effect.timeout,
            )
            return Sent(
                response, timed_out=False, error=None, sent_at=sent_at, confirmed_deleted=confirmed
            )
        return Sent(response, timed_out=False, error=None, sent_at=sent_at)

    def _needs_delete_confirmation(self, call: _Call, response: Response) -> bool:
        return (
            call.method == "DELETE"
            and response.status == HTTPStatus.NOT_FOUND
            and call.attempt_number > 1
            and call.last_failure_retryable
            and call.delete_search_id is not None
            and self.errors.typed_body(response)[0] == "not_found"
        )

    async def _async_sleep(self, seconds: float) -> None:
        if self._async_sleep_seam is not None:
            await self._async_sleep_seam(seconds)
            return
        if seconds > 0:
            await asyncio.sleep(seconds)

    def _confirm_deleted_sync(
        self,
        client: httpx2.Client,
        search_id: str,
        *,
        request_timeout: float,
        deadline: _Deadline | None,
    ) -> bool:
        """After a retried DELETE's typed not_found, confirm deletion with one GET.

        Args:
            client: The httpx2 client to send with.
            search_id: The ID of the search the call is about.
            request_timeout: The per-attempt time-to-headers limit in seconds.
            deadline: The call's overall deadline, if any.

        Returns:
            True when the search is confirmed deleted.
        """
        try:
            response, _ = self.request_sync(
                client,
                "GET",
                f"/search/{search_id}",
                request_timeout=request_timeout,
                deadline=deadline,
                max_retries=0,
            )
            wire = self.errors.body_json(response)
            if not isinstance(wire, dict):
                return False
            typed = cast("dict[str, object]", wire)
            return typed.get("deleted") is True
        except (DecodeError, UnicodeDecodeError, json.JSONDecodeError, AlsoAskedError):
            return False

    async def _confirm_deleted_async(
        self,
        client: httpx2.AsyncClient,
        search_id: str,
        *,
        request_timeout: float,
    ) -> bool:
        """Async form of ``_confirm_deleted_sync``.

        Args:
            client: The httpx2 client to send with.
            search_id: The ID of the search the call is about.
            request_timeout: The per-attempt time-to-headers limit in seconds.

        Returns:
            True when the search is confirmed deleted.
        """
        try:
            response, _ = await self.request_async(
                client,
                "GET",
                f"/search/{search_id}",
                request_timeout=request_timeout,
                max_retries=0,
            )
            wire = self.errors.body_json(response)
            if not isinstance(wire, dict):
                return False
            typed = cast("dict[str, object]", wire)
            return typed.get("deleted") is True
        except (DecodeError, UnicodeDecodeError, json.JSONDecodeError, AlsoAskedError):
            return False
