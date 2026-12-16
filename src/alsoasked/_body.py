"""Read a response body within the call's time bounds."""

import asyncio
import sys
from collections.abc import AsyncIterable, AsyncIterator, Callable, Iterable, Iterator
from typing import cast, final

import httpx2

from alsoasked._bounded import attempt_window
from alsoasked._call import (
    Deadline,
)
from alsoasked._config import Clock
from alsoasked._decoding import (
    BodyDecodeError,
    UnsupportedEncodingError,
    encoding_validator,
    unsupported_encoding,
)
from alsoasked._messages import redact_text
from alsoasked._response import Response

if sys.version_info >= (3, 12):
    from typing import override
else:
    from typing_extensions import override


class _ObservingStream(httpx2.SyncByteStream, httpx2.AsyncByteStream):
    def __init__(self, stream: object, feed: Callable[[bytes], None]) -> None:
        self._stream: object = stream
        self._feed: Callable[[bytes], None] = feed

    @override
    def __iter__(self) -> Iterator[bytes]:
        for chunk in cast("Iterable[bytes]", self._stream):
            self._feed(chunk)
            yield chunk

    @override
    async def __aiter__(self) -> AsyncIterator[bytes]:
        async for chunk in cast("AsyncIterable[bytes]", self._stream):
            self._feed(chunk)
            yield chunk

    @override
    def close(self) -> None:
        inner = self._stream
        if isinstance(inner, httpx2.SyncByteStream):
            inner.close()

    @override
    async def aclose(self) -> None:
        inner = self._stream
        if isinstance(inner, httpx2.AsyncByteStream):
            await inner.aclose()


