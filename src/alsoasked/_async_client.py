# The stub's bodies only raise NotImplementedError, so no parameter is read yet. Remove this
# line with the first real body (plan section 6 step 4).
# pyright: reportUnusedParameter=false
"""The asyncio client (plan sections 2.1 to 2.10). asyncio only in v1; trio isn't supported."""

import types
from collections.abc import AsyncIterator, Sequence
from typing import Self, final

import httpx2

from alsoasked._enums import Environment
from alsoasked._locales import Language, Region
from alsoasked._models import Account, Coordinates, ResponseMeta, Search, SearchPage, SearchSummary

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
            http_client: An httpx2 async client that supplies the transport (TLS, proxy, connection
                pool). The SDK sets the URL, headers, timeouts and ``follow_redirects=False`` on
                every request. Unit tests pass
                ``httpx2.AsyncClient(transport=httpx2.MockTransport(...))``.
            user_agent_suffix: Text appended to the User-Agent after a space.

        Raises:
            NotImplementedError: Always; this is the signature-only stub.
        """
        raise NotImplementedError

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

        Raises:
            NotImplementedError: Always; this is the signature-only stub.
        """
        raise NotImplementedError

    @property
    def environment(self) -> Environment | None:
        """``live`` or ``sandbox``, or ``None`` for a custom base URL with an unknown key prefix.

        Raises:
            NotImplementedError: Always; this is the signature-only stub.
        """
        raise NotImplementedError

    async def close(self) -> None:
        """Close the HTTP client this client created; an injected ``http_client`` stays open.

        Raises:
            NotImplementedError: Always; this is the signature-only stub.
        """
        raise NotImplementedError

    async def __aenter__(self) -> Self:
        """Return the client, so ``async with`` closes it at the end.

        Returns:
            The client.

        Raises:
            NotImplementedError: Always; this is the signature-only stub.
        """
        raise NotImplementedError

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

        Raises:
            NotImplementedError: Always; this is the signature-only stub.
        """
        raise NotImplementedError

    async def get_account(self) -> Account:
        """Get the account the API key belongs to, with its credits.

        Returns:
            The account, with the response's ``meta``.

        Raises:
            NotImplementedError: Always; this is the signature-only stub.
        """
        raise NotImplementedError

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

        Raises:
            NotImplementedError: Always; this is the signature-only stub.
        """
        raise NotImplementedError

    def iterate_searches(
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

        Returns:
            An async iterator over the search history.

        Raises:
            NotImplementedError: Always; this is the signature-only stub.
        """
        raise NotImplementedError

    async def get_search(self, search_id: str) -> Search:
        """Get a search by its ID, with its results.

        A search that isn't in the search history raises ``NotFoundError``.

        Args:
            search_id: The search ID, ASCII letters and digits.

        Returns:
            The search, with the response's ``meta``.

        Raises:
            NotImplementedError: Always; this is the signature-only stub.
        """
        raise NotImplementedError

    async def delete_search(self, search_id: str) -> ResponseMeta:
        """Delete a search from the search history.

        Args:
            search_id: The search ID, ASCII letters and digits.

        Returns:
            The response metadata of the ``DELETE``.

        Raises:
            NotImplementedError: Always; this is the signature-only stub.
        """
        raise NotImplementedError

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

        Raises:
            NotImplementedError: Always; this is the signature-only stub.
        """
        raise NotImplementedError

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
        ``SearchOutcomeUnknownError``, call ``start_search`` again with the same terms in the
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

        Raises:
            NotImplementedError: Always; this is the signature-only stub.
        """
        raise NotImplementedError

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

        Raises:
            NotImplementedError: Always; this is the signature-only stub.
        """
        raise NotImplementedError

    def new_idempotency_key(self) -> str:
        """Return a new idempotency key, a random UUID v4, to store before the call.

        Returns:
            The key.

        Raises:
            NotImplementedError: Always; this is the signature-only stub.
        """
        raise NotImplementedError
