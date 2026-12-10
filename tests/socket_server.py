"""A loopback HTTP server that answers each connection with scripted bytes.

Tests use it where the behaviour is below httpx2's mock transport: bodies cut short, headers that
trickle, and anything else that depends on real sockets and real time.
"""

from __future__ import annotations

import contextlib
import socket
import threading
from typing import TYPE_CHECKING, cast, final

if TYPE_CHECKING:
    from collections.abc import Callable, Generator


def read_request(connection: socket.socket) -> bytes:
    """Read one request's head and, when it has one, its body."""
    data = b""
    while b"\r\n\r\n" not in data:
        chunk = connection.recv(65536)
        if not chunk:
            return data
        data += chunk
    head, _, body = data.partition(b"\r\n\r\n")
    length = 0
    for line in head.split(b"\r\n")[1:]:
        name, _, value = line.partition(b":")
        if name.strip().lower() == b"content-length":
            length = int(value.strip())
    while len(body) < length:
        chunk = connection.recv(65536)
        if not chunk:
            break
        body += chunk
    return head + b"\r\n\r\n" + body


def http_response(status: int, headers: dict[str, str], body: bytes) -> bytes:
    """Frame a response whose Content-Length matches its body."""
    lines = [f"HTTP/1.1 {status} X", *(f"{name}: {value}" for name, value in headers.items())]
    lines.append(f"Content-Length: {len(body)}")
    lines.append("Connection: close")
    return ("\r\n".join(lines) + "\r\n\r\n").encode() + body


@final
class ScriptedServer:
    """Accepts connections and hands each, with its request, to a script."""

    def __init__(self, script: Callable[[socket.socket, bytes], None]) -> None:
        self.script: Callable[[socket.socket, bytes], None] = script
        self.requests: int = 0
        self._listener: socket.socket = socket.socket()
        self._listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._listener.bind(("127.0.0.1", 0))
        self._listener.listen()
        self._stopping: bool = False
        self._thread: threading.Thread = threading.Thread(target=self._serve, daemon=True)

    @property
    def port(self) -> int:
        """The loopback port the server listens on."""
        return int(cast("tuple[str, int]", self._listener.getsockname())[1])

    @property
    def base_url(self) -> str:
        """The base URL a client under test uses."""
        return f"http://127.0.0.1:{self.port}/v1.1"

    def _serve(self) -> None:
        while not self._stopping:
            try:
                connection = self._listener.accept()[0]
            except OSError:
                return
            threading.Thread(target=self._handle, args=(connection,), daemon=True).start()

    def _handle(self, connection: socket.socket) -> None:
        with contextlib.closing(connection), contextlib.suppress(OSError):
            request = read_request(connection)
            self.requests += 1
            self.script(connection, request)

    def start(self) -> None:
        """Start accepting connections."""
        self._thread.start()

    def stop(self) -> None:
        """Stop accepting connections."""
        self._stopping = True
        self._listener.close()


@contextlib.contextmanager
def serving(script: Callable[[socket.socket, bytes], None]) -> Generator[ScriptedServer]:
    """Run a scripted server for the length of a ``with`` block."""
    server = ScriptedServer(script)
    server.start()
    try:
        yield server
    finally:
        server.stop()
