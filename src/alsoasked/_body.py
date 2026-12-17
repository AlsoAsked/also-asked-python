"""Read a response body within the call's time bounds."""

import asyncio
import importlib
from typing import cast, final

import httpx2

from alsoasked._call import (
    Deadline,
)
from alsoasked._config import Clock
from alsoasked._response import Response

_SUPPORTED_ENCODINGS = frozenset({"", "identity", "gzip", "deflate"})


class UnsupportedEncodingError(Exception):
    def __init__(self, encoding: str) -> None:
        super().__init__(encoding)
        self.encoding: str = encoding
        self.body: bytes = b""


def _importable(name: str) -> bool:
    try:
        _ = importlib.import_module(name)
    except ImportError:
        return False
    return True


def _encoding_supported(name: str) -> bool:
    if name in _SUPPORTED_ENCODINGS:
        return True
    if name == "br":
        return _importable("brotli") or _importable("brotlicffi")
    if name == "zstd":
        return _importable("compression.zstd") or _importable("backports.zstd")
    return False


def unsupported_encoding(content_encoding: str | None) -> str | None:
    names = [item.strip().lower() for item in (content_encoding or "").split(",") if item.strip()]
    for name in reversed(names):
        if not _encoding_supported(name):
            return name
    return None


@final
class BodyReader:
    def __init__(self, clock: Clock, inactivity_limit: float) -> None:
        self.clock: Clock = clock
        self.inactivity_limit: float = inactivity_limit

    def read_response(
        self,
        raw: httpx2.Response,
        *,
        deadline: Deadline | None = None,
        wait_deadline: Deadline | None = None,
        attempt_deadline: Deadline | None = None,
    ) -> Response:
        self.apply_body_timeout(
            raw,
            deadline=deadline,
            wait_deadline=wait_deadline,
            attempt_deadline=attempt_deadline,
        )
        try:
            body = self.read_body_bytes(
                raw,
                deadline=deadline,
                wait_deadline=wait_deadline,
                attempt_deadline=attempt_deadline,
            )
        except UnsupportedEncodingError as exc:
            return self.response_from_raw(raw, exc.body, unsupported_encoding=exc.encoding)
        except httpx2.TimeoutException as exc:
            raise BodyTimeoutError(self.response_from_raw(raw, b""), exc) from exc
        except httpx2.HTTPError as exc:
            raise BodyFailureError(self.response_from_raw(raw, b""), exc) from exc
        return self.response_from_raw(raw, body)

    async def read_response_async(
        self,
        raw: httpx2.Response,
        *,
        deadline: Deadline | None = None,
        wait_deadline: Deadline | None = None,
        attempt_deadline: Deadline | None = None,
    ) -> Response:
        self.apply_body_timeout(
            raw,
            deadline=deadline,
            wait_deadline=wait_deadline,
            attempt_deadline=attempt_deadline,
        )
        try:
            async with asyncio.timeout(least_remaining(deadline, wait_deadline, attempt_deadline)):
                body = await self.read_body_bytes_async(
                    raw,
                    deadline=deadline,
                    wait_deadline=wait_deadline,
                    attempt_deadline=attempt_deadline,
                )
        except UnsupportedEncodingError as exc:
            return self.response_from_raw(raw, exc.body, unsupported_encoding=exc.encoding)
        except TimeoutError as exc:
            timeout = httpx2.ReadTimeout("the body read passed the call's overall bound")
            raise BodyTimeoutError(self.response_from_raw(raw, b""), timeout) from exc
        except httpx2.TimeoutException as exc:
            raise BodyTimeoutError(self.response_from_raw(raw, b""), exc) from exc
        except httpx2.HTTPError as exc:
            raise BodyFailureError(self.response_from_raw(raw, b""), exc) from exc
        return self.response_from_raw(raw, body)

    def read_body_bytes(
        self,
        raw: httpx2.Response,
        *,
        deadline: Deadline | None = None,
        wait_deadline: Deadline | None = None,
        attempt_deadline: Deadline | None = None,
    ) -> bytes:
        encoding = raw.headers.get("Content-Encoding")
        unsupported = unsupported_encoding(encoding)
        if raw.is_stream_consumed:
            body = raw.read()
            if unsupported is not None and body:
                exc = UnsupportedEncodingError(unsupported)
                exc.body = body
                raise exc
            return body
        if unsupported is not None:
            chunks: list[bytes] = []
            for chunk in raw.iter_raw():
                self.check_body_bounds(deadline, wait_deadline, attempt_deadline)
                chunks.append(chunk)
            body = b"".join(chunks)
            if not body:
                return body
            exc = UnsupportedEncodingError(unsupported)
            exc.body = body
            raise exc
        decoded: list[bytes] = []
        for chunk in raw.iter_bytes():
            self.check_body_bounds(deadline, wait_deadline, attempt_deadline)
            self.apply_body_timeout(
                raw,
                deadline=deadline,
                wait_deadline=wait_deadline,
                attempt_deadline=attempt_deadline,
            )
            decoded.append(chunk)
        return b"".join(decoded)

    async def read_body_bytes_async(
        self,
        raw: httpx2.Response,
        *,
        deadline: Deadline | None = None,
        wait_deadline: Deadline | None = None,
        attempt_deadline: Deadline | None = None,
    ) -> bytes:
        encoding = raw.headers.get("Content-Encoding")
        unsupported = unsupported_encoding(encoding)
        if raw.is_stream_consumed:
            body = await raw.aread()
            if unsupported is not None and body:
                exc = UnsupportedEncodingError(unsupported)
                exc.body = body
                raise exc
            return body
        if unsupported is not None:
            chunks: list[bytes] = []
            async for chunk in raw.aiter_raw():
                self.check_body_bounds(deadline, wait_deadline, attempt_deadline)
                chunks.append(chunk)
            body = b"".join(chunks)
            if not body:
                return body
            exc = UnsupportedEncodingError(unsupported)
            exc.body = body
            raise exc
        decoded: list[bytes] = []
        async for chunk in raw.aiter_bytes():
            self.check_body_bounds(deadline, wait_deadline, attempt_deadline)
            self.apply_body_timeout(
                raw,
                deadline=deadline,
                wait_deadline=wait_deadline,
                attempt_deadline=attempt_deadline,
            )
            decoded.append(chunk)
        return b"".join(decoded)

    @staticmethod
    def check_body_bounds(
        deadline: Deadline | None,
        wait_deadline: Deadline | None,
        attempt_deadline: Deadline | None = None,
    ) -> None:
        for bound in (deadline, wait_deadline, attempt_deadline):
            if bound is not None and bound.expired():
                msg = "the body read passed the call's overall bound"
                raise httpx2.ReadTimeout(msg)

    def apply_body_timeout(
        self,
        raw: httpx2.Response,
        *,
        deadline: Deadline | None,
        wait_deadline: Deadline | None,
        attempt_deadline: Deadline | None,
    ) -> None:
        request = getattr(raw, "request", None)
        if request is None:
            return
        extensions = cast("dict[str, object]", request.extensions)
        timeouts = cast("dict[str, object] | None", extensions.get("timeout"))
        if isinstance(timeouts, dict):
            limits = [self.inactivity_limit]
            for bound in (deadline, wait_deadline, attempt_deadline):
                if bound is not None:
                    remaining = bound.remaining()
                    if remaining is not None:
                        limits.append(remaining)
            timeouts["read"] = max(0.001, min(limits))

    def response_from_raw(
        self, raw: httpx2.Response, body: bytes, *, unsupported_encoding: str | None = None
    ) -> Response:
        return Response(
            unsupported_encoding=unsupported_encoding,
            status=raw.status_code,
            headers=[
                (key.decode("latin-1"), value.decode("latin-1")) for key, value in raw.headers.raw
            ],
            body=body,
            arrived_at=self.clock.now(),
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
