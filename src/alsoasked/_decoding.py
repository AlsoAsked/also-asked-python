"""Content-encoding decoders that prove a compressed body arrived whole.

The HTTP stack's own decoders don't all notice a stream that ends early: deflate without its
Adler-32 trailer, or brotli through the ``brotli`` package, decode what arrived and report success.
Every response body is read raw and decoded here, so a body cut short is an error in the same
place for gzip, deflate, brotli and zstd, and a connection-level failure the retry policy handles.
"""

import importlib
import zlib
from collections.abc import Callable
from typing import Final, Protocol, cast, final

__all__ = ["BodyDecodeError", "BodyDecoder", "UnsupportedEncodingError"]

GZIP_MAGIC: Final[bytes] = b"\x1f\x8b"
ZLIB_METHOD_MASK: Final[int] = 0x0F
ZLIB_METHOD_DEFLATE: Final[int] = 8
ZLIB_HEADER_MODULUS: Final[int] = 31
BYTE_BITS: Final[int] = 8


@final
class BodyDecodeError(Exception):
    """A body is corrupt, or its compressed stream ended before its end-of-stream marker."""


@final
class UnsupportedEncodingError(Exception):
    """A response uses a content encoding this runtime can't decode."""

    def __init__(self, encoding: str) -> None:
        """Name the encoding.

        Args:
            encoding: The content-coding name from the response.
        """
        super().__init__(encoding)
        self.encoding: str = encoding
        self.body: bytes = b""


class _Inflater(Protocol):
    @property
    def eof(self) -> bool: ...

    @property
    def unused_data(self) -> bytes: ...

    def decompress(self, data: bytes, /, max_length: int = 0) -> bytes: ...


class _Stage(Protocol):
    def feed(self, data: bytes) -> bytes: ...

    def finish(self) -> bytes: ...


@final
class _Identity:
    def feed(self, data: bytes) -> bytes:
        return data

    def finish(self) -> bytes:
        return b""


@final
class _Gzip:
    """Gzip, with any number of concatenated members."""

    def __init__(self) -> None:
        self._decompressor: _Inflater | None = None
        self._pending: bytes = b""
        self._members: int = 0

    def feed(self, data: bytes) -> bytes:
        out: list[bytes] = []
        data = self._pending + data
        self._pending = b""
        while data:
            if self._decompressor is None:
                if len(data) < len(GZIP_MAGIC):
                    self._pending = data
                    break
                if not data.startswith(GZIP_MAGIC):
                    if self._members == 0:
                        msg = "the gzip body is corrupt"
                        raise BodyDecodeError(msg)
                    break
                self._decompressor = zlib.decompressobj(zlib.MAX_WBITS | 16)
            try:
                out.append(self._decompressor.decompress(data))
            except zlib.error as exc:
                msg = "the gzip body is corrupt"
                raise BodyDecodeError(msg) from exc
            if not self._decompressor.eof:
                break
            data = self._decompressor.unused_data
            self._decompressor = None
            self._members += 1
        return b"".join(out)

    def finish(self) -> bytes:
        if self._decompressor is not None or (self._pending and self._members == 0):
            msg = "gzip stream ended before its end-of-stream marker"
            raise BodyDecodeError(msg)
        return b""


@final
class _Deflate:
    """Deflate in its zlib wrapper, or raw when the body has no zlib header."""

    def __init__(self) -> None:
        self._decompressor: _Inflater | None = None
        self._head: bytes = b""

    def feed(self, data: bytes) -> bytes:
        if self._decompressor is None:
            self._head += data
            if len(self._head) < len(GZIP_MAGIC):
                return b""
            data, self._head = self._head, b""
            return self._first(data)
        return self._decompress(self._decompressor, data)

    def _first(self, data: bytes) -> bytes:
        # A raw deflate stream can't begin like a zlib header: the first byte's low nibble would
        # need to be 8, which no block header produces.
        has_zlib_header = (data[0] & ZLIB_METHOD_MASK) == ZLIB_METHOD_DEFLATE and (
            (data[0] << BYTE_BITS) | data[1]
        ) % ZLIB_HEADER_MODULUS == 0
        self._decompressor = zlib.decompressobj(
            zlib.MAX_WBITS if has_zlib_header else -zlib.MAX_WBITS
        )
        return self._decompress(self._decompressor, data)

    @staticmethod
    def _decompress(decompressor: _Inflater, data: bytes) -> bytes:
        try:
            return decompressor.decompress(data)
        except zlib.error as exc:
            msg = "the deflate body is corrupt"
            raise BodyDecodeError(msg) from exc

    def finish(self) -> bytes:
        if self._decompressor is None:
            if self._head:
                msg = "the deflate body is too short to be a stream"
                raise BodyDecodeError(msg)
            return b""
        if not self._decompressor.eof:
            msg = "deflate stream ended before its end-of-stream marker"
            raise BodyDecodeError(msg)
        return b""


class _BrotliDecompressor(Protocol):
    def process(self, data: bytes, /) -> bytes: ...


class _BrotliModule(Protocol):
    error: type[Exception]
    Decompressor: Callable[[], _BrotliDecompressor]


