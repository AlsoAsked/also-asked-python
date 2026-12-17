"""Behaviour the conformance harness replaces or can't see.

It covers the real key generator, secrets in string forms, and the TLS and proxy paths over
loopback sockets.
"""

from __future__ import annotations

import contextlib
import re
import shutil
import socket
import ssl
import subprocess
import threading
import time
from typing import TYPE_CHECKING, cast

import httpx2
import pytest
from socket_server import ScriptedServer, http_response, read_request, serving

import alsoasked
from alsoasked import AlsoAskedClient, AsyncAlsoAskedClient
from alsoasked.testing import SAMPLE_WEBHOOK_BODY, sign_webhook_for_testing

if TYPE_CHECKING:
    from collections.abc import Generator
    from pathlib import Path

KEY = "aa-sandbox-" + "0" * 32
ACCOUNT = (
    b'{"id": "abc123", "email": "person@example.com", "name": "Private Person", "credits": 1,'
    b' "plan": "pro", "terms": [], "created_at": "2026-01-01T00:00:00Z",'
    b' "updated_at": "2026-01-01T00:00:00Z", "deleted": false}'
)
HOST = "proxy-probe.invalid"
UUID4 = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}")


def test_the_sdk_generates_a_fresh_uuid4_key_for_each_search() -> None:
    keys: list[str] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        keys.append(request.headers["Idempotency-Key"])
        return httpx2.Response(
            200,
            json={
                "id": "9J1VrsN0ku2E6xW8M5Xh3zylpfZgIcba",
                "status": "success",
                "queries": [],
                "created_at": "2026-12-01T12:00:00+00:00",
                "updated_at": "2026-12-01T12:00:00+00:00",
            },
        )

    client = AlsoAskedClient(
        KEY,
        base_url="http://127.0.0.1:9/v1.1",
        http_client=httpx2.Client(transport=httpx2.MockTransport(handler)),
    )
    _ = client.perform_search("a")
    _ = client.perform_search("a")
    assert len(keys) == 2
    assert all(UUID4.fullmatch(key) for key in keys)
    assert keys[0] != keys[1]


def test_an_account_hides_its_name_and_email_in_every_string_form() -> None:
    client = AlsoAskedClient(
        KEY,
        base_url="http://127.0.0.1:9/v1.1",
        http_client=httpx2.Client(
            transport=httpx2.MockTransport(
                lambda _request: httpx2.Response(
                    200, content=ACCOUNT, headers={"Content-Type": "application/json"}
                )
            )
        ),
    )
    account = client.get_account()
    assert account.name == "Private Person"
    for form in (repr(account), str(account), f"{account}", f"{account!r}"):
        assert "Private Person" not in form
        assert "person@example.com" not in form


def test_a_default_constructed_injected_httpx2_client_reaches_a_local_server() -> None:
    def script(connection: socket.socket, _request: bytes) -> None:
        connection.sendall(http_response(200, {"Content-Type": "application/json"}, ACCOUNT))

    with serving(script) as server, httpx2.Client() as http_client:
        client = AlsoAskedClient(KEY, base_url=server.base_url, http_client=http_client)
        assert client.get_account().id == "abc123"


@pytest.mark.anyio
async def test_a_default_constructed_injected_async_httpx2_client_reaches_a_local_server() -> None:
    def script(connection: socket.socket, _request: bytes) -> None:
        connection.sendall(http_response(200, {"Content-Type": "application/json"}, ACCOUNT))

    with serving(script) as server:
        async with httpx2.AsyncClient() as http_client:
            client = AsyncAlsoAskedClient(KEY, base_url=server.base_url, http_client=http_client)
            assert (await client.get_account()).id == "abc123"


def test_a_webhook_error_never_holds_the_signing_key() -> None:
    signing_key = "whsec_" + "k" * 40
    headers = sign_webhook_for_testing(SAMPLE_WEBHOOK_BODY, signing_key, int(time.time()))
    with pytest.raises(alsoasked.WebhookVerificationError) as caught:
        _ = alsoasked.verify_webhook(SAMPLE_WEBHOOK_BODY + b" ", headers, signing_key)
    error = caught.value
    forms = [str(error), repr(error), repr(vars(error)), repr(error.args), error.message]
    assert all(signing_key not in form for form in forms)
    with pytest.raises(alsoasked.ConfigurationError) as blank:
        _ = alsoasked.verify_webhook(SAMPLE_WEBHOOK_BODY, headers, signing_key + " ")
    assert signing_key not in str(blank.value)
    assert signing_key not in repr(blank.value)


