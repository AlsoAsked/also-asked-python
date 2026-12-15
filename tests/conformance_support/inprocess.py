"""The virtual clock and the in-process transport that answers from a scenario's exchanges."""

from __future__ import annotations

import copy
import json
import re
import threading
import urllib.parse
from typing import TYPE_CHECKING, Any, cast

import httpx2
from typing_extensions import override

from conformance_support.scenarios import CONFORMANCE, api_key, parse_time, reply_body

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Iterator


class Cancelled(BaseException):
    """Marker for a scenario call cancelled on the virtual clock."""


class VirtualClock:
    """A virtual wall clock, monotonic clock and sleep function for one scenario."""

    def __init__(
        self, start: float, server_offset: float = 0.0, sleep_overrun: float = 0.0
    ) -> None:
        self.wall = start
        self.mono = 0.0
        self.server_offset = server_offset
        self.sleep_overrun = sleep_overrun
        self.bound_ends: list[float] = []
        self.sleeps: list[float] = []
        self.cancel_at: float | None = None
        self._lock = threading.Lock()

    def now(self) -> float:
        return self.wall

    def monotonic(self) -> float:
        return self.mono

    def watch_bounds(self, calls: list[dict[str, Any]]) -> None:
        """Note where the wait and deadline bounds of the calls about to start end."""
        for call in calls:
            for name in ("waitTimeout", "deadline"):
                value = call.get("args", {}).get(name)
                if isinstance(value, dict) and isinstance(value.get("seconds"), (int, float)):
                    self.bound_ends.append(self.mono + float(value["seconds"]))

    def sleep(self, seconds: float) -> None:
        seconds = max(0.0, seconds)
        with self._lock:
            ends_at_bound = any(abs(self.mono + seconds - end) < 1e-9 for end in self.bound_ends)
            if seconds > 0.0 and not ends_at_bound:
                seconds += self.sleep_overrun
            self.sleeps.append(seconds)
            if self.cancel_at is not None and self.mono < self.cancel_at <= self.mono + seconds:
                elapsed = self.cancel_at - self.mono
                self.wall += elapsed
                self.mono = self.cancel_at
                self.cancel_at = None
                cancelled = True
            else:
                self.wall += seconds
                self.mono += seconds
                cancelled = False
        if cancelled:
            raise Cancelled