@final
class _Brotli:
    """Brotli through ``brotli`` or ``brotlicffi``, which both say whether the stream finished."""

    def __init__(self, module: _BrotliModule) -> None:
        """Wrap a decompressor.

        Args:
            module: The ``brotli`` or ``brotlicffi`` module.
        """
        self._decompressor: _BrotliDecompressor = module.Decompressor()
        self._error: type[Exception] = module.error
        self._fed: bool = False

    def feed(self, data: bytes) -> bytes:
        self._fed = self._fed or bool(data)
        try:
            return self._decompressor.process(data)
        except self._error as exc:
            msg = "the brotli body is corrupt"
            raise BodyDecodeError(msg) from exc

    def finish(self) -> bytes:
        if self._fed and not self._finished():
            msg = "brotli stream ended before its end-of-stream marker"
            raise BodyDecodeError(msg)
        return b""

    def _finished(self) -> bool:
        # ``brotli`` has ``is_finished``; ``brotlicffi``'s ``finish`` raises on a short stream.
        is_finished = cast(
            "Callable[[], bool] | None", getattr(self._decompressor, "is_finished", None)
        )
        if is_finished is not None:
            return bool(is_finished())
        finish = cast("Callable[[], object]", getattr(self._decompressor, "finish", None))
        try:
            _ = finish()
        except self._error:
            return False
        return True


class _ZstdDecompressor(Protocol):
    eof: bool

    def decompress(self, data: bytes, /) -> bytes: ...


class _ZstdModule(Protocol):
    ZstdError: type[Exception]
    ZstdDecompressor: Callable[[], _ZstdDecompressor]


class _ZstandardDecompressor(Protocol):
    def decompressobj(self) -> _ZstdDecompressor: ...


class _ZstandardModule(Protocol):
    ZstdError: type[Exception]
    ZstdDecompressor: Callable[[], _ZstandardDecompressor]


@final
class _Zstd:
    """Zstandard through ``compression.zstd`` (Python 3.14+) or the ``zstandard`` package."""

    def __init__(self, decompressor: _ZstdDecompressor, error: type[Exception]) -> None:
        """Wrap a decompressor.

        Args:
            decompressor: The streaming decompressor.
            error: The library's error type.
        """
        self._decompressor: _ZstdDecompressor = decompressor
        self._error: type[Exception] = error
        self._fed: bool = False

    def feed(self, data: bytes) -> bytes:
        self._fed = self._fed or bool(data)
        try:
            return self._decompressor.decompress(data)
        except self._error as exc:
            msg = "the zstd body is corrupt"
            raise BodyDecodeError(msg) from exc

    def finish(self) -> bytes:
        if self._fed and not self._decompressor.eof:
            msg = "zstd stream ended before its end-of-stream marker"
            raise BodyDecodeError(msg)
        return b""


def _import_optional(name: str) -> object | None:
    try:
        return importlib.import_module(name)
    except ImportError:
        return None


def _brotli() -> _Stage | None:
    for name in ("brotli", "brotlicffi"):
        module = _import_optional(name)
        if module is not None:
            return _Brotli(cast("_BrotliModule", module))
    return None


def _zstd() -> _Stage | None:
    # httpx2 asks for zstd when compression.zstd (Python 3.14 or later) or backports.zstd
    # imports, so both must decode it here; zstandard covers a server that sends zstd unasked.
    for name in ("compression.zstd", "backports.zstd"):
        native = _import_optional(name)
        if native is not None:
            module = cast("_ZstdModule", native)
            return _Zstd(module.ZstdDecompressor(), module.ZstdError)
    package = _import_optional("zstandard")
    if package is not None:
        wrapped = cast("_ZstandardModule", package)
        return _Zstd(wrapped.ZstdDecompressor().decompressobj(), wrapped.ZstdError)
    return None


def _stage(name: str) -> _Stage:
    found: _Stage | None = None
    if name in {"", "identity"}:
        found = _Identity()
    elif name in {"gzip", "x-gzip"}:
        found = _Gzip()
    elif name == "deflate":
        found = _Deflate()
    elif name == "br":
        found = _brotli()
    elif name == "zstd":
        found = _zstd()
    if found is None:
        raise UnsupportedEncodingError(name)
    return found


@final
class BodyDecoder:
    """Decode a body chunk by chunk through its Content-Encoding stack."""

    def __init__(self, content_encoding: str | None) -> None:
        """Build the decoders for a Content-Encoding header.

        Args:
            content_encoding: The header value, a comma-separated list in the order applied.
        """
        names = [item.strip().lower() for item in (content_encoding or "").split(",")]
        self._stages: list[_Stage] = [_stage(name) for name in reversed(names) if name]

    def feed(self, chunk: bytes) -> bytes:
        """Decode one chunk of the raw body.

        Args:
            chunk: Bytes as they came off the connection.

        Returns:
            The decoded bytes available so far.
        """
        for stage in self._stages:
            chunk = stage.feed(chunk)
        return chunk

    def finish(self) -> bytes:
        """End the body and prove every stream finished.

        Returns:
            Any decoded bytes still held back.
        """
        carry = b""
        for stage in self._stages:
            carry = (stage.feed(carry) if carry else b"") + stage.finish()
        return carry
