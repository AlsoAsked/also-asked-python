"""The logger client option and per-call overrides."""

from __future__ import annotations

import logging
import warnings
from typing import TYPE_CHECKING, cast

import httpx2
import pytest
from typing_extensions import override

from alsoasked import (
    AlsoAskedClient,
    AsyncAlsoAskedClient,
    ConfigurationError,
    InvalidArgumentError,
    RateLimitError,
    ServerError,
)

if TYPE_CHECKING:
    from collections.abc import Callable

KEY = "aa-sandbox-" + "0" * 32
BASE = "http://127.0.0.1:9/v1.1"
JSON = {"Content-Type": "application/json"}


def _account() -> httpx2.Response:
    return httpx2.Response(200, json={"id": "acct"})


def _search(status: str = "success") -> httpx2.Response:
    return httpx2.Response(
        200,
        content=f'{{"id":"abc123","status":"{status}","queries":[]}}'.encode(),
        headers=JSON,
    )


def _internal_server() -> httpx2.Response:
    return httpx2.Response(500, json={"status": "internal_server", "message": "x"})


def _http(handler: Callable[[httpx2.Request], httpx2.Response]) -> httpx2.Client:
    return httpx2.Client(transport=httpx2.MockTransport(handler))


def _async_http(
    handler: Callable[[httpx2.Request], httpx2.Response],
) -> httpx2.AsyncClient:
    async def async_handler(request: httpx2.Request) -> httpx2.Response:
        return handler(request)

    return httpx2.AsyncClient(transport=httpx2.MockTransport(async_handler))


def test_logger_gets_attempt_response_and_retry_messages_without_the_key() -> None:
    messages: list[str] = []
    replies = iter([httpx2.Response(500, content=b"bad", headers=JSON), _account()])
    client = AlsoAskedClient(
        KEY,
        base_url=BASE,
        max_retries=1,
        http_client=_http(lambda _request: next(replies)),
        logger=messages.append,
    )
    assert client.get_account().id == "acct"
    assert any("GET /account attempt 1" in message for message in messages)
    assert any("response 500" in message for message in messages)
    assert any("retrying" in message for message in messages)
    assert any("response 200" in message for message in messages)
    assert all(KEY not in message for message in messages)


def test_from_env_accepts_a_logger(monkeypatch: pytest.MonkeyPatch) -> None:
    messages: list[str] = []
    monkeypatch.setenv("ALSOASKED_API_KEY", KEY)
    monkeypatch.delenv("ALSOASKED_BASE_URL", raising=False)
    client = AlsoAskedClient.from_env(
        base_url=BASE,
        http_client=_http(lambda _request: _account()),
        logger=messages.append,
    )
    assert client.get_account().id == "acct"
    assert messages
    assert all(KEY not in message for message in messages)


def test_a_non_callable_logger_is_a_configuration_error() -> None:
    with pytest.raises(ConfigurationError, match="logger"):
        _ = AlsoAskedClient(KEY, logger=cast("object", 1))  # type: ignore[arg-type]


@pytest.mark.parametrize("client", [AlsoAskedClient, AsyncAlsoAskedClient])
def test_an_async_logger_is_a_configuration_error_at_construction(
    client: type[AlsoAskedClient | AsyncAlsoAskedClient],
) -> None:
    async def logger(_message: str) -> None:
        return None

    with pytest.raises(ConfigurationError, match="async"):
        _ = client(KEY, logger=cast("Callable[[str], None]", logger))


def test_a_logger_returning_an_awaitable_is_closed_and_dropped() -> None:
    class AsyncCallable:
        async def __call__(self, _message: str) -> None:
            return None

    async def coroutine(_message: str) -> None:
        return None

    for logger in (AsyncCallable(), lambda message: coroutine(message)):
        client = AlsoAskedClient(
            KEY,
            base_url=BASE,
            http_client=_http(lambda _request: _account()),
            logger=cast("Callable[[str], None]", logger),
        )
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            assert client.get_account().id == "acct"
        assert not [
            warning
            for warning in caught
            if issubclass(warning.category, RuntimeWarning)
            and "was never awaited" in str(warning.message)
        ]


def test_a_logging_logger_gets_debug_diagnostics_without_the_key(
    caplog: pytest.LogCaptureFixture,
) -> None:
    logger = logging.getLogger("alsoasked.tests.logger")
    client = AlsoAskedClient(
        KEY,
        base_url=BASE,
        http_client=_http(lambda _request: _account()),
        logger=logger,
    )
    with caplog.at_level(logging.DEBUG, logger=logger.name):
        assert client.get_account().id == "acct"
    records = [record for record in caplog.records if record.name == logger.name]
    messages = [record.getMessage() for record in records]
    assert any("GET /account attempt 1" in message for message in messages)
    assert any("response 200" in message for message in messages)
    assert all(record.levelno == logging.DEBUG for record in records)
    assert all(KEY not in message for message in messages)