@final
class BodyReader:
    def __init__(self, clock: Clock, inactivity_limit: float, secret: str | None = None) -> None:
        self.clock: Clock = clock
        self.inactivity_limit: float = inactivity_limit
        self.secret: str | None = secret

    def read_response(
        self,
        raw: httpx2.Response,
        *,
        deadline: Deadline | None = None,
        wait_deadline: Deadline | None = None,
    ) -> Response:
        self.apply_body_timeout(raw, deadline=deadline, wait_deadline=wait_deadline)
        try:
            # A sync client the SDK created also caps each read at the time the call has left.
            with attempt_window(least_remaining(deadline, wait_deadline)):
                body = self.read_body_bytes(raw, deadline=deadline, wait_deadline=wait_deadline)
        except UnsupportedEncodingError as exc:
            return self.response_from_raw(raw, exc.body, unsupported_encoding=exc.encoding)
        except httpx2.TimeoutException as exc:
            raise BodyTimeoutError(self.response_from_raw(raw, b""), exc) from exc
        except (httpx2.HTTPError, BodyDecodeError) as exc:
            raise BodyFailureError(self.response_from_raw(raw, b""), exc) from exc
        return self.response_from_raw(raw, body)

    async def read_response_async(
        self,
        raw: httpx2.Response,
        *,
        wait_deadline: Deadline | None = None,
    ) -> Response:
        self.apply_body_timeout(raw, deadline=None, wait_deadline=wait_deadline)
        try:
            async with asyncio.timeout(least_remaining(wait_deadline)):
                body = await self.read_body_bytes_async(raw, wait_deadline=wait_deadline)
        except UnsupportedEncodingError as exc:
            return self.response_from_raw(raw, exc.body, unsupported_encoding=exc.encoding)
        except TimeoutError as exc:
            timeout = httpx2.ReadTimeout("the body read passed the call's overall bound")
            raise BodyTimeoutError(self.response_from_raw(raw, b""), timeout) from exc
        except httpx2.TimeoutException as exc:
            raise BodyTimeoutError(self.response_from_raw(raw, b""), exc) from exc
        except (httpx2.HTTPError, BodyDecodeError) as exc:
            raise BodyFailureError(self.response_from_raw(raw, b""), exc) from exc
        return self.response_from_raw(raw, body)

    @staticmethod
    def read_body_bytes(
        raw: httpx2.Response,
        *,
        deadline: Deadline | None = None,
        wait_deadline: Deadline | None = None,
    ) -> bytes:
        encoding = raw.headers.get("Content-Encoding")
        unsupported = unsupported_encoding(encoding)
        if raw.is_stream_consumed:
            body = raw.read()
            if unsupported is not None:
                exc = UnsupportedEncodingError(unsupported)
                exc.body = body
                raise exc
            return body
        if unsupported is not None:
            chunks: list[bytes] = []
            for chunk in raw.iter_raw():
                BodyReader.check_body_bounds(deadline, wait_deadline)
                chunks.append(chunk)
            exc = UnsupportedEncodingError(unsupported)
            exc.body = b"".join(chunks)
            raise exc
        validator = encoding_validator(encoding)
        if validator is not None:
            raw.stream = _ObservingStream(raw.stream, validator.feed)
        decoded: list[bytes] = []
        for chunk in raw.iter_bytes():
            BodyReader.check_body_bounds(deadline, wait_deadline)
            decoded.append(chunk)
        if validator is not None:
            validator.finish()
        return b"".join(decoded)

    @staticmethod
    async def read_body_bytes_async(
        raw: httpx2.Response, *, wait_deadline: Deadline | None = None
    ) -> bytes:
        encoding = raw.headers.get("Content-Encoding")
        unsupported = unsupported_encoding(encoding)
        if raw.is_stream_consumed:
            body = await raw.aread()
            if unsupported is not None:
                exc = UnsupportedEncodingError(unsupported)
                exc.body = body
                raise exc
            return body
        if unsupported is not None:
            chunks: list[bytes] = []
            async for chunk in raw.aiter_raw():
                BodyReader.check_body_bounds(None, wait_deadline)
                chunks.append(chunk)
            exc = UnsupportedEncodingError(unsupported)
            exc.body = b"".join(chunks)
            raise exc
        validator = encoding_validator(encoding)
        if validator is not None:
            raw.stream = _ObservingStream(raw.stream, validator.feed)
        decoded: list[bytes] = []
        async for chunk in raw.aiter_bytes():
            BodyReader.check_body_bounds(None, wait_deadline)
            decoded.append(chunk)
        if validator is not None:
            validator.finish()
        return b"".join(decoded)

    @staticmethod
    def check_body_bounds(deadline: Deadline | None, wait_deadline: Deadline | None) -> None:
        for bound in (deadline, wait_deadline):
            if bound is not None and bound.expired():
                msg = "the body read passed the call's overall bound"
                raise httpx2.ReadTimeout(msg)

    def apply_body_timeout(
        self,
        raw: httpx2.Response,
        *,
        deadline: Deadline | None,
        wait_deadline: Deadline | None,
    ) -> None:
        request = getattr(raw, "request", None)
        if request is None:
            return
        extensions = cast("dict[str, object]", request.extensions)
        timeouts = cast("dict[str, object] | None", extensions.get("timeout"))
        if isinstance(timeouts, dict):
            limits = [self.inactivity_limit]
            for bound in (deadline, wait_deadline):
                if bound is not None:
                    remaining = bound.remaining()
                    if remaining is not None:
                        limits.append(remaining)
            timeouts["read"] = max(0.001, min(limits))

    def response_from_raw(
        self, raw: httpx2.Response, body: bytes, *, unsupported_encoding: str | None = None
    ) -> Response:
        return Response(
            unsupported_encoding=(
                None
                if unsupported_encoding is None
                else redact_text(unsupported_encoding, self.secret)
            ),
            status=raw.status_code,
            headers=[
                (key.decode("latin-1"), value.decode("latin-1")) for key, value in raw.headers.raw
            ],
            body=body,
            arrived_at=self.clock.now(),
            secret=self.secret,
        )


def least_remaining(*bounds: Deadline | None) -> float | None:
    left = [r for bound in bounds if bound is not None and (r := bound.remaining()) is not None]
    return max(0.0, min(left)) if left else None


@final
class BodyTimeoutError(Exception):
    def __init__(self, response: Response, cause: BaseException) -> None:
        super().__init__()
        self.response: Response = response
        self.cause: BaseException = cause


@final
class BodyFailureError(Exception):
    def __init__(self, response: Response, cause: BaseException) -> None:
        super().__init__()
        self.response: Response = response
        self.cause: BaseException = cause
