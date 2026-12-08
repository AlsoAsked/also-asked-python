"""The asyncio client (plan sections 2.1 to 2.10). asyncio only in v1; trio isn't supported."""

import datetime as dt
import json
import types
from collections.abc import AsyncIterator, Callable, Sequence
from typing import Self, cast, final

import httpx2

from alsoasked._client import (
    _async_decider,  # pyright: ignore[reportPrivateUsage]
    _check_depth,  # pyright: ignore[reportPrivateUsage]
    _bounded_sleep,  # pyright: ignore[reportPrivateUsage]
    _check_page_count,  # pyright: ignore[reportPrivateUsage]
    _decode_or_unexpected,  # pyright: ignore[reportPrivateUsage]
    _json,  # pyright: ignore[reportPrivateUsage]
    _search_body,  # pyright: ignore[reportPrivateUsage]
    _search_meta,  # pyright: ignore[reportPrivateUsage]
    _request_suffix_for,  # pyright: ignore[reportPrivateUsage]
    _unexpected_decode,  # pyright: ignore[reportPrivateUsage]
    _wait_timeout,  # pyright: ignore[reportPrivateUsage]
    _with_search_meta,  # pyright: ignore[reportPrivateUsage]
)
from alsoasked._codec import DecodeError, decode_search
from alsoasked._enums import Environment
from alsoasked._errors import (
    RateLimitError,
    SearchDeletedError,
)
from alsoasked._locales import Language, Region
from alsoasked._models import (
    Account,
    Coordinates,
    ResponseMeta,
    Search,
    SearchInputs,
    SearchPage,
    SearchSummary,
)
from alsoasked._transport import (
    POLL_GAPS,
    POLL_INTERVAL,
    Response,
    Transport,
    _Deadline,  # pyright: ignore[reportPrivateUsage]
    _SearchState,  # pyright: ignore[reportPrivateUsage]
    make_config,
    validate_coordinates,
    validate_idempotency_key,
    validate_search_id,
    validate_terms,
)

__all__ = ["AsyncAlsoAskedClient"]


