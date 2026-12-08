"""Tests for reading a response body within the call's time bounds."""

from __future__ import annotations

import zlib
from typing import TYPE_CHECKING, cast

import httpx2
import pytest
from typing_extensions import override

if TYPE_CHECKING:
    from collections.abc import Iterator
from transport_support import record_sleep, response, transport

from alsoasked._body import BodyFailureError, BodyReader, BodyTimeoutError
from alsoasked._call import _Deadline
from alsoasked._config import Clock
from alsoasked._decoding import BodyDecodeError


def test_body_read_failures_and_timeout_marker() -> None:
    client = transport()
    raw = httpx2.Response(
        200,
        headers={"Content-Encoding": "gzip"},
        stream=httpx2.ByteStream(b"not gzip"),
        request=httpx2.Request("GET", "https://example.invalid/v1.1/account"),
    )
    marker_response = response()
    timeout_marker = BodyTimeoutError(marker_response, httpx2.ReadTimeout("slow"))
    failure_marker = BodyFailureError(marker_response, ValueError("broken"))
    assert timeout_marker.response is marker_response
    assert isinstance(timeout_marker.cause, httpx2.ReadTimeout)
    assert failure_marker.response is marker_response
    assert isinstance(failure_marker.cause, ValueError)
    with pytest.raises(BodyDecodeError):
        client.body.read_body_bytes(raw)
    assert client.errors.body_json(response(body=b'{"ok": true}')) == {"ok": True}
    with pytest.raises(UnicodeDecodeError):
        client.errors.body_json(response(body=b"\xff"))


@pytest.mark.anyio
async def test_async_body_read_and_sleep(monkeypatch: pytest.MonkeyPatch) -> None:
    client = transport()
    raw = httpx2.Response(
        200,
        headers={"Content-Encoding": "gzip"},
        stream=httpx2.ByteStream(b"bad"),
        request=httpx2.Request("GET", "https://example.invalid/v1.1/account"),
    )
    with pytest.raises(BodyDecodeError):
        await client.body.read_body_bytes_async(raw)
    slept: list[float] = []
    client._async_sleep_seam = lambda seconds: record_sleep(slept, seconds)
    await client._async_sleep(1.5)
    assert slept == [1.5]
    client._async_sleep_seam = None
    await client._async_sleep(0)
    assert slept == [1.5]


def test_apply_body_timeout_and_confirm_deleted_non_dict() -> None:
    client = transport()
    raw = httpx2.Response(
        200,
        json={},
        request=httpx2.Request("GET", "https://example.invalid/v1.1/account"),
    )
    raw.request.extensions["timeout"] = {"read": 10}
    client.body.apply_body_timeout(raw, deadline=None, wait_deadline=None)
    assert raw.request.extensions["timeout"]["read"] == 30

    http = httpx2.Client(
        transport=httpx2.MockTransport(lambda _request: httpx2.Response(200, json=[]))
    )
    assert client._confirm_deleted_sync(http, "abc", request_timeout=1, deadline=None) is False
    http.close()


def test_apply_body_timeout_without_request() -> None:
    client = transport()
    raw = cast("httpx2.Response", cast("object", type("Raw", (), {"request": None})()))
    client.body.apply_body_timeout(raw, deadline=None, wait_deadline=None)
    real = httpx2.Response(200, content=b"x")
    real.request = httpx2.Request("GET", "https://example.invalid")
    real.request.extensions["timeout"] = "not a dict"
    client.body.apply_body_timeout(real, deadline=None, wait_deadline=None)


def test_the_body_inactivity_limit_is_the_body_reader_s() -> None:
    client = transport()
    client.body_inactivity_limit = 3.5
    assert client.body_inactivity_limit == 3.5
    assert client.body.inactivity_limit == 3.5


def test_replacing_the_transport_clock_reaches_the_error_and_body_helpers() -> None:
    client = transport()
    replacement = Clock()
    client.clock = replacement
    assert client.clock is replacement
    assert client.errors.clock is replacement
    assert client.body.clock is replacement


def test_body_read_bounds_raise_on_expired_deadline() -> None:
    with pytest.raises(httpx2.ReadTimeout):
        BodyReader.check_body_bounds(_Deadline(0, lambda: 0), None)
    with pytest.raises(httpx2.ReadTimeout):
        BodyReader.check_body_bounds(None, _Deadline(0, lambda: 0))


def test_response_from_raw_without_a_request() -> None:
    client = transport()
    raw = httpx2.Response(200, content=b"x")
    response = client.body.response_from_raw(raw, b"x")
    assert response.status == 200


def _runtime_has(module: str) -> bool:
    try:
        __import__(module)
    except ImportError:
        return False
    return True


def _deflate_body(payload: bytes) -> bytes:
    return zlib.compress(payload)


def test_stack_decoded_encodings_are_read_decoded() -> None:
    payload = b'{"id": "search"}'
    raw = httpx2.Response(
        200,
        headers={"Content-Encoding": "deflate"},
        stream=httpx2.ByteStream(_deflate_body(payload)),
        request=httpx2.Request("GET", "https://example.invalid/v1.1/search/x"),
    )
    assert BodyReader.read_body_bytes(raw) == payload
    if _runtime_has("compression.zstd"):
        zstd = __import__("compression.zstd", fromlist=["compress"])
        compressed = zstd.compress(payload)
        raw = httpx2.Response(
            200,
            headers={"Content-Encoding": "zstd"},
            stream=httpx2.ByteStream(compressed),
            request=httpx2.Request("GET", "https://example.invalid/v1.1/search/x"),
        )
        assert BodyReader.read_body_bytes(raw) == payload


@pytest.mark.anyio
async def test_async_stack_decoded_encodings_are_read_decoded() -> None:
    payload = b'{"id": "search"}'
    raw = httpx2.Response(
        200,
        headers={"Content-Encoding": "deflate"},
        stream=httpx2.ByteStream(_deflate_body(payload)),
        request=httpx2.Request("GET", "https://example.invalid/v1.1/search/x"),
    )
    assert await BodyReader.read_body_bytes_async(raw) == payload


def test_body_reads_are_bounded_by_deadline_and_wait_timeout() -> None:
    body = b'{"id": "abc"}'

    def slow_raw(deadline: _Deadline | None, wait_deadline: _Deadline | None) -> bytes:
        class Slow(httpx2.SyncByteStream):
            @override
            def __iter__(self) -> Iterator[bytes]:
                yield body[:4]
                if deadline is not None:
                    deadline.end = 0.0
                if wait_deadline is not None:
                    wait_deadline.end = 0.0
                yield body[4:]

        raw = httpx2.Response(
            200,
            headers={"Content-Type": "application/json"},
            stream=Slow(),
            request=httpx2.Request("GET", "https://example.invalid/v1.1/search/abc"),
        )
        return BodyReader.read_body_bytes(raw, deadline=deadline, wait_deadline=wait_deadline)

    def monotonic() -> float:
        return 0.0

    with pytest.raises(httpx2.ReadTimeout):
        slow_raw(_Deadline(10, monotonic), None)
    with pytest.raises(httpx2.ReadTimeout):
        slow_raw(None, _Deadline(10, monotonic))
    with pytest.raises(httpx2.ReadTimeout):
        slow_raw(_Deadline(10, monotonic), _Deadline(10, monotonic))