class InProcessTransport(httpx2.BaseTransport, httpx2.AsyncBaseTransport):
    """The transport seam: consume scripted exchanges in order with virtual time."""

    def __init__(
        self,
        scenario: dict[str, Any],
        clock: VirtualClock,
        *,
        base_path: str,
    ) -> None:
        self.scenario = scenario
        self.clock = clock
        self.exchanges = copy.deepcopy(scenario["exchanges"])
        self.index = 0
        self.base_path = base_path
        self.unexpected: list[str] = []
        self.log: list[tuple[str, float, float | None]] = []
        self._lock = threading.Lock()
        self._lane_exchanges: dict[int, list[dict[str, Any]]] = {}
        for exchange in self.exchanges:
            lane = exchange.get("lane")
            if lane is not None:
                self._lane_exchanges.setdefault(int(lane), []).append(exchange)
        self._lane_positions: dict[int, int] = dict.fromkeys(self._lane_exchanges, 0)
        self._lane_by_key: dict[str, int] = {}
        self._lane_started: dict[int, float] = {}
        self._request_limits: dict[int, float] = {}

    @override
    async def handle_async_request(self, request: httpx2.Request) -> httpx2.Response:
        """Serve the async client from the same scripted exchange."""
        return self.handle_request(request)

    def _next_exchange(self, request: httpx2.Request, path: str) -> dict[str, Any] | None:
        """Return the next exchange for a request, honouring lanes (CONTRACT.md runners).

        A keyed request takes the next free lane and keeps it for its key; a keyless request takes
        the lane whose next exchange has its method and path. Without lanes, exchanges stay in
        script order. The lock makes the selection atomic on free-threaded Python.
        """
        if not self._lane_exchanges:
            if self.index >= len(self.exchanges):
                return None
            exchange = cast("dict[str, Any]", self.exchanges[self.index])
            self.index += 1
            return exchange
        key = request.headers.get("Idempotency-Key")
        lane: int | None = None
        if key is not None:
            lane = self._lane_by_key.get(key)
            if lane is None:
                for candidate in sorted(self._lane_exchanges):
                    if (
                        self._lane_positions[candidate] < len(self._lane_exchanges[candidate])
                        and candidate not in self._lane_by_key.values()
                    ):
                        lane = candidate
                        self._lane_by_key[key] = candidate
                        break
        else:
            for candidate in sorted(self._lane_exchanges):
                position = self._lane_positions[candidate]
                lane_items = self._lane_exchanges[candidate]
                if position >= len(lane_items):
                    continue
                expected = lane_items[position]["request"]
                if expected["method"] == request.method and expected["path"] == path:
                    lane = candidate
                    break
        if lane is None:
            return None
        position = self._lane_positions[lane]
        lane_items = self._lane_exchanges[lane]
        if position >= len(lane_items):
            return None
        self._lane_positions[lane] = position + 1
        if lane not in self._lane_started:
            self._lane_started[lane] = self.clock.mono
        return lane_items[position]

    @property
    def consumed(self) -> int:
        """The number of exchanges consumed, in all lanes and in script order."""
        return self.index + sum(self._lane_positions.values())

    @property
    def remaining(self) -> int:
        """The number of exchanges not consumed."""
        return len(self.exchanges) - self.consumed

    @override
    def handle_request(self, request: httpx2.Request) -> httpx2.Response:
        path = request.url.path[len(self.base_path) :] or "/"
        sorted_query = urllib.parse.urlencode(sorted(request.url.params.multi_items()))
        with self._lock:
            exchange = self._next_exchange(request, path)
            if exchange is None:
                self.unexpected.append(f"{request.method} {request.url.path}")
                return httpx2.Response(418, json={"message": "unexpected"})
            lane_origin = (
                self._lane_started.get(exchange["lane"])
                if exchange.get("lane") is not None
                else None
            )
            entry = f"{request.method} {path}{'?' + sorted_query if sorted_query else ''}"
            self.log.append((entry, self.clock.mono, lane_origin))
        expected = exchange["request"]
        problems: list[str] = []
        window = expected.get("window")
        lane = exchange.get("lane")
        if window is not None:
            elapsed = (
                self.clock.mono - self._lane_started.get(lane, 0.0)
                if lane is not None
                else self.clock.mono
            )
            if not float(window[0]) <= elapsed <= float(window[1]):
                problems.append(f"request at {elapsed} outside window {window[0]}..{window[1]}")
        expected_limit = expected.get("timeToHeaders")
        if expected_limit is not None:
            actual_limit = request.extensions.get("x-alsoasked-time-to-headers")
            if actual_limit is None or abs(float(actual_limit) - float(expected_limit)) > 0.05:
                problems.append(f"timeToHeaders {actual_limit} != {expected_limit}")
        if request.method != expected["method"]:
            problems.append(f"method {request.method} != {expected['method']}")
        if path != expected["path"]:
            problems.append(f"path {path} != {expected['path']}")
        # Every expanded request has a query; an absent one means no query string at all.
        expected_query = expected.get("query") or {}
        pairs = request.url.params.multi_items()
        query = dict(pairs)
        if len(pairs) != len(query) or query != expected_query:
            problems.append(f"query {pairs} != {expected_query}")
        body = request.content
        expected_body = expected.get("body")
        if expected_body is not None:
            try:
                actual_json = json.loads(body)
            except Exception:
                actual_json = None
            if actual_json != expected_body.get("json"):
                problems.append(f"body {actual_json} != {expected_body.get('json')}")
        elif body:
            problems.append("unexpected body")
        headers = {key.lower(): value for key, value in request.headers.items()}
        required = expected.get("headers", {}).get("required", {})
        for name, value in required.items():
            actual = headers.get(name.lower())
            sent = len(request.headers.get_list(name))
            if sent > 1:
                problems.append(f"required header {name} was sent {sent} times")
                continue
            if name == "X-Api-Key":
                value = api_key(self.scenario)
            if name == "Idempotency-Key" and isinstance(value, str) and value.startswith("$"):
                if actual is None or re.fullmatch(r"[0-9a-f-]{36}", actual) is None:
                    problems.append(f"header {name} {actual!r} is no UUID")
                continue
            if isinstance(value, dict) and "$ref" in value:
                continue
            if isinstance(value, dict) and "mediaType" in value:
                if actual is None or actual.split(";")[0].strip() != value["mediaType"]:
                    problems.append(f"header {name} {actual!r} mediaType {value['mediaType']}")
            elif isinstance(value, dict) and "pattern" in value:
                if actual is None or re.search(value["pattern"], actual) is None:
                    problems.append(f"header {name} {actual!r} !~ {value['pattern']}")
            elif isinstance(value, dict) and "$uuid4" in value:
                if (
                    actual is None
                    or re.fullmatch(
                        r"[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}",
                        actual,
                    )
                    is None
                ):
                    problems.append(f"header {name} {actual!r} !~ uuid4")
            elif actual != value:
                problems.append(f"header {name} {actual!r} != {value!r}")
        for name in expected.get("headers", {}).get("forbidden", []):
            if name.lower() in headers:
                problems.append(f"forbidden header {name}")
        for name in expected.get("headers", {}).get("exactlyOnce", []):
            count = len(request.headers.get_list(name))
            if count != 1:
                problems.append(f"header {name} was sent {count} times, expected exactly once")
        key = headers.get("idempotency-key")
        exchange["key"] = key
        same = expected.get("sameIdempotencyKeyAs")
        if same is not None:
            earlier = next((item for item in self.exchanges if item["id"] == same), None)
            if earlier is None or earlier.get("key") != key:
                problems.append(f"Idempotency-Key differs from exchange {same}'s")
        exchange.setdefault("failures", []).extend(problems)
        reply = exchange["reply"]
        fault = reply.get("fault")
        if fault == "timeout":
            limit = expected.get("timeToHeaders")
            if limit is None:
                limit = 60.0
            self.clock.sleep(float(limit))
            raise httpx2.ReadTimeout("scripted timeout", request=request)
        if fault == "reset-before-write" or fault == "reset-after-write":
            raise httpx2.ReadError("scripted reset", request=request)
        delay = float(reply.get("delayHeaders", 0))
        if delay:
            self.clock.sleep(delay)
        body_bytes = reply_body(reply)
        headers_list = [(name, value) for name, value in reply.get("headers", [])]
        omitted = {name.lower() for name in reply.get("omitHeaders", [])}
        if "date" not in omitted and not any(name.lower() == "date" for name, _ in headers_list):
            headers_list.append(("Date", http_date(self._date_epoch(exchange))))
        if fault == "truncated-body":
            full_length = len(body_bytes)
            body_bytes = body_bytes[: full_length // 2]
            headers_list.append(("Content-Length", str(full_length)))
            if 200 <= int(reply.get("status", 200)) < 300:
                raise httpx2.ReadError("scripted truncated body", request=request)
            return httpx2.Response(
                int(reply.get("status", 200)),
                headers=headers_list,
                stream=CutStream(body_bytes),
                request=request,
            )
        if fault == "bad-encoding":
            headers_list.append(("Content-Encoding", "gzip"))
            body_bytes = body_bytes[: len(body_bytes) // 2] + b"\x00not-gzip-data" * 8
        elif reply.get("encoding"):
            encoding = reply["encoding"]
            body_bytes = (CONFORMANCE / "scenarios" / encoding["file"]).read_bytes()
            headers_list.append(("Content-Encoding", encoding["contentEncoding"]))
        status = int(reply.get("status", 200))
        gap = float(reply.get("bodyGap", 0))
        if gap:
            return httpx2.Response(
                status,
                headers=headers_list,
                stream=GapStream(body_bytes, gap, self.clock, request),
                request=request,
            )
        # A real stack hands the SDK a streaming body, so its own decoder runs on the raw bytes.
        return httpx2.Response(
            status, headers=headers_list, stream=httpx2.ByteStream(body_bytes), request=request
        )

    def _date_epoch(self, exchange: dict[str, Any]) -> float:
        """Return the scripted ``Date`` for an exchange.

        The mock server sets Date to the scenario start plus the server offset plus the exchange's
        window start. An exchange without a window uses the last earlier window start in script
        order across steps, else the scenario start (CONTRACT.md, "Runners").
        """
        start = parse_time(self.scenario.get("clock", {}).get("start", "2026-12-01T12:00:00Z"))
        window_start = 0.0
        for item in self.exchanges:
            if item is exchange:
                break
            earlier = item["request"].get("window")
            if earlier is not None:
                window_start = float(earlier[0])
        window = exchange["request"].get("window")
        if window is not None:
            window_start = float(window[0])
        return start + self.clock.server_offset + window_start


class CutStream(httpx2.SyncByteStream, httpx2.AsyncByteStream):
    """A body that stops early: the headers arrived, then the connection broke mid-body."""

    def __init__(self, part: bytes) -> None:
        self._part = part

    @override
    def __iter__(self) -> Iterator[bytes]:
        yield self._part
        raise httpx2.ReadError("scripted truncated body")

    @override
    async def __aiter__(self) -> AsyncIterator[bytes]:
        yield self._part
        raise httpx2.ReadError("scripted truncated body")


class GapStream(httpx2.SyncByteStream, httpx2.AsyncByteStream):
    """A body that sends its first half, pauses ``gap`` virtual seconds, then sends the rest.

    The pause runs on the virtual clock, so a cancel during it ends the read. A pause longer than
    the read timeout the SDK set on the request stops at that timeout, as a socket read would.
    """

    def __init__(
        self, body: bytes, gap: float, clock: VirtualClock, request: httpx2.Request
    ) -> None:
        self._body = body
        self._gap = gap
        self._clock = clock
        self._request = request

    def _pause(self) -> None:
        timeouts = self._request.extensions.get("timeout", {})
        limit = timeouts.get("read") if isinstance(timeouts, dict) else None
        if limit is not None and float(limit) < self._gap:
            self._clock.sleep(float(limit))
            raise httpx2.ReadTimeout("scripted body gap", request=self._request)
        self._clock.sleep(self._gap)

    @override
    def __iter__(self) -> Iterator[bytes]:
        half = len(self._body) // 2
        yield self._body[:half]
        self._pause()
        yield self._body[half:]

    @override
    async def __aiter__(self) -> AsyncIterator[bytes]:
        half = len(self._body) // 2
        yield self._body[:half]
        self._pause()
        yield self._body[half:]


def http_date(epoch: float) -> str:
    import email.utils

    return email.utils.formatdate(epoch, usegmt=True)
