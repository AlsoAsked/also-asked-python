"""Compressed response bodies over real sockets: whole ones decode, short ones are errors.

The mock server's ``truncated-body`` fault cuts the HTTP framing, which h11 catches whatever the
encoding. These bodies are cut inside the compressed stream and framed with a matching
Content-Length, so only the SDK's decoder can tell they are short.
"""

from __future__ import annotations

import gzip
import importlib
import importlib.util
import json
import zlib
from dataclasses import dataclass
from typing import TYPE_CHECKING, cast

import pytest
from socket_server import http_response, serving

from alsoasked import (
    AlsoAskedClient,
    APIConnectionError,
    APIError,
    AsyncAlsoAskedClient,
    Environment,
    UnexpectedResponseError,
)

if TYPE_CHECKING:
    import socket
    from collections.abc import Callable

KEY = "aa-sandbox-" + "0" * 32
PAYLOAD = json.dumps({"id": "abc", "status": "success", "deleted": False, "queries": []}).encode()
HAS_BROTLI = importlib.util.find_spec("brotli") is not None


def has_zstd() -> bool:
    try:
        _ = importlib.import_module("compression.zstd")
    except ImportError:
        return False
    return True


@dataclass(frozen=True)
class Codec:
    encoding: str
    compress: Callable[[bytes], bytes]
    short: dict[str, Callable[[bytes], bytes]]


def without_tail(count: int) -> Callable[[bytes], bytes]:
    def cut(body: bytes) -> bytes:
        return body[:-count]

    return cut