@final
class AsyncAlsoAskedClient:
    """The asyncio AlsoAsked API client.

    It has the members of ``AlsoAskedClient`` except ``deadline``: bound a call with asyncio's own
    timeouts (``asyncio.timeout``) or cancel its task. Cancelling neither stops nor refunds a
    search, and a generated idempotency key is lost on cancellation unless you supplied it.

    The client is immutable after construction and safe to share across tasks. Create it in each
    worker process after a fork. Use it as an async context manager, or call ``close``, to close
    the HTTP client it created; closing is optional, and an injected ``http_client`` is never
    closed. Every duration is in seconds.
    """

    def __init__(
        self,
        api_key: str,
        *,
        environment: Environment | str | None = None,
        base_url: str | None = None,
        request_timeout: float | None = None,
        max_retries: int = 2,
        max_retry_wait: float = 60.0,
        http_client: httpx2.AsyncClient | None = None,
        user_agent_suffix: str | None = None,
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
                ``http://127.0.0.1:8080/v1.1``. It turns off the prefix inference. ``https`` is
                required, except to a loopback host.
            request_timeout: Seconds per attempt, to the response headers. Leave it out for 130
                seconds on a synchronous ``POST /search`` and 30 seconds elsewhere; when set, it
                applies to every request.
            max_retries: Retries after no response, a 5xx or a 429. 0 turns retries off.
            max_retry_wait: The longest 429 ``Retry-After``, in seconds, the client sleeps for
                before a retry; beyond it the call raises ``RateLimitError`` at once. 0 is
                valid. Serverless handlers set 0.
            http_client: An httpx2 async client that supplies the transport (TLS, proxy,
                connection pool). The SDK sets the URL, headers, timeouts and
                ``follow_redirects=False`` on every request. Unit tests pass
                ``httpx2.AsyncClient(transport=httpx2.MockTransport(...))``.
            user_agent_suffix: Text appended to the User-Agent after a space.

        Examples:
            >>> from alsoasked import AsyncAlsoAskedClient
            >>> client = AsyncAlsoAskedClient("aa-sandbox-" + "0" * 32)
            >>> client.environment
            <Environment.SANDBOX: 'sandbox'>
        """
        self._config = make_config(
            api_key,
            environment=environment,
            base_url=base_url,
            request_timeout=request_timeout,
            max_retries=max_retries,
            max_retry_wait=max_retry_wait,
            user_agent_suffix=user_agent_suffix,
        )
        self._transport = Transport(self._config)
        self._http = http_client if http_client is not None else httpx2.AsyncClient()
        self._owns_http = http_client is None
        self._closed = False

    @classmethod
    def from_env(
        cls,
        *,
        environment: Environment | str | None = None,
        base_url: str | None = None,
        request_timeout: float | None = None,
        max_retries: int = 2,
        max_retry_wait: float = 60.0,
        http_client: httpx2.AsyncClient | None = None,
        user_agent_suffix: str | None = None,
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

        Returns:
            The client.

        Args:
            environment: The environment.
            base_url: The base url.
            request_timeout: The request timeout.
            max_retries: The max retries.
            max_retry_wait: The max retry wait.
            http_client: The http client.
            user_agent_suffix: The user agent suffix.

        Raises:
            ConfigurationError: When the operation raises ``ConfigurationError``.

        Examples:
            >>> import os
            >>> os.environ["ALSOASKED_API_KEY"] = "aa-sandbox-" + "0" * 32
            >>> client = AsyncAlsoAskedClient.from_env()
            >>> client.environment
            <Environment.SANDBOX: 'sandbox'>
        """
        import os

        from alsoasked._errors import ConfigurationError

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
        )

    @property
    def environment(self) -> Environment | None:
        """``live`` or ``sandbox``, or ``None`` for a custom base URL with an unknown key prefix."""
        return self._config.environment

    @property
    def _base_url(self) -> str:
        """The resolved base URL, for the conformance construction dump."""
        return self._config.base_url

    def _defaults(self) -> dict[str, object]:  # pyright: ignore[reportUnusedFunction]
        """Return the defaults dump for the conformance construction check.

        Returns:
            The result.
        """
        return self._transport.defaults_dump()

    async def close(self) -> None:
        """Close the HTTP client this client created; an injected ``http_client`` stays open."""
        if not self._closed:
            self._closed = True
            if self._owns_http:
                await self._http.aclose()

    async def __aenter__(self) -> Self:
        """Return the client, so ``async with`` closes it at the end.

        Returns:
            The result.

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

    # -- operations -----------------------------------------------------------

    async def _request(
        self,
        method: str,
        path: str,
        *,
        body: dict[str, object] | None = None,
        request_timeout: float | None = None,
        idempotency_key: str | None = None,
        search_state: _SearchState | None = None,
        search_id: str | None = None,
        is_post: bool = False,
        async_state: dict[str, bool] | None = None,
        async_decider: Callable[[float], bool] | None = None,
        poll: bool = False,
        conflict_deadline: _Deadline | None = None,
        delete_search_id: str | None = None,
        wait_deadline: _Deadline | None = None,
    ) -> tuple[Response, ResponseMeta]:
        timeout = self._config.request_timeout if request_timeout is None else request_timeout
        if timeout is None:
            timeout = 30.0
        return await self._transport.request_async(
            self._http,
            method,
            path,
            body=body,
            idempotency_key=idempotency_key,
            request_timeout=timeout,
            search_state=search_state,
            search_id=search_id,
            is_post=is_post,
            async_state=async_state,
            async_decider=async_decider,
            poll=poll,
            conflict_deadline=conflict_deadline,
            delete_search_id=delete_search_id,
            wait_deadline=wait_deadline,
        )

    async def get_account(self) -> Account:
        """Get the account the API key belongs to, with its credits.

        Returns:
            The account, with the response's ``meta``.

        Examples:
            >>> account = await client.get_account()
            >>> account.credits >= 0
            True
        """
        response, meta = await self._request("GET", "/account")
        return cast(
            "Account", _decode_or_unexpected(response, meta, "account", operation="GET /account")
        )

    async def list_searches(
        self,
        *,
        page: int | None = None,
        count: int | None = None,
    ) -> SearchPage:
        """Get one page of the search history, newest first.

        Only the inputs you set are sent. Its ``meta.rate_limit`` paces a long walk; for every
        page, use ``iterate_searches``.

        Args:
            page: The page number. The server's default is 1.
            count: Searches per page, 1 to 100. The server's default is 10.

        Returns:
            The page.

        Examples:
            >>> page = await client.list_searches(count=20)
            >>> len(page.results) <= 20
            True
        """
        _check_page_count(page, count)
        query: list[str] = []
        if page is not None:
            query.append(f"page={page}")
        if count is not None:
            query.append(f"count={count}")
        path = "/search" + ("?" + "&".join(query) if query else "")
        response, meta = await self._request("GET", path)
        return cast(
            "SearchPage", _decode_or_unexpected(response, meta, "page", operation="GET /search")
        )

    async def iterate_searches(
        self,
        *,
        page: int = 1,
        count: int = 100,
    ) -> AsyncIterator[SearchSummary]:
        """Iterate over the whole search history, newest first, deleted searches included.

        It skips searches it has already yielded and stops on an empty or short page. A 429 is
        retried within ``max_retry_wait``; beyond it the iterator raises ``RateLimitError``,
        whose ``page`` is the page to resume from. Items carry no ``meta``.

        Args:
            page: The page to start from.
            count: Searches per page request, 1 to 100.

        Yields:
            SearchSummary: Each search summary in the history, newest first.

        Raises:
            RateLimitError: When a 429's ``Retry-After`` exceeds ``max_retry_wait``.

        Examples:
            >>> async for summary in client.iterate_searches(count=100):
            ...     print(summary.id, summary.terms)
        """
        _check_page_count(page, count)
        seen: set[str] = set()
        current = page
        while True:
            try:
                result = await self.list_searches(page=current, count=count)
            except RateLimitError as error:
                if error.page is None:
                    error._set_resume_page(current)  # noqa: SLF001  # pyright: ignore[reportPrivateUsage]
                raise
            for item in result.results:
                if item.id not in seen:
                    seen.add(item.id)
                    yield item
            if not result.results or len(result.results) < count:
                return
            current += 1

    async def get_search(self, search_id: str) -> Search:
        """Get a search by its ID, with its results.

        A search that isn't in the search history raises ``NotFoundError``.

        Args:
            search_id: The search ID, ASCII letters and digits.

        Returns:
            The search, with the response's ``meta``.

        Examples:
            >>> search = await client.get_search("9J1VrsN0ku2E6xW8M5Xh3zylpfZgIcba")
            >>> search.is_complete
            True
        """
        valid = validate_search_id(search_id)
        response, meta = await self._request("GET", f"/search/{valid}")
        return cast(
            "Search", _decode_or_unexpected(response, meta, "search", operation="GET /search")
        )

    async def delete_search(self, search_id: str) -> ResponseMeta:
        """Delete a search from the search history.

        Args:
            search_id: The search ID, ASCII letters and digits.

        Returns:
            The response metadata of the ``DELETE``.

        Examples:
            >>> meta = await client.delete_search("9J1VrsN0ku2E6xW8M5Xh3zylpfZgIcba")
            >>> meta.request_id is not None
            True
        """
        valid = validate_search_id(search_id)
        _, meta = await self._request("DELETE", f"/search/{valid}", delete_search_id=valid)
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
        wait: bool,
    ) -> Search:
        values = validate_terms(terms)
        _check_depth(depth)
        key = (
            validate_idempotency_key(idempotency_key)
            if idempotency_key is not None
            else self._transport.next_key_for_call()
        )
        point = validate_coordinates(coordinates)
        body, inputs = _search_body(
            values,
            language=language,
            region=region,
            depth=depth,
            fresh=fresh,
            notify_webhooks=notify_webhooks,
            coordinates=point,
        )
        state = _SearchState(
            idempotency_key=key,
            search_inputs=inputs,
            first_sent_at=dt.datetime.fromtimestamp(self._transport.clock.now(), dt.UTC),
        )
        async_state = {"async": (not wait) or len(values) > 1}
        wait_bound = _Deadline(wait_timeout, self._transport.clock.monotonic)
        conflict_bound = None if wait else _Deadline(15.0, self._transport.clock.monotonic)
        async_decider = _async_decider(_Deadline(None, self._transport.clock.monotonic), wait_bound)
        post_default = 130.0 if wait and len(values) == 1 else 30.0
        response, meta = await self._request(
            "POST",
            "/search",
            body=body,
            request_timeout=(
                self._config.request_timeout
                if self._config.request_timeout is not None
                else post_default
            ),
            idempotency_key=key,
            search_state=state,
            is_post=True,
            async_state=async_state,
            async_decider=async_decider,
            conflict_deadline=conflict_bound,
            wait_deadline=wait_bound,
        )
        try:
            search = decode_search(_json(response), meta=_search_meta(meta, key, response))
        except (DecodeError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            if state.ambiguous:
                from alsoasked._errors import UnexpectedResponseError

                raise UnexpectedResponseError(
                    "POST /search returned 200 with a body that doesn't decode, after an "
                    "attempt whose outcome was unknown. The search may have been created and "  # pyright: ignore[reportImplicitStringConcatenation]
                    "charged. To get it without paying twice, call "
                    f'perform_search(terms, idempotency_key="{key}") again within 24 hours '
                    "of the first attempt, with the same terms in the same order and the same "
                    "options.",
                    status_code=200,
                    request_ids=response.request_ids,
                    ray_ids=response.ray_ids,
                    attempts=response.attempts,
                    idempotency_key=key,
                    content_type=response.header("Content-Type"),
                    body_excerpt=response.body.decode("utf-8", errors="replace")[:500],
                    request_id=meta.request_id,
                    ray_id=meta.ray_id,
                    credits=meta.credits,
                    rate_limit=meta.rate_limit,
                    cause=exc,
                ) from exc
            raise _unexpected_decode(
                response, meta, operation="POST /search", cause=exc, idempotency_key=key
            ) from exc
        if search.is_deleted:
            if not wait:
                return search
            raise SearchDeletedError(
                f"Search {search.id} was deleted. Perform a new search with a new "  # pyright: ignore[reportImplicitStringConcatenation]
                "idempotency_key."
                + _request_suffix_for(response, "POST /search"),
                search_id=search.id,
                idempotency_key=key,
                request_ids=response.request_ids,
                ray_ids=response.ray_ids,
                request_id=meta.request_id,
                ray_id=meta.ray_id,
                credits=meta.credits,
                rate_limit=meta.rate_limit,
            )
        if not wait:
            return search
        state.search_id = search.id
        state.last_search = search
        state.replayed = search.meta.replayed if search.meta is not None else False
        if search.is_complete:
            return search
        return await self._wait(
            search.id,
            state=state,
            wait_deadline=wait_bound,
            poll_index=0,
        )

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
        wait_timeout: float = 1200.0,
    ) -> Search:
        """Perform a search and wait until it is complete. It costs credits.

        One credit per unique term without stored results at depth 1 or 2, four at depth 3, and
        ``fresh`` charges every term. On the sandbox every term costs sandbox credits whatever
        ``fresh`` is, and terms that are equal after the server's trimming count once.

        Unlike the API's operation, this waits: one term is a synchronous request, several terms
        are polled. It typically takes 15 to 30 seconds and can block for up to 20 minutes; in a
        web request, use ``start_search`` and a webhook instead. It returns a complete search,
        which can still hold queries with the status ``error``.

        If it raises ``SearchOutcomeUnknownError``, the search may have been created and charged.
        To get it without paying twice, call ``perform_search`` again with the same terms in the
        same order, the same options and ``idempotency_key=error.idempotency_key`` before
        ``error.retry_before``.

        The SDK can't read an enclosing asyncio timeout, so to bound a search below about 100
        seconds, set ``wait_timeout`` or ``request_timeout`` (which switch to an asynchronous
        request first), or use ``start_search`` and ``wait_for_search`` with your own
        ``idempotency_key``.

        Args:
            terms: One term, or an ordered sequence of terms; a ``set`` is rejected, because its
                order changes between processes. The SDK sends them as given; the server trims
                them and merges terms that are equal after trimming.
            language: A ``Language`` constant or a raw code. The server's default is ``en``.
            region: A ``Region`` constant or a raw code. The server's default is ``us``.
            depth: The depth of the results tree, 1 to 3. The server's default is 2. Depth 3
                costs four credits per term.
            fresh: Fetch new results instead of stored ones, charging every term. The server's
                default is false.
            notify_webhooks: Send webhook events for this search. The server's default is true.
            coordinates: A point that localises the search.
            idempotency_key: A key you stored, for your own retries, a queue redelivery or a cron
                re-run; by default the SDK generates one, which is lost if the task is cancelled.
                A resend must keep the same terms in the same order. A key reused for a different
                search raises ``IdempotencyKeyMismatchError``.
            wait_timeout: The overall bound on the search, in seconds, including reading the
                final body; 20 minutes by default. Past it the call raises
                ``SearchWaitTimeoutError``.

        Returns:
            The complete search.

        Examples:
            >>> search = await client.perform_search(["when to plant broad beans"], depth=2)
            >>> search.is_complete
            True
        """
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
    ) -> Search:
        """Start a search and return at once, before it is complete. It costs credits.

        One credit per unique term without stored results at depth 1 or 2, four at depth 3, and
        ``fresh`` charges every term. On the sandbox every term costs sandbox credits whatever
        ``fresh`` is, and terms that are equal after the server's trimming count once.

        Get the results from a webhook event or ``wait_for_search``. If it raises
        ``SearchOutcomeUnknownError``, call ``perform_search`` again with the same terms in the
        same order, the same options and ``idempotency_key=error.idempotency_key`` before
        ``error.retry_before``.

        Args:
            terms: One term, or an ordered sequence of terms; a ``set`` is rejected.
            language: A ``Language`` constant or a raw code. The server's default is ``en``.
            region: A ``Region`` constant or a raw code. The server's default is ``us``.
            depth: The depth of the results tree, 1 to 3. The server's default is 2.
            fresh: Fetch new results instead of stored ones. The server's default is false.
            notify_webhooks: Send webhook events for this search. The server's default is true.
            coordinates: A point that localises the search.
            idempotency_key: A key you stored; by default the SDK generates one.

        Returns:
            The search as created, usually still running.

        Examples:
            >>> search = await client.start_search("when to plant broad beans")
            >>> (await client.wait_for_search(search.id)).is_complete
            True
        """
        return await self._perform_or_start(
            terms,
            language=language,
            region=region,
            depth=depth,
            fresh=fresh,
            notify_webhooks=notify_webhooks,
            coordinates=coordinates,
            idempotency_key=idempotency_key,
            wait_timeout=1200.0,
            wait=False,
        )

    async def wait_for_search(
        self,
        search_id: str,
        *,
        wait_timeout: float = 1200.0,
    ) -> Search:
        """Wait until an existing search is complete.

        It polls 5, 15, 35 and 75 seconds after the call starts, then every 60 seconds. A
        deleted search raises ``SearchDeletedError``.

        Args:
            search_id: The search ID, ASCII letters and digits.
            wait_timeout: The overall bound, in seconds; 20 minutes by default. Past it the call
                raises ``SearchWaitTimeoutError``.

        Returns:
            The complete search.

        Examples:
            >>> search = await client.wait_for_search("9J1VrsN0ku2E6xW8M5Xh3zylpfZgIcba")
            >>> search.is_complete
            True
        """
        valid = validate_search_id(search_id)
        state = _SearchState(
            idempotency_key="",
            search_inputs=SearchInputs(
                terms=(),
                language=None,
                region=None,
                depth=None,
                fresh=None,
                notify_webhooks=None,
                coordinates=None,
            ),
            first_sent_at=dt.datetime.fromtimestamp(self._transport.clock.now(), dt.UTC),
        )
        state.search_id = valid
        return await self._wait(
            valid,
            state=state,
            wait_deadline=_Deadline(wait_timeout, self._transport.clock.monotonic),
            poll_index=0,
            immediate=True,
        )

    async def _wait(
        self,
        search_id: str,
        *,
        state: _SearchState,
        wait_deadline: _Deadline,
        poll_index: int,
        immediate: bool = False,
    ) -> Search:
        while True:
            if immediate:
                gap = 0.0
                immediate = False
            else:
                gap = POLL_GAPS[poll_index] if poll_index < len(POLL_GAPS) else POLL_INTERVAL
                poll_index += 1
            await self._transport._async_sleep(  # noqa: SLF001  # pyright: ignore[reportPrivateUsage]
                _bounded_sleep(gap, _Deadline(None, self._transport.clock.monotonic), wait_deadline)
            )
            if wait_deadline.expired():
                raise _wait_timeout(
                    state,
                    search_id,
                    meta=state.last_meta,
                    request_ids=state.last_request_ids,
                    ray_ids=state.last_ray_ids,
                )
            remaining = wait_deadline.remaining()
            configured = self._config.request_timeout
            default_timeout = 30.0 if configured is None else configured
            response, meta = await self._request(
                "GET",
                f"/search/{search_id}",
                request_timeout=(
                    default_timeout
                    if remaining is None
                    else min(default_timeout, max(0.0, remaining))
                ),
                search_state=state,
                search_id=search_id,
                idempotency_key=state.idempotency_key or None,
                poll=True,
                wait_deadline=wait_deadline,
            )
            search = cast(
                "Search", _decode_or_unexpected(response, meta, "search", operation="GET /search")
            )
            state.last_search = search
            state.last_meta = meta
            state.last_request_ids = response.request_ids
            state.last_ray_ids = response.ray_ids
            if search.is_deleted:
                raise SearchDeletedError(
                    f"Search {search.id} was deleted while waiting for it. "  # pyright: ignore[reportImplicitStringConcatenation]
                    "Perform a new search to get results."
                    + _request_suffix_for(response, "GET /search"),
                    search_id=search.id,
                    idempotency_key=state.idempotency_key or None,
                    request_ids=response.request_ids,
                    ray_ids=response.ray_ids,
                    request_id=meta.request_id,
                    ray_id=meta.ray_id,
                    credits=meta.credits,
                    rate_limit=meta.rate_limit,
                )
            if search.is_complete:
                completed = _with_search_meta(search, meta, state.idempotency_key or None, response)
                if state.replayed and completed.meta is not None:
                    import dataclasses

                    completed = dataclasses.replace(
                        completed,
                        meta=dataclasses.replace(completed.meta, replayed=True),
                    )
                return completed

    def new_idempotency_key(self) -> str:
        """Return a new idempotency key, a random UUID v4, to store before the call.

        Returns:
            The key.

        Examples:
            >>> key = client.new_idempotency_key()
            >>> len(key)
            36
        """
        return self._transport.new_idempotency_key()
