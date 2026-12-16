"""Read a response body within the call's time bounds."""

import asyncio
from typing import cast, final

import httpx2

from alsoasked._bounded import attempt_window
from alsoasked._call import (
    Deadline,
)
from alsoasked._config import Clock
from alsoasked._decoding import BodyDecodeError, BodyDecoder, UnsupportedEncodingError
from alsoasked._messages import redact_text
from alsoasked._response import Response


@final
class BodyReader:
    """Read response bodies for the sync and async drivers."""

    def __init__(self, clock: Clock, inactivity_limit: float, secret: str | None = None) -> None:
        """Create the reader.

        Args:
            clock: The clock seam, real time unless a test replaces it.
            inactivity_limit: The longest gap, in seconds, without body bytes.
            secret: The client's API key, kept out of error text.
        """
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
        """Read a response body raw and decode it, proving a compressed stream finished.

        Args:
            raw: The raw response.
            deadline: The call's overall bound.
            wait_deadline: The wait-timeout bound.

        Returns:
            The decoded body.

        Raises:
            UnsupportedEncodingError: With the undecoded body, when no decoder handles the
                response's Content-Encoding.
        """
        if raw.is_stream_consumed:
            # Mock and in-memory transports hand back an already-decoded response.
            body = raw.read()
            try:
                _ = BodyDecoder(raw.headers.get("Content-Encoding"))
            except UnsupportedEncodingError as exc:
                exc.body = body
                raise
            return body
        try:
            decoder = BodyDecoder(raw.headers.get("Content-Encoding"))
        except UnsupportedEncodingError as exc:
            chunks: list[bytes] = []
            for chunk in raw.iter_raw():
                BodyReader.check_body_bounds(deadline, wait_deadline)
                chunks.append(chunk)
            exc.body = b"".join(chunks)
            raise
        decoded: list[bytes] = []
        for chunk in raw.iter_raw():
            BodyReader.check_body_bounds(deadline, wait_deadline)
            decoded.append(decoder.feed(chunk))
        decoded.append(decoder.finish())
        return b"".join(decoded)

    @staticmethod
    async def read_body_bytes_async(
        raw: httpx2.Response, *, wait_deadline: Deadline | None = None
    ) -> bytes:
        """Async form of ``_read_body_bytes``.

        Args:
            raw: The raw response.
            wait_deadline: The wait-timeout bound.

        Returns:
            The decoded body.

        Raises:
            UnsupportedEncodingError: With the undecoded body, when no decoder handles the
                response's Content-Encoding.
        """
        if raw.is_stream_consumed:
            body = await raw.aread()
            try:
                _ = BodyDecoder(raw.headers.get("Content-Encoding"))
            except UnsupportedEncodingError as exc:
                exc.body = body
                raise
            return body
        try:
            decoder = BodyDecoder(raw.headers.get("Content-Encoding"))
        except UnsupportedEncodingError as exc:
            chunks: list[bytes] = []
            async for chunk in raw.aiter_raw():
                BodyReader.check_body_bounds(None, wait_deadline)
                chunks.append(chunk)
            exc.body = b"".join(chunks)
            raise
        decoded: list[bytes] = []
        async for chunk in raw.aiter_raw():
            BodyReader.check_body_bounds(None, wait_deadline)
            decoded.append(decoder.feed(chunk))
        decoded.append(decoder.finish())
        return b"".join(decoded)

    @staticmethod
    def check_body_bounds(deadline: Deadline | None, wait_deadline: Deadline | None) -> None:
        """Raise a timeout when an overall bound passes during a body read.

        Args:
            deadline: The call's overall bound.
            wait_deadline: The wait-timeout bound.

        Raises:
            httpx2.ReadTimeout: When either bound has passed.
        """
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
        """Set the read timeout to the earliest of the inactivity and overall bounds.

        Args:
            raw: The raw response.
            deadline: The call's overall bound.
            wait_deadline: The wait-timeout bound.
        """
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
    """Return the shortest time left on the active bounds.

    Args:
        *bounds: The deadlines that apply; ``None`` entries are skipped.

    Returns:
        The seconds left, or ``None`` when no bound is active.
    """
    left = [r for bound in bounds if bound is not None and (r := bound.remaining()) is not None]
    return max(0.0, min(left)) if left else None


@final
class BodyTimeoutError(Exception):
    """A body read that crossed the request's time limit."""

    def __init__(self, response: Response, cause: BaseException) -> None:
        """Create a body-timeout marker.

        Args:
            response: The partial response read so far.
            cause: The stack's timeout exception.
        """
        super().__init__()
        self.response: Response = response
        self.cause: BaseException = cause


@final
class BodyFailureError(Exception):
    """A body read that failed after response headers arrived."""

    def __init__(self, response: Response, cause: BaseException) -> None:
        """Create a body-failure marker.

        Args:
            response: The partial response read so far.
            cause: The stack's exception.
        """
        super().__init__()
        self.response: Response = response
        self.cause: BaseException = cause