def half(body: bytes) -> bytes:
    return body[: len(body) // 2]


def raw_deflate(data: bytes) -> bytes:
    compressor = zlib.compressobj(wbits=-zlib.MAX_WBITS)
    return compressor.compress(data) + compressor.flush()


def compress_with(module: str) -> Callable[[bytes], bytes]:
    def compress(data: bytes) -> bytes:
        library = importlib.import_module(module)
        return bytes(cast("Callable[[bytes], bytes]", library.compress)(data))

    return compress


CODECS = [
    pytest.param(
        Codec(
            "gzip",
            gzip.compress,
            {"half": half, "no-trailer": without_tail(8), "no-crc": without_tail(4)},
        ),
        id="gzip",
    ),
    pytest.param(
        Codec("deflate", zlib.compress, {"half": half, "no-trailer": without_tail(4)}),
        id="zlib-deflate",
    ),
    pytest.param(
        Codec("deflate", raw_deflate, {"half": half, "no-end": without_tail(2)}),
        id="raw-deflate",
    ),
    pytest.param(
        Codec("br", compress_with("brotli"), {"half": half, "no-end": without_tail(1)}),
        marks=pytest.mark.skipif(not HAS_BROTLI, reason="brotli isn't installed"),
        id="brotli",
    ),
    pytest.param(
        Codec("zstd", compress_with("compression.zstd"), {"half": half, "no-end": without_tail(1)}),
        marks=pytest.mark.skipif(not has_zstd(), reason="compression.zstd needs Python 3.14"),
        id="zstd",
    ),
]


def respond(
    body: bytes, *, encoding: str, status: int = 200
) -> Callable[[socket.socket, bytes], None]:
    headers = {"Content-Encoding": encoding, "Content-Type": "application/json"}

    def script(connection: socket.socket, _request: bytes) -> None:
        connection.sendall(http_response(status, headers, body))

    return script


def sync_client(url: str) -> AlsoAskedClient:
    return AlsoAskedClient(
        KEY, environment=Environment.SANDBOX, base_url=url, max_retries=0, request_timeout=5
    )


def async_client(url: str) -> AsyncAlsoAskedClient:
    return AsyncAlsoAskedClient(
        KEY, environment=Environment.SANDBOX, base_url=url, max_retries=0, request_timeout=5
    )


@pytest.mark.parametrize("codec", CODECS)
def test_a_whole_compressed_body_decodes(codec: Codec) -> None:
    with serving(respond(codec.compress(PAYLOAD), encoding=codec.encoding)) as server:
        assert sync_client(server.base_url).get_search("abc").id == "abc"


@pytest.mark.parametrize("codec", CODECS)
def test_a_short_compressed_body_is_a_retryable_connection_error(codec: Codec) -> None:
    for name, cut in codec.short.items():
        body = cut(codec.compress(PAYLOAD))
        with (
            serving(respond(body, encoding=codec.encoding)) as server,
            pytest.raises(APIConnectionError) as caught,
        ):
            _ = sync_client(server.base_url).get_search("abc")
        assert caught.value.retryable, name


@pytest.mark.anyio
@pytest.mark.parametrize("codec", CODECS)
async def test_the_async_client_reads_whole_bodies_and_rejects_short_ones(codec: Codec) -> None:
    whole = codec.compress(PAYLOAD)
    with serving(respond(whole, encoding=codec.encoding)) as server:
        assert (await async_client(server.base_url).get_search("abc")).id == "abc"
    with (
        serving(respond(codec.short["half"](whole), encoding=codec.encoding)) as server,
        pytest.raises(APIConnectionError),
    ):
        _ = await async_client(server.base_url).get_search("abc")


def test_concatenated_gzip_members_decode() -> None:
    body = gzip.compress(PAYLOAD[:20]) + gzip.compress(PAYLOAD[20:])
    with serving(respond(body, encoding="gzip")) as server:
        assert sync_client(server.base_url).get_search("abc").id == "abc"


def test_a_second_gzip_member_cut_short_is_an_error() -> None:
    body = gzip.compress(PAYLOAD[:20]) + gzip.compress(PAYLOAD[20:])[:-6]
    with serving(respond(body, encoding="gzip")) as server, pytest.raises(APIConnectionError):
        _ = sync_client(server.base_url).get_search("abc")


def test_trailing_bytes_after_a_complete_gzip_member_are_ignored() -> None:
    with serving(respond(gzip.compress(PAYLOAD) + b"\x00\x00\x00", encoding="gzip")) as server:
        assert sync_client(server.base_url).get_search("abc").id == "abc"


def test_stacked_encodings_decode_in_reverse_order() -> None:
    body = gzip.compress(zlib.compress(PAYLOAD))
    with serving(respond(body, encoding="deflate, gzip")) as server:
        assert sync_client(server.base_url).get_search("abc").id == "abc"


def test_a_stacked_body_cut_short_is_an_error() -> None:
    body = gzip.compress(zlib.compress(PAYLOAD))[:-10]
    with (
        serving(respond(body, encoding="deflate, gzip")) as server,
        pytest.raises(APIConnectionError),
    ):
        _ = sync_client(server.base_url).get_search("abc")


def test_an_unknown_encoding_is_an_unexpected_response_naming_it() -> None:
    with serving(respond(b"\x01\x02", encoding="compress")) as server:
        with pytest.raises(UnexpectedResponseError) as caught:
            _ = sync_client(server.base_url).get_search("abc")
        assert "'compress'" in str(caught.value)
        assert not caught.value.retryable


@pytest.mark.anyio
async def test_the_async_client_names_an_unknown_encoding_too() -> None:
    with serving(respond(b"\x01\x02", encoding="compress")) as server:
        with pytest.raises(UnexpectedResponseError) as caught:
            _ = await async_client(server.base_url).get_search("abc")
        assert "'compress'" in str(caught.value)


def test_an_unknown_encoding_is_an_error_even_when_the_raw_bytes_are_json() -> None:
    with serving(respond(PAYLOAD, encoding="snappy")) as server:
        with pytest.raises(UnexpectedResponseError) as caught:
            _ = sync_client(server.base_url).get_search("abc")
        assert "'snappy'" in str(caught.value)


def test_an_error_status_with_an_unknown_encoding_names_the_encoding() -> None:
    with serving(respond(b'{"status": "not_found"}', encoding="snappy", status=404)) as server:
        with pytest.raises(APIError) as caught:
            _ = sync_client(server.base_url).get_search("abc")
        assert "'snappy'" in str(caught.value)
        assert caught.value.status_code == 404


def test_a_truncated_error_response_is_still_an_api_error() -> None:
    body = gzip.compress(b'{"status": "internal_server", "message": "down"}')[:-6]
    with serving(respond(body, encoding="gzip", status=503)) as server:
        with pytest.raises(APIError) as caught:
            _ = sync_client(server.base_url).get_search("abc")
        assert caught.value.status_code == 503
