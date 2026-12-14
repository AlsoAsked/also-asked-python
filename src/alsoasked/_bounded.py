"""A total time bound on a sync attempt's connect and read of the response headers.

httpx2's timeouts are per-socket-operation: a server that sends one header byte just inside the
limit keeps a request alive for as long as it likes. For the client the SDK creates, a wrapper
around httpcore2's network backend caps every socket operation at the time left in the attempt's
window, so ``request_timeout``, ``wait_timeout`` and ``deadline`` hold in total. A client the
caller injects is theirs and is never changed: its ``request_timeout`` stays a per-read limit.
"""

import sys
import threading
import time
import warnings
import weakref
from collections.abc import Generator, Iterable
from contextlib import contextmanager
from ssl import SSLContext
from typing import Final, TypeAlias, cast, final

import httpcore2
import httpx2

if sys.version_info >= (3, 12):
    from typing import override  # pyright: ignore[reportUnreachable]  # pragma: no cover - 3.11 floor
else:
    from typing_extensions import override

__all__ = ["attempt_window", "is_bounded", "make_bounded_client"]

_SocketOption: TypeAlias = (
    tuple[int, int, int] | tuple[int, int, bytes | bytearray] | tuple[int, int, None, int]
)

_WINDOW: Final = threading.local()
_BOUNDED: "weakref.WeakSet[httpx2.Client]" = weakref.WeakSet()


def _remaining() -> float | None:
    end = cast("float | None", getattr(_WINDOW, "end", None))
    return None if end is None else end - time.monotonic()


def _cap(timeout: float | None, error: type[httpcore2.TimeoutException]) -> float | None:
    """Return the socket timeout, cut at the time left in the attempt's window.

    Args:
        timeout: The timeout httpcore2 asked for, or ``None`` for none.
        error: The timeout error to raise when no time is left.

    Returns:
        The timeout to use.
    """  # noqa: DOC501, DOC503 - the raised class is the ``error`` argument
    remaining = _remaining()
    if remaining is None:
        return timeout
    if remaining <= 0:
        msg = "the attempt's time limit passed"
        raise error(msg)
    return remaining if timeout is None else min(timeout, remaining)


@final
class _BoundedStream(httpcore2.NetworkStream):
    def __init__(self, inner: httpcore2.NetworkStream) -> None:
        self._inner: httpcore2.NetworkStream = inner

    @override
    def read(self, max_bytes: int, timeout: float | None = None) -> bytes:
        return self._inner.read(max_bytes, _cap(timeout, httpcore2.ReadTimeout))

    @override
    def write(self, buffer: bytes, timeout: float | None = None) -> None:
        self._inner.write(buffer, _cap(timeout, httpcore2.WriteTimeout))

    @override
    def close(self) -> None:
        self._inner.close()

    @override
    def start_tls(
        self,
        ssl_context: SSLContext,
        server_hostname: str | None = None,
        timeout: float | None = None,
    ) -> httpcore2.NetworkStream:
        return _BoundedStream(
            self._inner.start_tls(
                ssl_context, server_hostname, _cap(timeout, httpcore2.ConnectTimeout)
            )
        )

    @override
    def get_extra_info(self, info: str) -> object:
        return cast("object", self._inner.get_extra_info(info))


@final
class _BoundedBackend(httpcore2.NetworkBackend):
    def __init__(self, inner: httpcore2.NetworkBackend) -> None:
        self._inner: httpcore2.NetworkBackend = inner

    @override
    def connect_tcp(
        self,
        host: str,
        port: int,
        timeout: float | None = None,
        local_address: str | None = None,
        socket_options: Iterable[_SocketOption] | None = None,
    ) -> httpcore2.NetworkStream:
        stream = self._inner.connect_tcp(
            host, port, _cap(timeout, httpcore2.ConnectTimeout), local_address, socket_options
        )
        return _BoundedStream(stream)

    @override
    def connect_unix_socket(
        self,
        path: str,
        timeout: float | None = None,
        socket_options: Iterable[_SocketOption] | None = None,
    ) -> httpcore2.NetworkStream:
        return _BoundedStream(
            self._inner.connect_unix_socket(
                path, _cap(timeout, httpcore2.ConnectTimeout), socket_options
            )
        )

    @override
    def sleep(self, seconds: float) -> None:
        self._inner.sleep(seconds)


def _pools(client: httpx2.Client) -> list[object]:
    transports = [client._transport, *client._mounts.values()]  # noqa: SLF001  # pyright: ignore[reportPrivateUsage]
    return [
        cast("object", getattr(transport, "_pool", None))
        for transport in transports
        if isinstance(transport, httpx2.HTTPTransport)
    ]


def make_bounded_client() -> httpx2.Client:
    """Create the sync client the SDK owns, with a total time bound on each attempt's headers.

    The bound reaches httpcore2's connection pool through its private ``_network_backend``. If a
    release of httpx2 moves it, the client is returned unbounded, with a warning, and the tests
    that run on the lowest and newest httpx2 fail.

    Returns:
        The client.
    """
    client = httpx2.Client()
    pools = _pools(client)
    if not pools or any(not hasattr(pool, "_network_backend") for pool in pools):
        message = "this httpx2 doesn't allow a total time limit on response headers; "
        message += "request_timeout, wait_timeout and deadline bound each socket read only"
        warnings.warn(message, RuntimeWarning, stacklevel=2)
        return client
    for pool in pools:
        backend = cast("httpcore2.NetworkBackend", getattr(pool, "_network_backend"))  # noqa: B009
        setattr(pool, "_network_backend", _BoundedBackend(backend))  # noqa: B010
    _BOUNDED.add(client)
    return client


def is_bounded(client: httpx2.Client) -> bool:
    """Whether the SDK created ``client`` with the total time bound.

    Args:
        client: A sync client.

    Returns:
        True when ``attempt_window`` bounds its socket operations.
    """
    return client in _BOUNDED


@contextmanager
def attempt_window(seconds: float | None) -> Generator[None]:
    """Bound the socket operations this thread makes in the block to ``seconds`` in total.

    Args:
        seconds: The time left, or ``None`` for no bound.

    Yields:
        None: Leaving the block ends the window.
    """
    if seconds is None:
        yield
        return
    previous = cast("float | None", getattr(_WINDOW, "end", None))
    _WINDOW.end = time.monotonic() + seconds
    try:
        yield
    finally:
        _WINDOW.end = previous
