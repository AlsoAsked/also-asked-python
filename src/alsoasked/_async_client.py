"""The asyncio client. asyncio only; trio isn't supported."""

import contextlib
import datetime as dt
import os
import threading
import types
from collections.abc import AsyncGenerator, AsyncIterator, Sequence
from typing import Self, Unpack, final

import httpx2

from alsoasked._call import CallOptions, Deadline, SearchState
from alsoasked._config import (
    ClientConfig,
    LoggerOption,
    make_config,
    validate_call_overrides,
    validate_coordinates,
    validate_idempotency_key,
    validate_search_id,
    validate_search_options,
    validate_seconds,
    validate_terms,
)
from alsoasked._defaults import (
    MAX_RETRIES,
    MAX_RETRY_WAIT,
    POLL_GAPS,
    POLL_INTERVAL,
    REQUEST_TIMEOUT_OTHER,
    REQUEST_TIMEOUT_SYNC_POST,
    START_SEARCH_CONFLICT_BUDGET,
    WAIT_TIMEOUT,
)
from alsoasked._enums import Environment
from alsoasked._errors import AlsoAskedError, ConfigurationError, RateLimitError
from alsoasked._failures import forbid_resend
from alsoasked._flow import (
    async_decider,
    bounded_sleep,
    check_depth,
    check_page_count,
    decode_or_unexpected,
    polled_search,
    search_body,
    started_search,
    wait_timed_out,
)
from alsoasked._locales import Language, Region
from alsoasked._models import (
    Account,
    Coordinates,
    ResponseMeta,
    Search,
    SearchPage,
    SearchSummary,
)
from alsoasked._response import Response
from alsoasked._transport import Transport

__all__ = ["AsyncAlsoAskedClient"]


