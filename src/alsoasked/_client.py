"""The synchronous client (plan sections 2.1 to 2.10)."""

import dataclasses
import datetime as dt
import json
import os
import types
from collections.abc import Callable, Iterator, Sequence
from typing import Self, cast, final

import httpx2

from alsoasked._codec import DecodeError, decode_account, decode_page, decode_search
from alsoasked._enums import Environment
from alsoasked._errors import (
    InvalidArgumentError,
    RateLimitError,
    SearchDeletedError,
    SearchWaitTimeoutError,
)
from alsoasked._locales import Language, Region
from alsoasked._messages import request_suffix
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
    ASYNC_FIRST_MARGIN,
    POLL_GAPS,
    POLL_INTERVAL,
    SERVER_SYNCHRONOUS_WAIT,
    ClientConfig,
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

__all__ = ["AlsoAskedClient"]


@final
class AlsoAskedClient:
    """The synchronous AlsoAsked API client.

    The client is immutable after construction and safe to share across threads. Create it in each
    worker process after a fork. Use it as a context manager, or call ``close``, to close the HTTP
    client it created; closing is optional, and an injected ``http_client`` is never closed.

    Every duration is in seconds. Every call also takes ``deadline``, an overall bound in seconds
    on the call: its attempts, body reads, retries and sleeps. Under the defaults a call that isn't
    a wait can block for about 2.5 minutes before its last response headers, and reading a large
    body adds time that only ``deadline`` bounds.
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
        http_client: httpx2.Client | None = None,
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
            http_client: An httpx2 client that supplies the transport (TLS, proxy, connection
                pool). The SDK sets the URL, headers, timeouts and ``follow_redirects=False`` on
                every request. Unit tests pass
                ``httpx2.Client(transport=httpx2.MockTransport(...))``.
            user_agent_suffix: Text appended to the User-Agent after a space.

        Examples:
            >>> from alsoasked import AlsoAskedClient
            >>> client = AlsoAskedClient("aa-sandbox-" + "0" * 32)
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
        )
        self._transport = Transport(self._config)
        self._http = http_client if http_client is not None else httpx2.Client()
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
        http_client: httpx2.Client | None = None,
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
            >>> client = AlsoAskedClient.from_env()
            >>> client.environment
            <Environment.SANDBOX: 'sandbox'>
        """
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

    def close(self) -> None:
        """Close the HTTP client this client created; an injected ``http_client`` stays open."""
        if not self._closed:
            self._closed = True
            if self._owns_http:
                self._http.close()

    def __enter__(self) -> Self:
        """Return the client, so ``with`` closes it at the end.

        Returns:
            The result.

        Examples:
            >>> with AlsoAskedClient("aa-sandbox-" + "0" * 32) as client:
            ...     client.environment
            <Environment.SANDBOX: 'sandbox'>
        """
        return self

    def __exit__(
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
        self.close()

    # -- operations -----------------------------------------------------------

    def _request(
        self,
        method: str,
        path: str,
        *,
        body: dict[str, object] | None = None,
        deadline: float | None,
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
        bound = _Deadline(deadline, self._transport.clock.monotonic)
        timeout = self._config.request_timeout if request_timeout is None else request_timeout
        if timeout is None:
            timeout = 30.0
        return self._transport.request_sync(
            self._http,
            method,
            path,
            body=body,
            idempotency_key=idempotency_key,
            request_timeout=timeout,
            deadline=bound,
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

    def get_account(self, *, deadline: float | None = None) -> Account:
        """Get the account the API key belongs to, with its credits.

        Args:
            deadline: The overall bound on the call, in seconds; none by default.

        Returns:
            The account, with the response's ``meta``.

        Examples:
            >>> account = client.get_account()
            >>> account.credits >= 0
            True
        """
        response, meta = self._request("GET", "/account", deadline=deadline)
        return cast(
            "Account", _decode_or_unexpected(response, meta, "account", operation="GET /account")
        )

    def list_searches(
        self,
        *,
        page: int | None = None,
        count: int | None = None,
        deadline: float | None = None,
    ) -> SearchPage:
        """Get one page of the search history, newest first.

        Only the inputs you set are sent. Its ``meta.rate_limit`` paces a long walk; for every
        page, use ``iterate_searches``.

        Args:
            page: The page number. The server's default is 1.
            count: Searches per page, 1 to 100. The server's default is 10.
            deadline: The overall bound on the call, in seconds; none by default.

        Returns:
            The page.

        Examples:
            >>> page = client.list_searches(count=20)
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
        response, meta = self._request("GET", path, deadline=deadline)
        return cast(
            "SearchPage", _decode_or_unexpected(response, meta, "page", operation="GET /search")
        )

    def iterate_searches(
        self,
        *,
        page: int = 1,
        count: int = 100,
        deadline: float | None = None,
    ) -> Iterator[SearchSummary]:
        """Iterate over the whole search history, newest first, deleted searches included.

        It skips searches it has already yielded and stops on an empty or short page. A 429 is
        retried within ``max_retry_wait``; beyond it the iterator raises ``RateLimitError``,
        whose ``page`` is the page to resume from. Items carry no ``meta``.

        Args:
            page: The page to start from.
            count: Searches per page request, 1 to 100.
            deadline: The overall bound on each page request, in seconds; none by default.

        Yields:
            SearchSummary: Each search summary in the history, newest first.

        Raises:
            RateLimitError: When a 429's ``Retry-After`` exceeds ``max_retry_wait``.

        Examples:
            >>> for summary in client.iterate_searches(count=100):
            ...     print(summary.id, summary.terms)
        """
        _check_page_count(page, count)
        seen: set[str] = set()
        current = page
        while True:
            try:
                result = self.list_searches(page=current, count=count, deadline=deadline)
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

    def get_search(self, search_id: str, *, deadline: float | None = None) -> Search:
        """Get a search by its ID, with its results.

        A search that isn't in the search history raises ``NotFoundError``.

        Args:
            search_id: The search ID, ASCII letters and digits.
            deadline: The overall bound on the call, in seconds; none by default. Reading a
                large search's body has no other total bound.

        Returns:
            The search, with the response's ``meta``.

        Examples:
            >>> search = client.get_search("9J1VrsN0ku2E6xW8M5Xh3zylpfZgIcba")
            >>> search.is_complete
            True
        """
        valid = validate_search_id(search_id)
        response, meta = self._request("GET", f"/search/{valid}", deadline=deadline)
        return cast(
            "Search", _decode_or_unexpected(response, meta, "search", operation="GET /search")
        )

    def delete_search(self, search_id: str, *, deadline: float | None = None) -> ResponseMeta:
        """Delete a search from the search history.

        Args:
            search_id: The search ID, ASCII letters and digits.
            deadline: The overall bound on the call, in seconds; none by default.

        Returns:
            The response metadata of the ``DELETE``.

        Examples:
            >>> meta = client.delete_search("9J1VrsN0ku2E6xW8M5Xh3zylpfZgIcba")
            >>> meta.request_id is not None
            True
        """
        valid = validate_search_id(search_id)
        _, meta = self._request(
            "DELETE", f"/search/{valid}", deadline=deadline, delete_search_id=valid
        )
        return meta

    def _perform_or_start(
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
        bound = _Deadline(deadline, self._transport.clock.monotonic)
        wait_bound = _Deadline(wait_timeout, self._transport.clock.monotonic)
        conflict_bound = None if wait else _Deadline(15.0, self._transport.clock.monotonic)
        async_decider = _async_decider(bound, wait_bound)
        post_default = 130.0 if wait and len(values) == 1 else 30.0
        response, meta = self._request(
            "POST",
            "/search",
            body=body,
            deadline=deadline,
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
                "idempotency_key." + _request_suffix_for(response, "POST /search"),
                search_id=search.id,
                idempotency_key=key,
                request_ids=response.request_ids,
                ray_ids=response.ray_ids,
                request_id=meta.request_id,
                ray_id=meta.ray_id,
                credits=meta.credits,
                rate_limit=meta.rate_limit,
            )
        state.search_id = search.id
        state.last_search = search
        state.replayed = search.meta.replayed if search.meta is not None else False
        if not wait:
            return search
        if search.is_complete:
            return search
        return self._wait_sync(
            search.id,
            state=state,
            deadline=bound,
            wait_deadline=wait_bound,
            poll_index=0,
        )

    def perform_search(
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
        deadline: float | None = None,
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
                re-run; by default the SDK generates one. A resend must keep the same terms in
                the same order. A key reused for a different search raises
                ``IdempotencyKeyMismatchError``.
            wait_timeout: The overall bound on the search, in seconds, including reading the
                final body; 20 minutes by default. Past it the call raises
                ``SearchWaitTimeoutError``.
            deadline: The overall bound on the call, in seconds; none by default.

        Returns:
            The complete search.

        Examples:
            >>> search = client.perform_search(["when to plant broad beans"], depth=2)
            >>> search.is_complete
            True
        """
        return self._perform_or_start(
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
            wait=True,
        )

    def start_search(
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
            deadline: The overall bound on the call, in seconds; none by default.

        Returns:
            The search as created, usually still running.

        Examples:
            >>> search = client.start_search("when to plant broad beans")
            >>> client.wait_for_search(search.id).is_complete
            True
        """
        return self._perform_or_start(
            terms,
            language=language,
            region=region,
            depth=depth,
            fresh=fresh,
            notify_webhooks=notify_webhooks,
            coordinates=coordinates,
            idempotency_key=idempotency_key,
            wait_timeout=1200.0,
            deadline=deadline,
            wait=False,
        )

    def wait_for_search(
        self,
        search_id: str,
        *,
        wait_timeout: float = 1200.0,
        deadline: float | None = None,
    ) -> Search:
        """Wait until an existing search is complete.

        It polls 5, 15, 35 and 75 seconds after the call starts, then every 60 seconds. A
        deleted search raises ``SearchDeletedError``.

        Args:
            search_id: The search ID, ASCII letters and digits.
            wait_timeout: The overall bound, in seconds; 20 minutes by default. Past it the call
                raises ``SearchWaitTimeoutError``.
            deadline: The overall bound on the call, in seconds; none by default.

        Returns:
            The complete search.

        Examples:
            >>> search = client.wait_for_search("9J1VrsN0ku2E6xW8M5Xh3zylpfZgIcba")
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
        return self._wait_sync(
            valid,
            state=state,
            deadline=_Deadline(deadline, self._transport.clock.monotonic),
            wait_deadline=_Deadline(wait_timeout, self._transport.clock.monotonic),
            poll_index=0,
            immediate=True,
        )

    def _wait_sync(
        self,
        search_id: str,
        *,
        state: _SearchState,
        deadline: _Deadline,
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
            sleep = _bounded_sleep(gap, deadline, wait_deadline)
            self._transport._sleep(  # noqa: SLF001  # pyright: ignore[reportPrivateUsage]
                sleep
            )
            if wait_deadline.expired() or (deadline.remaining() is not None and deadline.expired()):
                raise _wait_timeout(
                    state,
                    search_id,
                    meta=state.last_meta,
                    request_ids=state.last_request_ids,
                    ray_ids=state.last_ray_ids,
                )
            remaining = [
                value
                for value in (deadline.remaining(), wait_deadline.remaining())
                if value is not None
            ]
            poll_bound = max(0.0, min(remaining)) if remaining else None
            configured = self._config.request_timeout
            default_timeout = 30.0 if configured is None else configured
            response, meta = self._request(
                "GET",
                f"/search/{search_id}",
                deadline=poll_bound,
                request_timeout=(
                    default_timeout if poll_bound is None else min(default_timeout, poll_bound)
                ),
                search_state=state,
                search_id=search_id,
                idempotency_key=state.idempotency_key or None,
                poll=True,
                wait_deadline=wait_deadline,
            )
            search = cast(
                "Search",
                _decode_or_unexpected(response, meta, "search", operation="GET /search"),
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


def _unexpected_decode(
    response: Response,
    meta: ResponseMeta,
    *,
    operation: str,
    cause: BaseException,
    idempotency_key: str | None = None,
) -> BaseException:
    from alsoasked._errors import UnexpectedResponseError

    body = response.body
    content_type = response.header("Content-Type")
    when = dt.datetime.fromtimestamp(response.arrived_at, dt.UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    message = "The AlsoAsked API returned HTTP 200 with a body that doesn't decode."
    message += (
        f" Request IDs: {', '.join(response.request_ids)}."
        if response.request_ids
        else f" No request ID; last response at {when}, {operation}."
    )
    return UnexpectedResponseError(
        message,
        status_code=200,
        request_ids=response.request_ids,
        ray_ids=response.ray_ids,
        attempts=response.attempts,
        content_type=content_type,
        body_excerpt=body.decode("utf-8", errors="replace")[:500],
        idempotency_key=idempotency_key,
        request_id=meta.request_id,
        ray_id=meta.ray_id,
        credits=meta.credits,
        rate_limit=meta.rate_limit,
        cause=cause,
    )


def _decode_or_unexpected(
    response: Response, meta: ResponseMeta, kind: str, *, operation: str
) -> object:
    """Decode a successful body, turning any malformed 2xx into UnexpectedResponseError.

    Args:
        response: The response.
        meta: The meta.
        kind: The kind.
        operation: The operation.

    Returns:
        The result.

    """  # noqa: DOC501, DOC503 - the helper returns an SDK error
    try:
        wire = _json(response)
        if kind == "account":
            return decode_account(wire, meta=meta)
        if kind == "page":
            return decode_page(wire, meta=meta)
        return decode_search(wire, meta=meta)
    except (DecodeError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise _unexpected_decode(response, meta, operation=operation, cause=exc) from exc


def _json(response: Response) -> object:
    body = response.body
    if not body:
        msg = "empty body"
        raise DecodeError(msg)
    return cast("object", json.loads(body))


def _search_body(
    terms: tuple[str, ...],
    *,
    language: Language | str | None,
    region: Region | str | None,
    depth: int | None,
    fresh: bool | None,
    notify_webhooks: bool | None,
    coordinates: Coordinates | None,
) -> tuple[dict[str, object], SearchInputs]:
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


def _search_meta(meta: ResponseMeta, key: str, response: Response) -> ResponseMeta:
    replayed = response.header("Idempotent-Replayed") == "true"
    return ResponseMeta(
        request_id=meta.request_id,
        ray_id=meta.ray_id,
        credits=meta.credits,
        rate_limit=meta.rate_limit,
        idempotency_key=key,
        replayed=replayed,
    )


def _with_search_meta(
    search: Search, meta: ResponseMeta, key: str | None, response: Response
) -> Search:
    return dataclasses.replace(
        search, meta=_search_meta(meta, key, response) if key is not None else meta
    )


def _check_depth(depth: int | None) -> None:
    if depth is not None and (isinstance(depth, bool) or not isinstance(depth, int)):  # pyright: ignore[reportUnnecessaryIsInstance]
        raise InvalidArgumentError("depth", "depth must be an integer from 1 to 3.")


def _check_page_count(page: int | None, count: int | None) -> None:
    if page is not None and (
        isinstance(page, bool) or not isinstance(page, int)  # pyright: ignore[reportUnnecessaryIsInstance]
    ):
        raise InvalidArgumentError("page", "page must be an integer.")
    if count is not None and (
        isinstance(count, bool) or not isinstance(count, int)  # pyright: ignore[reportUnnecessaryIsInstance]
    ):
        raise InvalidArgumentError("count", "count must be an integer.")


def _async_decider(deadline: _Deadline, wait_deadline: _Deadline) -> Callable[[float], bool]:
    def decide(effective_timeout: float) -> bool:
        remaining = [effective_timeout, wait_deadline.remaining(), deadline.remaining()]
        return any(
            value is not None and value < SERVER_SYNCHRONOUS_WAIT + ASYNC_FIRST_MARGIN
            for value in remaining
        )

    return decide


def _request_suffix_for(response: Response, operation: str) -> str:
    """Append the request-ID sentence for an error raised from a response.

    Args:
        response: The response.
        operation: The operation label, for example ``GET /search``.

    Returns:
        The sentence, beginning with a space.
    """
    return request_suffix(
        response.request_ids,
        response.ray_ids,
        method=operation.split(" ", maxsplit=1)[0],
        path=operation.split(" ")[1],
        last_response_at=response.arrived_at,
        last_attempt_at=None,
    )


def _bounded_sleep(gap: float, deadline: _Deadline, wait_deadline: _Deadline) -> float:
    remaining = [
        value for value in (deadline.remaining(), wait_deadline.remaining()) if value is not None
    ]
    if not remaining:
        return gap
    return min(gap, *remaining)


def _wait_timeout(
    state: _SearchState,
    search_id: str,
    *,
    meta: ResponseMeta | None = None,
    request_ids: tuple[str, ...] = (),
    ray_ids: tuple[str, ...] = (),
) -> SearchWaitTimeoutError:
    message = (
        f'Search {search_id} is still running. Call wait_for_search("{search_id}") to keep '
        "waiting; don't perform it again."
    )
    suffix = (
        request_suffix(
            request_ids,
            ray_ids,
            method="GET",
            path=f"/search/{search_id}",
            last_response_at=None,
            last_attempt_at=None,
        )
        if request_ids or ray_ids
        else ""
    )
    return SearchWaitTimeoutError(
        message + suffix,
        search_id=search_id,
        last_search=state.last_search,
        idempotency_key=state.idempotency_key or None,
        request_ids=request_ids,
        ray_ids=ray_ids,
        request_id=meta.request_id if meta else None,
        ray_id=meta.ray_id if meta else None,
        credits=meta.credits if meta else None,
        rate_limit=meta.rate_limit if meta else None,
    )