@pytest.fixture(scope="module")
def certificate(tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, Path]:
    if shutil.which("openssl") is None:
        pytest.skip("openssl is needed to make a loopback certificate")
    folder = tmp_path_factory.mktemp("tls")
    cert, key = folder / "cert.pem", folder / "key.pem"
    _ = subprocess.run(
        [  # noqa: S607
            "openssl",
            "req",
            "-x509",
            "-newkey",
            "rsa:2048",
            "-nodes",
            "-days",
            "2",
            "-subj",
            f"/CN={HOST}",
            "-addext",
            f"subjectAltName=DNS:{HOST},DNS:localhost,IP:127.0.0.1",
            "-keyout",
            str(key),
            "-out",
            str(cert),
        ],
        check=True,
        capture_output=True,
    )
    return cert, key


@contextlib.contextmanager
def tls_server(
    cert: Path, key: Path, *, handshake: bool = True
) -> Generator[tuple[int, list[str]]]:
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(cert, key)
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen()
    seen: list[str] = []

    def serve() -> None:
        while True:
            try:
                connection = listener.accept()[0]
            except OSError:
                return
            with contextlib.closing(connection), contextlib.suppress(OSError):
                if not handshake:
                    time.sleep(3)
                    continue
                with context.wrap_socket(connection, server_side=True) as secure:
                    request = read_request(secure)
                    seen.append(request.split(b"\r\n", 1)[0].decode())
                    secure.sendall(
                        http_response(200, {"Content-Type": "application/json"}, ACCOUNT)
                    )

    threading.Thread(target=serve, daemon=True).start()
    try:
        yield cast("tuple[str, int]", listener.getsockname())[1], seen
    finally:
        listener.close()


def test_the_total_time_bound_holds_over_tls(
    certificate: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    cert, key = certificate
    monkeypatch.setenv("SSL_CERT_FILE", str(cert))
    with tls_server(cert, key) as (port, seen):
        client = AlsoAskedClient(KEY, base_url=f"https://localhost:{port}/v1.1")
        assert client.get_account().id == "abc123"
        assert seen == ["GET /v1.1/account HTTP/1.1"]
        client.close()
    with tls_server(cert, key, handshake=False) as (port, _seen):
        client = AlsoAskedClient(
            KEY, base_url=f"https://localhost:{port}/v1.1", request_timeout=0.3, max_retries=0
        )
        started = time.monotonic()
        with pytest.raises(alsoasked.APITimeoutError):
            _ = client.get_account()
        assert time.monotonic() - started < 2.5
        client.close()


def proxy_that(
    connects: list[str], *, tunnel_to: int | None
) -> contextlib.AbstractContextManager[ScriptedServer]:
    def script(connection: socket.socket, request: bytes) -> None:
        connects.append(request.split(b"\r\n", 1)[0].decode())
        if tunnel_to is None:
            return
        connection.sendall(b"HTTP/1.1 200 Connection established\r\n\r\n")
        upstream = socket.create_connection(("127.0.0.1", tunnel_to))

        def pump(source: socket.socket, target: socket.socket) -> None:
            with contextlib.suppress(OSError):
                while chunk := source.recv(65536):
                    target.sendall(chunk)
            with contextlib.suppress(OSError):
                target.shutdown(socket.SHUT_WR)

        threading.Thread(target=pump, args=(upstream, connection), daemon=True).start()
        pump(connection, upstream)
        upstream.close()

    return serving(script)


def test_https_proxy_connect_tunnels_the_request(
    certificate: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    cert, key = certificate
    connects: list[str] = []
    monkeypatch.setenv("SSL_CERT_FILE", str(cert))
    with tls_server(cert, key) as (port, seen), proxy_that(connects, tunnel_to=port) as proxy:
        monkeypatch.setenv("HTTPS_PROXY", f"http://127.0.0.1:{proxy.port}")
        monkeypatch.setenv("NO_PROXY", "")
        client = AlsoAskedClient(KEY, base_url=f"https://{HOST}/v1.1")
        assert client.get_account().id == "abc123"
        client.close()
    assert connects == [f"CONNECT {HOST}:443 HTTP/1.1"]
    assert seen == ["GET /v1.1/account HTTP/1.1"]


def test_a_proxy_that_refuses_connect_is_a_connection_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    connects: list[str] = []
    with proxy_that(connects, tunnel_to=None) as proxy:
        monkeypatch.setenv("HTTPS_PROXY", f"http://127.0.0.1:{proxy.port}")
        monkeypatch.setenv("NO_PROXY", "")
        client = AlsoAskedClient(KEY, base_url=f"https://{HOST}/v1.1", max_retries=0)
        with pytest.raises(alsoasked.APIConnectionError) as caught:
            _ = client.get_account()
        client.close()
    assert not isinstance(caught.value, alsoasked.APITimeoutError)
    assert connects == [f"CONNECT {HOST}:443 HTTP/1.1"]