@final
class AsyncAlsoAskedClient:
    """The asyncio AlsoAsked API client.

    The client is immutable after construction and safe to share across tasks. Create it in each
    worker process after a fork. Use it as an async context manager, or call ``close``, to close
    the HTTP client it created; closing is optional, and an injected ``http_client`` is never
    closed. Every duration is in seconds. Every call also accepts ``request_timeout``,
    ``max_retries``, ``max_retry_wait`` and ``deadline`` overrides for that call. The
    ``request_timeout`` is a total per-attempt limit, including the response body, and is 130
    seconds by default; once headers arrive, the body read also has a 30-second inactivity
    limit. ``deadline`` and ``wait_timeout`` lower each attempt's remaining time as they approach.
    Cancelling neither stops nor refunds a search; a generated idempotency key is lost on
    cancellation unless you supplied it.
    """

    def __init__(
        self,
        api_key: str,
        *,
        environment: Environment | str | None = None,
        base_url: str | None = None,
        request_timeout: float | None = None,
        max_retries: int = MAX_RETRIES,
        max_retry_wait: float = MAX_RETRY_WAIT,
        http_client: httpx2.AsyncClient | None = None,
        user_agent_suffix: str | None = None,
        logger: LoggerOption | None = None,
    ) -> None:
        """Create a client for an API key.

        Live or sandbox follows the key's prefix: ``aa-live-`` keys use
        https://alsoaskedapi.com/v1.1 and ``aa-sandbox-`` keys https://sandbox.alsoaskedapi.com/v1.1.
        A bad key, an unknown prefix without ``base_url``, or an ``environment`` that doesn't
        match the key raises ``ConfigurationError``, whose message never contains the key.

        Args:
            api_key: The API key. It never appears in a repr, message or log line.
            environment: ``Environment.LIVE`` or ``Environment.SANDBOX``, checked against the
                key's prefix. Pass ``Environment.SANDBOX`` in tests, so a live key fails locally.
            base_url: The API's origin plus version path, for example a mock server's
                ``http://127.0.0.1:8080/v1.1``. It turns off the prefix inference. It is parsed
                with the standard URL parser: ``https`` is required, or ``http`` to a loopback
                host; a non-numeric or out-of-range port, userinfo, a query or a fragment, an
                empty path, or a path whose last segment is ``v1`` raises
                ``ConfigurationError``. Paths are appended to its path by concatenation.
            request_timeout: A total per-attempt timeout in seconds, including the response
                body; 130 seconds by default, applied to every request. After response headers,
                the body read also has a 30-second inactivity limit, lowered by any remaining
                ``wait_timeout`` or ``deadline``.
            max_retries: Retries after no response, a 5xx or a 429. 0 turns retries off.
            max_retry_wait: The longest 429 ``Retry-After``, in seconds, the client sleeps for
                before a retry; beyond it the call raises ``RateLimitError`` at once. 0 is
                valid. Serverless handlers set 0.
            http_client: An httpx2 async client that supplies the transport (TLS, proxy,
                connection pool). The SDK sets the URL, headers, native timeouts and
                ``follow_redirects=False`` on every request, and never changes or closes it.
                Unit tests pass ``httpx2.AsyncClient(transport=httpx2.MockTransport(...))``.
            user_agent_suffix: Text appended to the User-Agent after a space.
            logger: A ``logging.Logger`` or ``logging.LoggerAdapter``, or a callable that
                receives one diagnostic string per request attempt, retry or response. A logger
                object logs at debug level; a logger error is ignored. Messages never include the
                API key, the signing key or a body.

        Examples:
            >>> from alsoasked import AsyncAlsoAskedClient
            >>> client = AsyncAlsoAskedClient("aa-sandbox-" + "0" * 32)
            >>> client.environment
            <Environment.SANDBOX: 'sandbox'>
        """
        self._config: ClientConfig = make_config(
            api_key,
            environment=environment,
            base_url=base_url,
            request_timeout=request_timeout,
            max_retries=max_retries,
            max_retry_wait=max_retry_wait,
            user_agent_suffix=user_agent_suffix,
            logger=logger,
        )
        self._transport = Transport(self._config)
        self._http = http_client if http_client is not None else httpx2.AsyncClient()
        self._owns_http = http_client is None
        self._closed = False
        self._http_closed = False
        self._active_calls = 0
        self._state_lock = threading.Lock()

    @classmethod
    def from_env(
        cls,
        *,
        environment: Environment | str | None = None,
        base_url: str | None = None,
        request_timeout: float | None = None,
        max_retries: int = MAX_RETRIES,
        max_retry_wait: float = MAX_RETRY_WAIT,
        http_client: httpx2.AsyncClient | None = None,
        user_agent_suffix: str | None = None,
        logger: LoggerOption | None = None,
    ) -> Self:
        """Create a client from ``ALSOASKED_API_KEY`` and, if set, ``ALSOASKED_BASE_URL``.

        A non-empty ``ALSOASKED_BASE_URL`` counts as ``base_url``, with the same rules; a
        ``base_url`` passed here wins. The key is never read implicitly anywhere else.

        Args:
            environment: As for the constructor.
            base_url: As for the constructor; it wins over ``ALSOASKED_BASE_URL``.
            request_timeout: As for the constructor, in seconds.
            max_retries: As for the constructor.
            max_retry_wait: As for the constructor, in seconds.
            http_client: As for the constructor.
            user_agent_suffix: As for the constructor.
            logger: As for the constructor.

        Returns:
            The client.

        Raises:
            ConfigurationError: If ``ALSOASKED_API_KEY`` is empty or the resolved configuration
                is invalid.

        Examples:
            >>> import os
            >>> os.environ["ALSOASKED_API_KEY"] = "aa-sandbox-" + "0" * 32
            >>> client = AsyncAlsoAskedClient.from_env()
            >>> client.environment
            <Environment.SANDBOX: 'sandbox'>
        """
        api_key = os.environ.get("ALSOASKED_API_KEY", "")
        if not api_key:
            msg = "ALSOASKED_API_KEY isn't set or is empty."
            raise ConfigurationError(msg)
        env_base = os.environ.get("ALSOASKED_BASE_URL")
        resolved_base = base_url if base_url is not None else (env_base or None)
        return cls(
            api_key,
            environment=environment,
            base_url=resolved_base,
            request_timeout=request_timeout,
            max_retries=max_retries,
            max_retry_wait=max_retry_wait,
            http_client=http_client,
            user_agent_suffix=user_agent_suffix,
            logger=logger,
        )

    @property
    def environment(self) -> Environment | None:
        """``live`` or ``sandbox``, or ``None`` for a custom base URL with an unknown key prefix."""
        return self._config.environment

    @property
    def _base_url(self) -> str:
        return self._config.base_url

    def _defaults(self) -> dict[str, object]:
        return self._transport.defaults_dump()

    async def close(self) -> None:
        """Close the HTTP client this client created; an injected ``http_client`` stays open.

        Calls already in progress, including their retries and wait polls, finish first. The SDK
        closes an HTTP client it created once the last of them finishes. After ``close`` every new
        call, and the next page of ``iterate_searches``, raises ``ConfigurationError`` before
        sending anything. ``new_idempotency_key`` still works.
        """
        close_now = False
        with self._state_lock:
            if self._closed:
                return
            self._closed = True
            if self._owns_http and self._active_calls == 0 and not self._http_closed:
                self._http_closed = True
                close_now = True
        if close_now:
            await self._http.aclose()

    @contextlib.asynccontextmanager
    async def _call_scope(self) -> AsyncGenerator[None]:
        with self._state_lock:
            if self._closed:
                msg = "The client is closed: create a new client to make more calls."
                raise ConfigurationError(msg)
            self._active_calls += 1
        try:
            yield
        finally:
            if self._leave_call():
                await self._http.aclose()

    def _leave_call(self) -> bool:
        close_now = False
        with self._state_lock:
            self._active_calls -= 1
            if (
                self._closed
                and self._active_calls == 0
                and self._owns_http
                and not self._http_closed
            ):
                self._http_closed = True
                close_now = True
        return close_now

    async def __aenter__(self) -> Self:
        """Return the client, so ``async with`` closes it at the end.

        Returns:
            The client.

        Examples:
            >>> async with AsyncAlsoAskedClient("aa-sandbox-" + "0" * 32) as client:
            ...     client.environment
            <Environment.SANDBOX: 'sandbox'>
        """
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: types.TracebackType | None,
    ) -> None:
        """Close the client, as ``close`` does.

        Args:
            exc_type: The exception's type, if the block raised.
            exc: The exception, if the block raised.
            traceback: The exception's traceback, if the block raised.
        """
        await self.close()

    async def _request(
        self,
        method: str,
        path: str,
        *,
        deadline: float | None,
        **options: Unpack[CallOptions],
    ) -> tuple[Response, ResponseMeta]:
        validate_seconds("deadline", deadline, optional=True)
        raw_timeout = options.get("request_timeout")
        if "timeout_is_default" not in options:
            options["timeout_is_default"] = (
                raw_timeout is None and self._config.request_timeout is None
            )
        options["request_timeout"] = self._transport.resolve_request_timeout(raw_timeout)
        return await self._transport.request_async(
            self._http,
            method,
            path,
            deadline=Deadline(deadline, self._transport.clock.monotonic),
            **options,
        )

    async def get_account(
        self,
        *,
        deadline: float | None = None,
        request_timeout: float | None = None,
        max_retries: int | None = None,
        max_retry_wait: float | None = None,
    ) -> Account:
        """Get the account the API key belongs to, with its credits.

        Under the defaults an attempt can take up to 130 seconds, including its body, and
        retries can extend a call; ``deadline`` bounds the whole call.

        Args:
            deadline: The overall bound on the call, in seconds; none by default.
            request_timeout: For this call only, the total per-attempt timeout in seconds,
                including the response body, over the client's ``request_timeout``.
            max_retries: For this call only, the retry limit, over the client's ``max_retries``.
            max_retry_wait: For this call only, the longest 429 wait in seconds, over the client's
                ``max_retry_wait``.

        Returns:
            The account, with the response's ``meta``.

        Examples:
            >>> account = await client.get_account()
            >>> account.credits >= 0
            True
        """
        request_timeout, max_retries, max_retry_wait = validate_call_overrides(
            request_timeout, max_retries, max_retry_wait
        )
        async with self._call_scope():
            response, meta = await self._request(
                "GET",
                "/account",
                deadline=deadline,
                request_timeout=request_timeout,
                max_retries=max_retries,
                max_retry_wait=max_retry_wait,
            )
            return decode_or_unexpected(response, meta, "account", method="GET", path="/account")

    async def list_searches(
        self,
        *,
        page: int | None = None,
        count: int | None = None,
        deadline: float | None = None,
        request_timeout: float | None = None,
        max_retries: int | None = None,
        max_retry_wait: float | None = None,
    ) -> SearchPage:
        """Get one page of the search history, newest first.

        Only the inputs you set are sent. Its ``meta.rate_limit`` shows the budget left; for every
        page, use ``iterate_searches``, which doesn't pace itself.

        Under the defaults an attempt can take up to 130 seconds, including its body, and
        retries can extend a call; ``deadline`` bounds the whole call.

        Args:
            page: The page number. The server's default is 1.
            count: Searches per page, 1 to 100. The server's default is 10.
            deadline: The overall bound on the call, in seconds; none by default.
            request_timeout: For this call only, the total per-attempt timeout in seconds,
                including the response body, over the client's ``request_timeout``.
            max_retries: For this call only, the retry limit, over the client's ``max_retries``.
            max_retry_wait: For this call only, the longest 429 wait in seconds, over the client's
                ``max_retry_wait``.

        Returns:
            The page.

        Examples:
            >>> page = await client.list_searches(count=20)
            >>> len(page.results) <= 20
            True
        """
        request_timeout, max_retries, max_retry_wait = validate_call_overrides(
            request_timeout, max_retries, max_retry_wait
        )
        async with self._call_scope():
            check_page_count(page, count)
            query: list[str] = []
            if page is not None:
                query.append(f"page={page}")
            if count is not None:
                query.append(f"count={count}")
            path = "/search" + ("?" + "&".join(query) if query else "")
            response, meta = await self._request(
                "GET",
                path,
                deadline=deadline,
                request_timeout=request_timeout,
                max_retries=max_retries,
                max_retry_wait=max_retry_wait,
            )
            return decode_or_unexpected(response, meta, "page", method="GET", path="/search")

    def iterate_searches(
        self,
        *,
        page: int = 1,
        count: int = 100,
        deadline: float | None = None,
        request_timeout: float | None = None,
        max_retries: int | None = None,
        max_retry_wait: float | None = None,
    ) -> AsyncIterator[SearchSummary]:
        """Iterate over the whole search history, newest first, deleted searches included.

        It skips searches it has already yielded and stops on an empty or short page. A 429 is
        retried within ``max_retry_wait``; beyond it the iterator raises ``RateLimitError``,
        whose ``page`` is the page to resume from. Items carry no ``meta``.

        Args:
            page: The page to start from.
            count: Searches per page request, 1 to 100.
            deadline: The overall bound on each page request, in seconds; none by default.
            request_timeout: For each page request of this iterator, the total per-attempt
                timeout in seconds, including the response body, over the client's
                ``request_timeout``.
            max_retries: For each page request of this iterator, the retry limit, over the
                client's ``max_retries``.
            max_retry_wait: For each page request of this iterator, the longest 429 wait in
                seconds, over the client's ``max_retry_wait``.

        Returns:
            An async iterator over each search summary in the history, newest first.

        Examples:
            >>> async for summary in client.iterate_searches(count=100):
            ...     print(summary.id, summary.terms)
        """
        request_timeout, max_retries, max_retry_wait = validate_call_overrides(
            request_timeout, max_retries, max_retry_wait
        )
        check_page_count(page, count)
        return self._iterate_searches(
            page=page,
            count=count,
            deadline=deadline,
            request_timeout=request_timeout,
            max_retries=max_retries,
            max_retry_wait=max_retry_wait,
        )

    async def _iterate_searches(
        self,
        *,
        page: int,
        count: int,
        deadline: float | None,
        request_timeout: float | None,
        max_retries: int | None,
        max_retry_wait: float | None,
    ) -> AsyncIterator[SearchSummary]:
        seen: set[str] = set()
        current = page
        while True:
            try:
                result = await self.list_searches(
                    page=current,
                    count=count,
                    deadline=deadline,
                    request_timeout=request_timeout,
                    max_retries=max_retries,
                    max_retry_wait=max_retry_wait,
                )
            except RateLimitError as error:
                if error.page is None:
                    error.page = current
                raise
            for item in result.results:
                if item.id not in seen:
                    seen.add(item.id)
                    yield item
            if not result.results or len(result.results) < count:
                return
            current += 1

    async def get_search(
        self,
        search_id: str,
        *,
        deadline: float | None = None,
        request_timeout: float | None = None,
        max_retries: int | None = None,
        max_retry_wait: float | None = None,
    ) -> Search:
        """Get a search by its ID, with its results.

        A search that isn't in the search history raises ``NotFoundError``.

        Under the defaults an attempt can take up to 130 seconds, including its body, and
        retries can extend a call; ``deadline`` bounds the whole call.

        Args:
            search_id: The search ID, ASCII letters and digits.
            deadline: The overall bound on the call, in seconds; none by default.
            request_timeout: For this call only, the total per-attempt timeout in seconds,
                including the response body, over the client's ``request_timeout``.
            max_retries: For this call only, the retry limit, over the client's ``max_retries``.
            max_retry_wait: For this call only, the longest 429 wait in seconds, over the client's
                ``max_retry_wait``.

        Returns:
            The search, with the response's ``meta``.

        Examples:
            >>> search = await client.get_search("9J1VrsN0ku2E6xW8M5Xh3zylpfZgIcba")
            >>> search.is_complete
            True
        """
        request_timeout, max_retries, max_retry_wait = validate_call_overrides(
            request_timeout, max_retries, max_retry_wait
        )
        async with self._call_scope():
            valid = validate_search_id(search_id)
            response, meta = await self._request(
                "GET",
                f"/search/{valid}",
                deadline=deadline,
                request_timeout=request_timeout,
                max_retries=max_retries,
                max_retry_wait=max_retry_wait,
            )
            return decode_or_unexpected(
                response, meta, "search", method="GET", path=f"/search/{valid}"
            )

    async def delete_search(
        self,
        search_id: str,
        *,
        deadline: float | None = None,
        request_timeout: float | None = None,
        max_retries: int | None = None,
        max_retry_wait: float | None = None,
    ) -> ResponseMeta:
        """Delete a search from the search history.

        Under the defaults an attempt can take up to 130 seconds, including its body, and
        retries can extend a call; ``deadline`` bounds the whole call.

        Args:
            search_id: The search ID, ASCII letters and digits.
            deadline: The overall bound on the call, in seconds; none by default.
            request_timeout: For this call only, the total per-attempt timeout in seconds,
                including the response body, over the client's ``request_timeout``.
            max_retries: For this call only, the retry limit, over the client's ``max_retries``.
            max_retry_wait: For this call only, the longest 429 wait in seconds, over the client's
                ``max_retry_wait``.

        Returns:
            The response metadata of the ``DELETE``.

        Examples:
            >>> meta = await client.delete_search("9J1VrsN0ku2E6xW8M5Xh3zylpfZgIcba")
            >>> meta.request_id is not None
            True
        """
        request_timeout, max_retries, max_retry_wait = validate_call_overrides(
            request_timeout, max_retries, max_retry_wait
        )
        async with self._call_scope():
            valid = validate_search_id(search_id)
            _, meta = await self._request(
                "DELETE",
                f"/search/{valid}",
                deadline=deadline,
                request_timeout=request_timeout,
                max_retries=max_retries,
                max_retry_wait=max_retry_wait,
            )
            return meta

    async def _perform_or_start(
        self,
        terms: str | Sequence[str],
        *,
        language: Language | str | None,
        region: Region | str | None,
        depth: int | None,
        fresh: bool | None,
        notify_webhooks: bool | None,
        coordinates: Coordinates | None,
        idempotency_key: str | None,
        wait_timeout: float,
        deadline: float | None,
        request_timeout: float | None,
        max_retries: int | None,
        max_retry_wait: float | None,
        wait: bool,
    ) -> Search:
        values = validate_terms(terms)
        check_depth(depth)
        validate_search_options(language, region, fresh, notify_webhooks)
        validate_seconds("wait_timeout", wait_timeout)
        validate_seconds("deadline", deadline, optional=True)
        key = (
            validate_idempotency_key(idempotency_key)
            if idempotency_key is not None
            else self._transport.new_idempotency_key()
        )
        point = validate_coordinates(coordinates)
        body, inputs = search_body(
            values,
            language=language,
            region=region,
            depth=depth,
            fresh=fresh,
            notify_webhooks=notify_webhooks,
            coordinates=point,
        )
        state = SearchState(
            idempotency_key=key,
            search_inputs=inputs,
            first_sent_at=dt.datetime.fromtimestamp(self._transport.clock.now(), dt.UTC),
        )
        state.async_first = (not wait) or len(values) > 1
        state.performing = wait
        bound = Deadline(deadline, self._transport.clock.monotonic)
        wait_bound = Deadline(wait_timeout if wait else None, self._transport.clock.monotonic)
        conflict_bound = (
            None
            if wait
            else Deadline(START_SEARCH_CONFLICT_BUDGET, self._transport.clock.monotonic)
        )
        decider = async_decider(bound, wait_bound)
        post_default = (
            REQUEST_TIMEOUT_SYNC_POST if wait and len(values) == 1 else REQUEST_TIMEOUT_OTHER
        )
        if request_timeout is not None:
            post_timeout = request_timeout
            timeout_is_default = False
        elif self._config.request_timeout is not None:
            post_timeout = self._config.request_timeout
            timeout_is_default = False
        else:
            post_timeout = post_default
            timeout_is_default = True
        response, meta = await self._request(
            "POST",
            "/search",
            body=body,
            deadline=deadline,
            request_timeout=post_timeout,
            timeout_is_default=timeout_is_default,
            max_retries=max_retries,
            max_retry_wait=max_retry_wait,
            idempotency_key=key,
            search_state=state,
            is_post=True,
            async_decider=decider,
            conflict_deadline=conflict_bound,
            wait_deadline=wait_bound,
        )
        search, finished = started_search(response, meta, state, key, wait=wait)
        if finished:
            return search
        try:
            return await self._wait(
                search.id,
                state=state,
                deadline=bound,
                wait_deadline=wait_bound,
                poll_index=0,
                request_timeout=request_timeout,
                max_retries=max_retries,
                max_retry_wait=max_retry_wait,
            )
        except AlsoAskedError as error:
            forbid_resend(error)
            raise

    async def perform_search(
        self,
        terms: str | Sequence[str],
        *,
        language: Language | str | None = None,
        region: Region | str | None = None,
        depth: int | None = None,
        fresh: bool | None = None,
        notify_webhooks: bool | None = None,
        coordinates: Coordinates | None = None,
        idempotency_key: str | None = None,
        wait_timeout: float = WAIT_TIMEOUT,
        deadline: float | None = None,
        request_timeout: float | None = None,
        max_retries: int | None = None,
        max_retry_wait: float | None = None,
    ) -> Search:
        """Perform a search and wait until it is complete. It costs credits.

        One credit per unique term without stored results at depth 1 or 2, four at depth 3, and
        ``fresh`` charges every term. On the sandbox every term costs sandbox credits whatever
        ``fresh`` is, and terms that become equal after the server's trimming count once; identical
        terms are refused with a ``ValidationError``.

        Unlike the API's operation, this waits: one term is a synchronous request, several terms
        are polled. It typically takes 15 to 30 seconds and can block for up to 20 minutes; the
        POST of one term alone can block for several minutes before its last response. In a web
        request, use ``start_search`` and a webhook instead. It returns a
        complete search, which can still hold queries with the status ``error``.

        If it raises ``SearchOutcomeUnknownError``, the search may have been created and charged.
        To get it without paying twice, call ``perform_search`` again with the same terms in the
        same order, the same options and ``idempotency_key=error.idempotency_key`` before
        ``error.retry_before``.

        If a poll fails after the search was created, the error carries ``search_id``, isn't
        retryable whatever its class, and its message says to call ``wait_for_search``: calling
        ``perform_search`` again creates and charges a second search.

        Args:
            terms: One term, or an ordered sequence of terms; a ``set`` is rejected, because its
                order changes between processes. The SDK sends them as given. The server refuses
                identical terms with a ``ValidationError``, then trims each term and merges
                terms that have become equal.
            language: A ``Language`` constant or a raw code. The server's default is ``en``.
            region: A ``Region`` constant or a raw code. The server's default is ``us``.
            depth: The depth of the results tree, 1 to 3. The server's default is 2. Depth 3
                costs four credits per term.
            fresh: Fetch new results instead of stored ones, charging every term. The server's
                default is false.
            notify_webhooks: Send webhook events for this search. The server's default is true.
            coordinates: A point that localises the search.
            idempotency_key: A key you stored, for your own retries, a queue redelivery or a cron
                re-run; by default the SDK generates one. A resend must keep the same terms in
                the same order. A key reused for a different search raises
                ``IdempotencyKeyMismatchError``.
            wait_timeout: The overall bound on the search, in seconds, including reading the
                final body; 20 minutes by default. Past it the call raises
                ``SearchWaitTimeoutError``.
            deadline: The overall bound on the call, in seconds; none by default.
            request_timeout: For this call only, including its retries and polls, the total
                per-attempt timeout in seconds, including the response body, over the client's
                ``request_timeout``.
            max_retries: For this call only, including its retries and polls, the retry limit,
                over the client's ``max_retries``.
            max_retry_wait: For this call only, including its retries and polls, the longest 429
                wait in seconds, over the client's ``max_retry_wait``.

        Returns:
            The complete search.

        Examples:
            >>> search = await client.perform_search(["when to plant broad beans"], depth=2)
            >>> search.is_complete
            True
        """
        request_timeout, max_retries, max_retry_wait = validate_call_overrides(
            request_timeout, max_retries, max_retry_wait
        )
        async with self._call_scope():
            return await self._perform_or_start(
                terms,
                language=language,
                region=region,
                depth=depth,
                fresh=fresh,
                notify_webhooks=notify_webhooks,
                coordinates=coordinates,
                idempotency_key=idempotency_key,
                wait_timeout=wait_timeout,
                deadline=deadline,
                request_timeout=request_timeout,
                max_retries=max_retries,
                max_retry_wait=max_retry_wait,
                wait=True,
            )

    async def start_search(
        self,
        terms: str | Sequence[str],
        *,
        language: Language | str | None = None,
        region: Region | str | None = None,
        depth: int | None = None,
        fresh: bool | None = None,
        notify_webhooks: bool | None = None,
        coordinates: Coordinates | None = None,
        idempotency_key: str | None = None,
        deadline: float | None = None,
        request_timeout: float | None = None,
        max_retries: int | None = None,
        max_retry_wait: float | None = None,
    ) -> Search:
        """Start a search and return at once, before it is complete. It costs credits.

        One credit per unique term without stored results at depth 1 or 2, four at depth 3, and
        ``fresh`` charges every term. On the sandbox every term costs sandbox credits whatever
        ``fresh`` is, and terms that become equal after the server's trimming count once; identical
        terms are refused with a ``ValidationError``.

        Get the results from a webhook event or ``wait_for_search``. If it raises
        ``SearchOutcomeUnknownError``, the search may have been created and charged. To get it
        without paying twice, call ``perform_search`` again with the same terms in the same
        order, the same options and ``idempotency_key=error.idempotency_key`` before
        ``error.retry_before``; it replays the search and waits for it.

        Under the defaults an attempt can take up to 130 seconds, including its body, and
        retries can extend a call; ``deadline`` bounds the whole call.

        Args:
            terms: One term, or an ordered sequence of terms; a ``set`` is rejected, because its
                order changes between processes. The SDK sends them as given. The server refuses
                identical terms with a ``ValidationError``, then trims each term and merges
                terms that have become equal.
            language: A ``Language`` constant or a raw code. The server's default is ``en``.
            region: A ``Region`` constant or a raw code. The server's default is ``us``.
            depth: The depth of the results tree, 1 to 3. The server's default is 2. Depth 3
                costs four credits per term.
            fresh: Fetch new results instead of stored ones, charging every term. The server's
                default is false.
            notify_webhooks: Send webhook events for this search. The server's default is true.
            coordinates: A point that localises the search.
            idempotency_key: A key you stored, for your own retries, a queue redelivery or a cron
                re-run; by default the SDK generates one. A resend must keep the same terms in
                the same order. A key reused for a different search raises
                ``IdempotencyKeyMismatchError``.
            deadline: The overall bound on the call, in seconds, including its retries and polls.
            request_timeout: For this call only, the total per-attempt timeout in seconds,
                including the response body, over the client's ``request_timeout``.
            max_retries: For this call only, the retry limit, over the client's ``max_retries``.
            max_retry_wait: For this call only, the longest 429 wait in seconds, over the client's
                ``max_retry_wait``.

        Returns:
            The search as created, usually still running.

        Examples:
            >>> search = await client.start_search("when to plant broad beans")
            >>> (await client.wait_for_search(search.id)).is_complete
            True
        """
        request_timeout, max_retries, max_retry_wait = validate_call_overrides(
            request_timeout, max_retries, max_retry_wait
        )
        async with self._call_scope():
            return await self._perform_or_start(
                terms,
                language=language,
                region=region,
                depth=depth,
                fresh=fresh,
                notify_webhooks=notify_webhooks,
                coordinates=coordinates,
                idempotency_key=idempotency_key,
                wait_timeout=WAIT_TIMEOUT,
                deadline=deadline,
                request_timeout=request_timeout,
                max_retries=max_retries,
                max_retry_wait=max_retry_wait,
                wait=False,
            )

    async def wait_for_search(
        self,
        search_id: str,
        *,
        wait_timeout: float = WAIT_TIMEOUT,
        deadline: float | None = None,
        request_timeout: float | None = None,
        max_retries: int | None = None,
        max_retry_wait: float | None = None,
    ) -> Search:
        """Wait until an existing search is complete.

        It polls immediately, then after 5, 15, 35 and 75 seconds and every 60 seconds.
        A deleted search raises ``SearchDeletedError``.

        Args:
            search_id: The search ID, ASCII letters and digits.
            wait_timeout: The overall bound, in seconds; 20 minutes by default. Past it the call
                raises ``SearchWaitTimeoutError``. It doesn't cut the first poll, so 0 reads the
                search once and returns it if it is complete.
            deadline: The overall bound on the call, in seconds; none by default.
            request_timeout: For this call only, including its retries and polls, the total
                per-attempt timeout in seconds, including the response body, over the client's
                ``request_timeout``.
            max_retries: For this call only, including its retries and polls, the retry limit,
                over the client's ``max_retries``.
            max_retry_wait: For this call only, including its retries and polls, the longest 429
                wait in seconds, over the client's ``max_retry_wait``.

        Returns:
            The complete search.

        Examples:
            >>> search = await client.wait_for_search("9J1VrsN0ku2E6xW8M5Xh3zylpfZgIcba")
            >>> search.is_complete
            True
        """
        request_timeout, max_retries, max_retry_wait = validate_call_overrides(
            request_timeout, max_retries, max_retry_wait
        )
        async with self._call_scope():
            valid = validate_search_id(search_id)
            validate_seconds("wait_timeout", wait_timeout)
            validate_seconds("deadline", deadline, optional=True)
            state = SearchState(
                idempotency_key=None,
                search_inputs=None,
                first_sent_at=dt.datetime.fromtimestamp(self._transport.clock.now(), dt.UTC),
            )
            state.search_id = valid
            return await self._wait(
                valid,
                state=state,
                deadline=Deadline(deadline, self._transport.clock.monotonic),
                wait_deadline=Deadline(wait_timeout, self._transport.clock.monotonic),
                poll_index=0,
                immediate=True,
                request_timeout=request_timeout,
                max_retries=max_retries,
                max_retry_wait=max_retry_wait,
            )

    async def _wait(
        self,
        search_id: str,
        *,
        state: SearchState,
        deadline: Deadline,
        wait_deadline: Deadline,
        poll_index: int,
        request_timeout: float | None,
        max_retries: int | None,
        max_retry_wait: float | None,
        immediate: bool = False,
    ) -> Search:
        while True:
            first = immediate
            if immediate:
                gap = 0.0
                immediate = False
            else:
                gap = POLL_GAPS[poll_index] if poll_index < len(POLL_GAPS) else POLL_INTERVAL
                poll_index += 1
            sleep = bounded_sleep(gap, deadline, wait_deadline)
            await self._transport._async_sleep(sleep)  # noqa: SLF001
            configured = (
                request_timeout if request_timeout is not None else self._config.request_timeout
            )
            default_timeout = REQUEST_TIMEOUT_OTHER if configured is None else configured
            # wait_for_search's first GET isn't capped by wait_timeout, so a wait_timeout of 0
            # still reads one search; every later attempt is.
            caps = (deadline,) if first else (deadline, wait_deadline)
            if any(bound.expired() for bound in caps):
                raise wait_timed_out(state, search_id, not_sent=first)
            remaining = [value for bound in caps if (value := bound.remaining()) is not None]
            poll_bound = max(0.0, min(remaining)) if remaining else None
            response, meta = await self._request(
                "GET",
                f"/search/{search_id}",
                deadline=poll_bound,
                request_timeout=(
                    default_timeout if poll_bound is None else min(default_timeout, poll_bound)
                ),
                max_retries=max_retries,
                max_retry_wait=max_retry_wait,
                search_state=state,
                search_id=search_id,
                idempotency_key=state.idempotency_key,
                poll=True,
                wait_deadline=wait_deadline,
                first_attempt_unbounded_by_wait=first,
            )
            completed = polled_search(response, meta, state, search_id)
            if completed is not None:
                return completed

    def new_idempotency_key(self) -> str:
        """Return a new idempotency key, a random UUID v4, to store before the call.

        It sends nothing and remains usable after ``close``.

        Returns:
            The key.

        Examples:
            >>> key = client.new_idempotency_key()
            >>> len(key)
            36
        """
        return self._transport.new_idempotency_key()
