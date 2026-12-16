"""httpx2 client injection, ownership and lifecycle tests."""

from typing import cast, get_type_hints

import httpx2
import pytest

from alsoasked import AlsoAskedClient, AsyncAlsoAskedClient, ConfigurationError, Environment

KEY = "aa-sandbox-0000000000000000"


def handler(request: httpx2.Request) -> httpx2.Response:
    return httpx2.Response(200, json={"path": request.url.path})


async def async_handler(request: httpx2.Request) -> httpx2.Response:
    return httpx2.Response(200, json={"path": request.url.path})


def test_mock_transport_answers_a_sync_client() -> None:
    with httpx2.Client(transport=httpx2.MockTransport(handler)) as http_client:
        assert http_client.get("https://example.invalid/v1.1/account").json() == {
            "path": "/v1.1/account"
        }
        client = AlsoAskedClient(KEY, environment=Environment.SANDBOX, http_client=http_client)
        assert client.environment is Environment.SANDBOX


@pytest.mark.anyio
async def test_mock_transport_answers_an_async_client() -> None:
    async with httpx2.AsyncClient(transport=httpx2.MockTransport(async_handler)) as http_client:
        response = await http_client.get("https://example.invalid/v1.1/account")
        assert response.json() == {"path": "/v1.1/account"}
        client = AsyncAlsoAskedClient(KEY, environment=Environment.SANDBOX, http_client=http_client)
        assert client.environment is Environment.SANDBOX


@pytest.mark.parametrize(
    ("client", "expected"),
    [(AlsoAskedClient, httpx2.Client), (AsyncAlsoAskedClient, httpx2.AsyncClient)],
)
def test_http_client_takes_the_httpx2_client(
    client: type[AlsoAskedClient] | type[AsyncAlsoAskedClient],
    expected: type[httpx2.Client] | type[httpx2.AsyncClient],
) -> None:
    hints = cast("dict[str, object]", get_type_hints(client.__init__))
    assert hints["http_client"] == expected | None


def _is_closed(http: httpx2.Client | httpx2.AsyncClient) -> bool:
    return http.is_closed


def test_the_sync_client_is_a_context_manager_that_closes_what_it_created() -> None:
    with AlsoAskedClient(KEY) as client:
        assert client.environment is Environment.SANDBOX
        owned = client._http  # pyright: ignore[reportPrivateUsage]
        assert not _is_closed(owned)
    assert _is_closed(owned)


def test_a_context_manager_leaves_an_injected_client_open() -> None:
    http = httpx2.Client(transport=httpx2.MockTransport(lambda _request: httpx2.Response(200)))
    with AlsoAskedClient(KEY, base_url="http://127.0.0.1:9/v1.1", http_client=http):
        pass
    assert not http.is_closed
    http.close()


@pytest.mark.anyio
async def test_the_async_client_is_a_context_manager_and_from_env_needs_a_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async with AsyncAlsoAskedClient(KEY) as client:
        owned = client._http  # pyright: ignore[reportPrivateUsage]
        assert not _is_closed(owned)
    assert _is_closed(owned)
    monkeypatch.delenv("ALSOASKED_API_KEY", raising=False)
    with pytest.raises(ConfigurationError):
        _ = AsyncAlsoAskedClient.from_env()


@pytest.mark.anyio
async def test_a_closed_async_http_client_is_not_a_network_failure() -> None:
    http = httpx2.AsyncClient(transport=httpx2.MockTransport(lambda _request: httpx2.Response(200)))
    client = AsyncAlsoAskedClient(KEY, base_url="http://127.0.0.1:9/v1.1", http_client=http)
    await http.aclose()
    with pytest.raises(ConfigurationError, match="closed"):
        _ = await client.get_account()