def test_a_logging_logger_adapter_gets_debug_diagnostics(
    caplog: pytest.LogCaptureFixture,
) -> None:
    logger = logging.getLogger("alsoasked.tests.adapter")
    adapter = logging.LoggerAdapter(logger, {"request": 1})
    client = AlsoAskedClient(
        KEY,
        base_url=BASE,
        http_client=_http(lambda _request: _account()),
        logger=adapter,
    )
    with caplog.at_level(logging.DEBUG, logger=logger.name):
        assert client.get_account().id == "acct"
    records = [record for record in caplog.records if record.name == logger.name]
    assert any("GET /account attempt 1" in record.getMessage() for record in records)
    assert all(record.levelno == logging.DEBUG for record in records)


class _ThrowingLogger(logging.Logger):
    @override
    def debug(self, msg: object, *args: object, **kwargs: object) -> None:
        raise RuntimeError("logger failed")


def test_a_throwing_logger_keeps_a_created_search_and_its_key() -> None:
    key = "1f3b3bb6-1b7b-4b2d-9a4d-1bb5f7f0c0f1"

    def throwing(_message: str) -> None:
        raise RuntimeError("logger failed")

    for logger in (throwing, _ThrowingLogger("alsoasked.tests.throwing")):
        client = AlsoAskedClient(
            KEY,
            base_url=BASE,
            http_client=_http(lambda _request: _search()),
            logger=logger,
        )
        search = client.perform_search("beans", idempotency_key=key)
        assert search.id == "abc123"
        assert search.meta is not None
        assert search.meta.idempotency_key == key


@pytest.mark.anyio
async def test_the_async_logger_gets_diagnostics_without_the_key() -> None:
    messages: list[str] = []
    http = _async_http(lambda _request: _account())
    client = AsyncAlsoAskedClient(KEY, base_url=BASE, http_client=http, logger=messages.append)
    assert (await client.get_account()).id == "acct"
    assert any("GET /account attempt 1" in message for message in messages)
    assert any("response 200" in message for message in messages)
    assert all(KEY not in message for message in messages)


CALL_NAMES = [
    "get_account",
    "list_searches",
    "iterate_searches",
    "get_search",
    "delete_search",
    "perform_search",
    "start_search",
    "wait_for_search",
]


def _invoke_operation(
    client: AlsoAskedClient,
    name: str,
    *,
    request_timeout: float | None = None,
    max_retries: int | None = None,
    max_retry_wait: float | None = None,
) -> object:
    if name == "get_account":
        return client.get_account(
            request_timeout=request_timeout,
            max_retries=max_retries,
            max_retry_wait=max_retry_wait,
        )
    if name == "list_searches":
        return client.list_searches(
            request_timeout=request_timeout,
            max_retries=max_retries,
            max_retry_wait=max_retry_wait,
        )
    if name == "iterate_searches":
        return list(
            client.iterate_searches(
                request_timeout=request_timeout,
                max_retries=max_retries,
                max_retry_wait=max_retry_wait,
            )
        )
    if name == "get_search":
        return client.get_search(
            "abc123",
            request_timeout=request_timeout,
            max_retries=max_retries,
            max_retry_wait=max_retry_wait,
        )
    if name == "delete_search":
        return client.delete_search(
            "abc123",
            request_timeout=request_timeout,
            max_retries=max_retries,
            max_retry_wait=max_retry_wait,
        )
    if name == "perform_search":
        return client.perform_search(
            "beans",
            request_timeout=request_timeout,
            max_retries=max_retries,
            max_retry_wait=max_retry_wait,
        )
    if name == "start_search":
        return client.start_search(
            "beans",
            request_timeout=request_timeout,
            max_retries=max_retries,
            max_retry_wait=max_retry_wait,
        )
    return client.wait_for_search(
        "abc123",
        request_timeout=request_timeout,
        max_retries=max_retries,
        max_retry_wait=max_retry_wait,
    )


def _invoke_with(client: AlsoAskedClient, name: str, keyword: str, value: object) -> object:
    if keyword == "request_timeout":
        return _invoke_operation(client, name, request_timeout=cast("float", value))
    if keyword == "max_retries":
        return _invoke_operation(client, name, max_retries=cast("int", value))
    return _invoke_operation(client, name, max_retry_wait=cast("float", value))


