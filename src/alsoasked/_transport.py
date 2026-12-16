"""The request and retry drivers: sending, retrying, deadlines and the delete confirmation.

The configuration, the received response, the error built from it and the body reads live in
``_config``, ``_response``, ``_response_errors`` and ``_body``. This module and the clients that
declare ``http_client`` are the only ones that send with ``httpx2``; ``_body`` reads from its
responses and ``_bounded`` wraps its pools. Every request sets the absolute URL, headers, timeout
and ``follow_redirects=False``; no httpx2 exception escapes the public API.
"""

import asyncio
import dataclasses
import random
import uuid
from collections.abc import Awaitable, Callable
from http import HTTPStatus
from typing import Unpack, cast, final

import httpx2

from alsoasked._body import BodyFailureError, BodyReader, BodyTimeoutError
from alsoasked._bounded import attempt_window, is_bounded
from alsoasked._call import Call, CallOptions, Deadline, ResponseLike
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
    ConfigurationError,
)
from alsoasked._messages import redact_text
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
        self.errors: ResponseErrors = ResponseErrors(config.api_key)
        self.body: BodyReader = BodyReader(self._clock, body_inactivity_limit, config.api_key)
        self._async_sleep_seam: Callable[[float], Awaitable[None]] | None = async_sleep

    @property
    def clock(self) -> Clock:
        """The clock seam, real time unless a test replaces it."""
        return self._clock

    @clock.setter
    def clock(self, clock: Clock) -> None:
        self._clock = clock
        self.body.clock = clock

    @property
    def body_inactivity_limit(self) -> float:
        """The longest gap, in seconds, without body bytes; tests set it through the seam."""
        return self.body.inactivity_limit

    @body_inactivity_limit.setter
    def body_inactivity_limit(self, seconds: float) -> None:
        self.body.inactivity_limit = seconds

    def new_idempotency_key(self) -> str:
        """Return a fresh UUID v4, validating the internal key seam.

        Returns:
            The new key.
        """
        return validate_idempotency_key(self.key_factory())

    def defaults_dump(self) -> dict[str, object]:
        """Return this client's resolved options, which the conformance construction check reads.

        Returns:
            The options and limits keyed by their contract names.
        """
        return defaults_dump(
            request_timeout=self.config.request_timeout,
            max_retries=self.config.max_retries,
            max_retry_wait=self.config.max_retry_wait,
            body_inactivity_limit=self.body.inactivity_limit,
        )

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

    def _attempt_timeout(self, limit: float) -> httpx2.Timeout:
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

    def resolve_request_timeout(self, requested: float | None) -> float:
        """Return the per-attempt time-to-headers limit for a call.

        Args:
            requested: The call's own limit, if any.

        Returns:
            The call's limit, else the configured one, else the default.
        """
        if requested is not None:
            return requested
        if self.config.request_timeout is not None:
            return self.config.request_timeout
        return REQUEST_TIMEOUT_OTHER

    def _new_call(
        self,
        method: str,
        path: str,
        deadline: Deadline | None,
        options: CallOptions,
    ) -> Call:
        request_timeout = options.get("request_timeout")
        max_retries = options.get("max_retries")
        return Call(
            method=method,
            path=path,
            is_post=options.get("is_post", False),
            poll=options.get("poll", False),
            body=options.get("body"),
            idempotency_key=options.get("idempotency_key"),
            request_timeout=REQUEST_TIMEOUT_OTHER if request_timeout is None else request_timeout,
            timeout_is_default=self.config.request_timeout is None,
            max_retries=self.config.max_retries if max_retries is None else max_retries,
            max_retry_wait=self.config.max_retry_wait,
            search_state=options.get("search_state"),
            search_id=options.get("search_id"),
            async_decider=options.get("async_decider"),
            conflict_deadline=options.get("conflict_deadline"),
            wait_deadline=options.get("wait_deadline"),
            first_attempt_unbounded_by_wait=options.get("first_attempt_unbounded_by_wait", False),
            deadline=deadline,
            delete_search_id=options.get("delete_search_id"),
        )

    def _engine_for(self, call: Call) -> Engine:
        def meta(response: ResponseLike, key: str | None) -> ResponseMeta:
            raw = cast("Response", response)
            return self.errors.decode_response(
                raw,
                idempotency_key=key,
                replayed=call.is_post and raw.replayed,
                include_body_ray=raw.status >= HTTPStatus.MULTIPLE_CHOICES,
            )

        def retry_after(response: ResponseLike) -> float | None:
            raw = cast("Response", response)
            return parse_retry_after(raw, now=raw.arrived_at)

        return Engine(
            call,
            now=self.clock.now,
            draw=self.random,
            typed_status=lambda response: self.errors.typed_body(cast("Response", response))[0],
            retry_after=retry_after,
            meta=meta,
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
                is_post=call.is_post,
            ),
            api_key=self.config.api_key,
        )

    def _without_request(self, sent: Sent) -> Sent:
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
            clean: httpx2.HTTPError = type(error)(redact_text(str(error), self.config.api_key))
        except TypeError:
            clean = httpx2.TransportError(redact_text(str(error), self.config.api_key))
        clean.__cause__ = error.__cause__
        clean.__traceback__ = error.__traceback__
        return dataclasses.replace(sent, error=clean)

    def request_sync(
        self,
        client: httpx2.Client,
        method: str,
        path: str,
        *,
        deadline: Deadline | None = None,
        **options: Unpack[CallOptions],
    ) -> tuple[Response, ResponseMeta]:
        """Send one logical request with the contract's retry policy.

        Args:
            client: The httpx2 client.
            method: The HTTP method.
            path: The request path.
            deadline: The overall call bound.
            **options: The per-request options, see ``CallOptions``.

        Returns:
            The successful response and its metadata.
        """
        call = self._new_call(method, path, deadline, options)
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

    def _send_sync(self, client: httpx2.Client, call: Call, effect: Send) -> Sent:
        """Perform one ``Send`` effect with a sync httpx2 client.

        Args:
            client: The httpx2 client.
            call: The call state.
            effect: The send effect.

        Returns:
            The attempt's result.

        Raises:
            ConfigurationError: If the HTTP client is closed.
            httpx2.ReadTimeout: If the response headers arrive after the request timeout.
        """  # noqa: DOC503 - re-raised into the transport error boundary
        sent_at = self.clock.now()
        started = self.clock.monotonic()
        if client.is_closed:
            msg = "Cannot send a request: the HTTP client is closed."
            raise ConfigurationError(msg)
        # Building the request is local: a failure here is a defect in the arguments, not a
        # network failure, so it is neither retried nor reported as an ambiguous send.
        http_request = client.build_request(
            call.method,
            self._url(call.path),
            json=effect.body,
            headers=self._headers(post=call.is_post, idempotency_key=call.idempotency_key),
            timeout=self._attempt_timeout(effect.timeout),
        )
        try:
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
                wait_deadline=call.wait_bound(call.attempt_number),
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
                max_retries=call.max_retries,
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
        **options: Unpack[CallOptions],
    ) -> tuple[Response, ResponseMeta]:
        """Send one logical request for asyncio; cancellation is native.

        Args:
            client: The httpx2 async client.
            method: The HTTP method.
            path: The request path.
            **options: The per-request options, see ``CallOptions``.

        Returns:
            The successful response and its metadata.
        """
        call = self._new_call(method, path, None, options)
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

    async def _send_async(self, client: httpx2.AsyncClient, call: Call, effect: Send) -> Sent:
        """Perform one ``Send`` effect with an async httpx2 client.

        Args:
            client: The httpx2 async client.
            call: The call state.
            effect: The send effect.

        Returns:
            The attempt's result.

        Raises:
            ConfigurationError: If the HTTP client is closed.
        """
        sent_at = self.clock.now()
        if client.is_closed:
            msg = "Cannot send a request: the HTTP client is closed."
            raise ConfigurationError(msg)
        http_request = client.build_request(
            call.method,
            self._url(call.path),
            json=effect.body,
            headers=self._headers(post=call.is_post, idempotency_key=call.idempotency_key),
            timeout=self._attempt_timeout(effect.timeout),
        )
        try:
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
                wait_deadline=call.wait_bound(call.attempt_number),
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
                max_retries=call.max_retries,
            )
            return Sent(
                response, timed_out=False, error=None, sent_at=sent_at, confirmed_deleted=confirmed
            )
        return Sent(response, timed_out=False, error=None, sent_at=sent_at)

    def _needs_delete_confirmation(self, call: Call, response: Response) -> bool:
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
        deadline: Deadline | None,
        max_retries: int,
    ) -> bool:
        """After a retried DELETE's typed not_found, confirm deletion with a GET.

        Args:
            client: The httpx2 client to send with.
            search_id: The ID of the search the call is about.
            request_timeout: The per-attempt time-to-headers limit in seconds.
            deadline: The call's overall deadline, if any.
            max_retries: The GET's own retry budget, the DELETE's.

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
                max_retries=max_retries,
            )
            wire = self.errors.body_json(response)
            if not isinstance(wire, dict):
                return False
            typed = cast("dict[str, object]", wire)
            return typed.get("deleted") is True
        except (DecodeError, AlsoAskedError):
            return False

    async def _confirm_deleted_async(
        self,
        client: httpx2.AsyncClient,
        search_id: str,
        *,
        request_timeout: float,
        max_retries: int,
    ) -> bool:
        """Async form of ``_confirm_deleted_sync``.

        Args:
            client: The httpx2 client to send with.
            search_id: The ID of the search the call is about.
            request_timeout: The per-attempt time-to-headers limit in seconds.
            max_retries: The GET's own retry budget, the DELETE's.

        Returns:
            True when the search is confirmed deleted.
        """
        try:
            response, _ = await self.request_async(
                client,
                "GET",
                f"/search/{search_id}",
                request_timeout=request_timeout,
                max_retries=max_retries,
            )
            wire = self.errors.body_json(response)
            if not isinstance(wire, dict):
                return False
            typed = cast("dict[str, object]", wire)
            return typed.get("deleted") is True
        except (DecodeError, AlsoAskedError):
            return False
