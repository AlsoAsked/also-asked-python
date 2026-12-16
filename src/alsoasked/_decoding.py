"""Check response content encodings around the HTTP stack's decoding.

httpx2 negotiates and decodes response compression itself. Its gzip and brotli decoders accept
a stream that ends early, so a small completeness check turns a cut compressed body into a
connection failure. An encoding httpx2 can't decode is reported to the caller by name.
"""

import importlib
import zlib
from collections.abc import Callable
from typing import Protocol, cast, final

__all__ = [
    "BodyDecodeError",
    "UnsupportedEncodingError",
    "encoding_validator",
    "unsupported_encoding",
]


@final
class BodyDecodeError(Exception):
    pass


@final
class UnsupportedEncodingError(Exception):
    def __init__(self, encoding: str) -> None:
        super().__init__(encoding)
        self.encoding: str = encoding
        self.body: bytes = b""


class _Validator(Protocol):
    def feed(self, chunk: bytes) -> None: ...

    def finish(self) -> None: ...


class _Zlib:
    def __init__(self, wbits: int, message: str) -> None:
        self._decompressor = zlib.decompressobj(wbits)
        self._message = message
        self._seen = False

    def feed(self, chunk: bytes) -> None:
        if not chunk:
            return
        self._seen = True
        try:
            _ = self._decompressor.decompress(chunk)
        except zlib.error as exc:
            raise BodyDecodeError(self._message) from exc

    def finish(self) -> None:
        if self._seen and not self._decompressor.eof:
            raise BodyDecodeError(self._message)


class _ZlibStream(Protocol):
    @property
    def eof(self) -> bool: ...

    def decompress(self, data: bytes, /) -> bytes: ...


class _Deflate:
    def __init__(self) -> None:
        self._decompressor: _ZlibStream | None = None
        self._head = b""
        self._seen = False

    def feed(self, chunk: bytes) -> None:
        if not chunk:
            return
        self._seen = True
        if self._decompressor is None:
            self._head += chunk
            if len(self._head) < 2:  # noqa: PLR2004 - a zlib header is two bytes
                return
            data, self._head = self._head, b""
            has_zlib_header = (data[0] & 0x0F) == 8 and ((data[0] << 8) | data[1]) % 31 == 0  # noqa: PLR2004
            wbits = zlib.MAX_WBITS if has_zlib_header else -zlib.MAX_WBITS
            self._decompressor = cast("_ZlibStream", zlib.decompressobj(wbits))
            try:
                _ = self._decompressor.decompress(data)
            except zlib.error as exc:
                msg = "the deflate body is corrupt"
                raise BodyDecodeError(msg) from exc
            return
        try:
            _ = self._decompressor.decompress(chunk)
        except zlib.error as exc:
            msg = "the deflate body is corrupt"
            raise BodyDecodeError(msg) from exc

    def finish(self) -> None:
        if not self._seen:
            return
        if self._decompressor is None or not self._decompressor.eof:
            msg = "deflate stream ended before its end-of-stream marker"
            raise BodyDecodeError(msg)


class _BrotliDecompressor(Protocol):
    def process(self, data: bytes, /) -> bytes: ...

    def decompress(self, data: bytes, /) -> bytes: ...


class _BrotliModule(Protocol):
    error: type[Exception]
    Decompressor: Callable[[], object]


class _Brotli:
    def __init__(self, module: object) -> None:
        typed = cast("_BrotliModule", module)
        self._decompressor: object = typed.Decompressor()
        self._error: type[Exception] = typed.error
        decompressor = cast("_BrotliDecompressor", self._decompressor)
        self._decompress: Callable[[bytes], bytes] = (
            decompressor.decompress if hasattr(decompressor, "decompress") else decompressor.process
        )
        self._seen = False

    def feed(self, chunk: bytes) -> None:
        if not chunk:
            return
        self._seen = True
        try:
            _ = self._decompress(chunk)
        except self._error as exc:
            msg = "the brotli body is corrupt"
            raise BodyDecodeError(msg) from exc

    def finish(self) -> None:
        if not self._seen:
            return
        is_finished = getattr(self._decompressor, "is_finished", None)
        if callable(is_finished) and not cast("Callable[[], bool]", is_finished)():
            msg = "brotli stream ended before its end-of-stream marker"
            raise BodyDecodeError(msg)
        finish = getattr(self._decompressor, "finish", None)
        if callable(finish):
            try:
                _ = cast("Callable[[], object]", finish)()
            except self._error as exc:
                msg = "brotli stream ended before its end-of-stream marker"
                raise BodyDecodeError(msg) from exc


def _importable(name: str) -> bool:
    try:
        _ = importlib.import_module(name)
    except ImportError:
        return False
    return True


def _supported(name: str) -> bool:
    if name in {"", "identity", "gzip", "deflate"}:
        return True
    if name == "br":
        return _importable("brotli") or _importable("brotlicffi")
    if name == "zstd":
        return _importable("compression.zstd") or _importable("backports.zstd")
    return False


def unsupported_encoding(content_encoding: str | None) -> str | None:
    names = [item.strip().lower() for item in (content_encoding or "").split(",") if item.strip()]
    for name in reversed(names):
        if not _supported(name):
            return name
    return None


def _brotli_validator() -> _Validator | None:
    for name in ("brotli", "brotlicffi"):
        try:
            module = importlib.import_module(name)
        except ImportError:
            continue
        return _Brotli(module)
    return None


def encoding_validator(content_encoding: str | None) -> _Validator | None:
    names = [
        item.strip().lower()
        for item in (content_encoding or "").split(",")
        if item.strip() and item.strip().lower() != "identity"
    ]
    if not names:
        return None
    name = names[-1]
    if name == "gzip":
        return _Zlib(zlib.MAX_WBITS | 16, "gzip stream ended before its end-of-stream marker")
    if name == "deflate":
        return _Deflate()
    if name == "br":
        return _brotli_validator()
    return None
