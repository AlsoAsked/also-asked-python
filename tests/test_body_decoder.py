"""The body decoder, fed in awkward chunks, with and without each optional library."""

from __future__ import annotations

import gzip
import importlib
import importlib.util
import zlib
from typing import TYPE_CHECKING, Protocol, cast, final

import pytest
from accept_encoding import asked_for

from alsoasked import _decoding
from alsoasked._decoding import BodyDecodeError, BodyDecoder, UnsupportedEncodingError

if TYPE_CHECKING:
    from collections.abc import Callable

PAYLOAD = b'{"id": "abc", "status": "success"}' * 20


def decode(encoding: str | None, body: bytes, *, size: int) -> bytes:
    decoder = BodyDecoder(encoding)
    out = [decoder.feed(body[start : start + size]) for start in range(0, len(body), size)]
    out.append(decoder.finish())
    return b"".join(out)


def raw_deflate(data: bytes) -> bytes:
    compressor = zlib.compressobj(wbits=-zlib.MAX_WBITS)
    return compressor.compress(data) + compressor.flush()


def identity(data: bytes) -> bytes:
    return data


def stacked(data: bytes) -> bytes:
    return gzip.compress(zlib.compress(data))


@pytest.mark.parametrize("size", [1, 2, 3, 7, 10_000])
@pytest.mark.parametrize(
    ("encoding", "compress"),
    [
        ("gzip", gzip.compress),
        ("x-gzip", gzip.compress),
        ("deflate", zlib.compress),
        ("deflate", raw_deflate),
        ("identity", identity),
        (None, identity),
        ("deflate, gzip", stacked),
    ],
)
def test_bodies_decode_whatever_the_chunking(
    encoding: str | None, compress: Callable[[bytes], bytes], size: int
) -> None:
    assert decode(encoding, compress(PAYLOAD), size=size) == PAYLOAD


@pytest.mark.parametrize("size", [1, 5])
def test_gzip_members_split_across_chunks_decode(size: int) -> None:
    body = gzip.compress(PAYLOAD[:100]) + gzip.compress(PAYLOAD[100:])
    assert decode("gzip", body, size=size) == PAYLOAD


@pytest.mark.parametrize("encoding", ["gzip", "deflate", "deflate, gzip", None])
def test_an_empty_body_is_not_an_error(encoding: str | None) -> None:
    decoder = BodyDecoder(encoding)
    assert decoder.feed(b"") + decoder.finish() == b""


@pytest.mark.parametrize(
    ("encoding", "body"),
    [
        ("gzip", b"x"),
        ("gzip", b"not gzip at all"),
        ("gzip", gzip.compress(PAYLOAD)[:-3]),
        ("gzip", gzip.compress(PAYLOAD)[:5]),
        ("gzip", b"\x1f\x8b\x08\x00garbage that is not deflate data"),
        ("deflate", b"\x00"),
        ("deflate", b"\x78\x9c\xff\xff\xff\xff\xff\xff"),
        ("deflate", zlib.compress(PAYLOAD)[:-1]),
        ("deflate", zlib.compress(PAYLOAD)[:3] + b"\xff\xff\xff\xff"),
        ("deflate", raw_deflate(PAYLOAD)[:-1]),
    ],
)
def test_corrupt_or_short_bodies_raise(encoding: str, body: bytes) -> None:
    decoder = BodyDecoder(encoding)
    with pytest.raises(BodyDecodeError):
        _ = decoder.feed(body) + decoder.finish()


def test_an_unknown_encoding_names_itself() -> None:
    with pytest.raises(UnsupportedEncodingError) as caught:
        _ = BodyDecoder("gzip, compress")
    assert caught.value.encoding == "compress"


class _BrotliPackage(Protocol):
    def compress(self, data: bytes, /) -> bytes: ...


@final
class FakeBrotli:
    error = ValueError

    def __init__(self) -> None:
        self.data = b""
        self.closed = False

    def process(self, data: bytes) -> bytes:
        if data == b"bad":
            raise self.error("bad")
        self.data += data
        return data

    def finish(self) -> bytes:
        if self.data != b"complete":
            raise self.error("incomplete")
        return b""

    @classmethod
    def Decompressor(cls) -> FakeBrotli:  # noqa: N802
        return cls()


@final
class FakeZstdDecompressor:
    eof = False

    def decompress(self, data: bytes) -> bytes:
        if data == b"bad":
            raise FakeZstd.ZstdError("bad")
        self.eof = data == b"done"
        return data

    def decompressobj(self) -> FakeZstdDecompressor:
        return self


@final
class FakeZstd:
    ZstdError = ValueError

    @staticmethod
    def ZstdDecompressor() -> FakeZstdDecompressor:  # noqa: N802
        return FakeZstdDecompressor()


def only(modules: dict[str, object]) -> Callable[[str], object | None]:
    return modules.get


def test_brotlicffi_is_used_when_brotli_is_missing(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_decoding, "_import_optional", only({"brotlicffi": FakeBrotli}))
    assert decode("br", b"complete", size=100) == b"complete"
    short = BodyDecoder("br")
    _ = short.feed(b"partial")
    with pytest.raises(BodyDecodeError):
        _ = short.finish()
    corrupt = BodyDecoder("br")
    with pytest.raises(BodyDecodeError):
        _ = corrupt.feed(b"bad")


@pytest.mark.parametrize("module", ["compression.zstd", "backports.zstd"])
def test_the_zstd_modules_that_httpx2_asks_with_decode(
    monkeypatch: pytest.MonkeyPatch, module: str
) -> None:
    monkeypatch.setattr(_decoding, "_import_optional", only({module: FakeZstd}))
    assert decode("zstd", b"done", size=100) == b"done"
    corrupt = BodyDecoder("zstd")
    with pytest.raises(BodyDecodeError):
        _ = corrupt.feed(b"bad")


def test_each_encoding_that_httpx2_asks_for_has_a_decoder() -> None:
    for name in asked_for():
        _ = BodyDecoder(name)


def test_the_zstandard_package_is_used_before_python_3_14(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_decoding, "_import_optional", only({"zstandard": FakeZstd}))
    assert decode("zstd", b"done", size=100) == b"done"
    short = BodyDecoder("zstd")
    _ = short.feed(b"partial")
    with pytest.raises(BodyDecodeError):
        _ = short.finish()
    corrupt = BodyDecoder("zstd")
    with pytest.raises(BodyDecodeError):
        _ = corrupt.feed(b"bad")


def test_a_missing_library_means_an_unsupported_encoding(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_decoding, "_import_optional", only({}))
    for name in ("br", "zstd"):
        with pytest.raises(UnsupportedEncodingError):
            _ = BodyDecoder(name)


@pytest.mark.skipif(importlib.util.find_spec("brotli") is None, reason="brotli isn't installed")
def test_the_brotli_package_proves_a_stream_finished() -> None:
    brotli = cast("_BrotliPackage", cast("object", importlib.import_module("brotli")))
    whole = brotli.compress(PAYLOAD)
    assert decode("br", whole, size=3) == PAYLOAD
    for cut in (whole[:-1], whole[: len(whole) // 2]):
        with pytest.raises(BodyDecodeError):
            _ = decode("br", cut, size=100)
    with pytest.raises(BodyDecodeError):
        _ = decode("br", b"not brotli at all, definitely", size=100)