@pytest.mark.parametrize(
    ("keyword", "argument", "value"),
    [
        ("request_timeout", "request_timeout", 0),
        ("request_timeout", "request_timeout", -1),
        ("request_timeout", "request_timeout", float("nan")),
        ("request_timeout", "request_timeout", float("inf")),
        ("max_retries", "max_retries", -1),
        ("max_retries", "max_retries", 1.5),
        ("max_retry_wait", "max_retry_wait", -1),
        ("max_retry_wait", "max_retry_wait", float("nan")),
        ("max_retry_wait", "max_retry_wait", float("inf")),
    ],
)
def test_invalid_call_overrides_raise_and_send_nothing(
    keyword: str, argument: str, value: object
) -> None:
    seen: list[httpx2.Request] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        seen.append(request)
        return _account()

    client = AlsoAskedClient(KEY, base_url=BASE, http_client=_http(handler))
    for name in CALL_NAMES:
        with pytest.raises(InvalidArgumentError) as caught:
            _ = _invoke_with(client, name, keyword, value)
        assert caught.value.argument == argument
    assert seen == []


async def _invoke_async_with(client: AsyncAlsoAskedClient, keyword: str, value: object) -> object:
    if keyword == "request_timeout":
        return await client.get_account(request_timeout=cast("float", value))
    if keyword == "max_retries":
        return await client.get_account(max_retries=cast("int", value))
    return await client.get_account(max_retry_wait=cast("float", value))


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("keyword", "argument"),
    [
        ("request_timeout", "request_timeout"),
        ("max_retries", "max_retries"),
        ("max_retry_wait", "max_retry_wait"),
    ],
)
async def test_invalid_async_call_overrides_raise_and_send_nothing(
    keyword: str, argument: str
) -> None:
    seen: list[httpx2.Request] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        seen.append(request)
        return _account()

    http = _async_http(handler)
    client = AsyncAlsoAskedClient(KEY, base_url=BASE, http_client=http)
    options: dict[str, object] = {
        "request_timeout": 0,
        "max_retries": -1,
        "max_retry_wait": -1,
    }
    value = options[keyword]
    with pytest.raises(InvalidArgumentError) as caught:
        _ = await _invoke_async_with(client, keyword, value)
    assert caught.value.argument == argument
    assert seen == []


def test_per_call_max_retries_override_applies_to_operations_and_polls() -> None:
    seen: list[str] = []

    def always_500(request: httpx2.Request) -> httpx2.Response:
        seen.append(request.method)
        return _internal_server()

    client = AlsoAskedClient(
        KEY,
        base_url=BASE,
        max_retries=2,
        http_client=_http(always_500),
    )
    with pytest.raises(ServerError):
        _ = client.get_account(max_retries=0)
    assert seen == ["GET"]

    seen.clear()
    with pytest.raises(ServerError):
        _ = client.wait_for_search("abc123", max_retries=0)
    assert seen == ["GET"]

    seen.clear()
    with pytest.raises(ServerError):
        _ = list(client.iterate_searches(max_retries=0))
    assert seen == ["GET"]


def test_per_call_max_retry_wait_override_stops_the_429_retry() -> None:
    seen: list[httpx2.Request] = []

    def limited(request: httpx2.Request) -> httpx2.Response:
        seen.append(request)
        return httpx2.Response(
            429,
            json={"status": "rate_limit_exceeded", "message": "slow"},
            headers={"Retry-After": "2"},
        )

    client = AlsoAskedClient(
        KEY,
        base_url=BASE,
        max_retries=2,
        max_retry_wait=60,
        http_client=_http(limited),
    )
    with pytest.raises(RateLimitError) as caught:
        _ = client.get_account(max_retry_wait=0)
    assert caught.value.retry_after == 2.0
    assert len(seen) == 1


def test_per_call_request_timeout_override_reaches_attempts_and_polls() -> None:
    timeouts: list[float | None] = []

    def record(request: httpx2.Request) -> httpx2.Response:
        timeout = request.extensions.get("timeout")
        timeouts.append(timeout["read"] if isinstance(timeout, dict) else None)
        if request.url.path.endswith("/account"):
            return _account()
        if request.method == "POST":
            return _search()
        return _search()

    client = AlsoAskedClient(KEY, base_url=BASE, http_client=_http(record))
    _ = client.get_account(request_timeout=7.5)
    assert timeouts[-1] == 7.5
    _ = client.perform_search("beans", request_timeout=90.0)
    assert timeouts[-1] == 90.0
    _ = client.wait_for_search("abc123", wait_timeout=0, request_timeout=8.0)
    assert timeouts[-1] == 8.0


def test_per_call_overrides_do_not_change_the_client_defaults() -> None:
    seen: list[httpx2.Request] = []

    def always_500(request: httpx2.Request) -> httpx2.Response:
        seen.append(request)
        return _internal_server()

    client = AlsoAskedClient(
        KEY,
        base_url=BASE,
        max_retries=1,
        http_client=_http(always_500),
    )
    with pytest.raises(ServerError):
        _ = client.get_account(max_retries=0)
    assert len(seen) == 1
    seen.clear()
    with pytest.raises(ServerError):
        _ = client.get_account()
    assert len(seen) == 2
