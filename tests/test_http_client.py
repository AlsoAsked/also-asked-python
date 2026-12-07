"""httpx2's MockTransport is how unit tests fake HTTP, passed through ``http_client=`` (contract)."""

import inspect
from typing import cast

import httpx2
import pytest

from alsoasked import AlsoAskedClient, AsyncAlsoAskedClient, Environment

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
def test_http_client_takes_the_httpx2_client(client: type, expected: type) -> None:
    annotation = cast("object", inspect.signature(client).parameters["http_client"].annotation)
    assert annotation == expected | None
