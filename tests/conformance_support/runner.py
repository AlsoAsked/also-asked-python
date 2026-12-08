"""Run the frozen scenarios in process, through the mock server, and the wire cases.

The runner is deliberately test-only. It maps the contract's concept calls and argument forms to
this SDK, drives internal clock/sleep/random/key seams, and writes the results document that
``tools/check_results.py`` validates against the manifest.
"""

from __future__ import annotations

import base64
import copy
import dataclasses
import datetime as dt
import enum
import importlib
import importlib.util
import json
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
import uuid
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

import httpx2
from typing_extensions import override

import alsoasked
from alsoasked import AlsoAskedClient
from alsoasked._errors import AlsoAskedError

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Iterator

ROOT = Path(__file__).resolve().parents[2]
CONFORMANCE = ROOT / "conformance"
MANIFEST = json.loads((CONFORMANCE / "scenarios/manifest.json").read_text(encoding="utf-8"))
DEFAULT_CLOCK_START = 1796126400.0
sys.path.insert(0, str(CONFORMANCE))
_messages = importlib.import_module("tools.messages")
MESSAGES: Any = _messages.Messages("python")


def load_scenario(scenario_id: str, case: str | None = None) -> dict[str, Any]:
    """Load an expanded scenario and apply one case through the mock server's merge."""
    module = sys.modules.get("alsoasked_conformance_mock")
    if module is None:
        spec = importlib.util.spec_from_file_location(
            "alsoasked_conformance_mock", CONFORMANCE / "mock/server.py"
        )
        assert spec is not None and spec.loader is not None
        module = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = module
        spec.loader.exec_module(module)
    entry = next(item for item in MANIFEST["scenarios"] if item["id"] == scenario_id)
    scenario = cast(
        "dict[str, Any]", json.loads((CONFORMANCE / entry["file"]).read_text(encoding="utf-8"))
    )
    if case is not None:
        scenario = module.merge_case(scenario, scenario["cases"][case])
    return scenario


def has_deadline_argument(node: Any) -> bool:
    """Whether any step passes a ``deadline`` argument."""
    if isinstance(node, dict):
        args = node.get("args")
        if isinstance(args, dict) and "deadline" in args:
            return True
        return any(has_deadline_argument(value) for value in node.values())
    if isinstance(node, list):
        return any(has_deadline_argument(value) for value in node)
    return False


def is_deadline_scenario(scenario_id: str, case: str | None = None) -> bool:
    """Whether the scenario takes a ``deadline`` step argument, which only the sync client has."""
    return has_deadline_argument(load_scenario(scenario_id, case)["steps"])


class VirtualClock:
    """A virtual wall clock, monotonic clock and sleep function for one scenario."""

    def __init__(self, start: float, server_offset: float = 0.0) -> None:
        self.wall = start
        self.mono = 0.0
        self.server_offset = server_offset
        self.sleeps: list[float] = []
        self.cancel_at: float | None = None
        self._lock = threading.Lock()

    def now(self) -> float:
        return self.wall

    def monotonic(self) -> float:
        return self.mono

    def sleep(self, seconds: float) -> None:
        seconds = max(0.0, seconds)
        with self._lock:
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
            raise _Cancelled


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
        with self._lock:
            exchange = self._next_exchange(request, path)
            if exchange is None:
                self.unexpected.append(f"{request.method} {request.url.path}")
                return httpx2.Response(418, json={"message": "unexpected"})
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
        query = dict(request.url.params)
        if query != (expected.get("query") or {}):
            problems.append(f"query {query} != {expected.get('query')}")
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
            if name == "X-Api-Key":
                value = _api_key(self.scenario)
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
        body_bytes = _reply_body(reply)
        headers_list = [(name, value) for name, value in reply.get("headers", [])]
        omitted = {name.lower() for name in reply.get("omitHeaders", [])}
        if "date" not in omitted and not any(name.lower() == "date" for name, _ in headers_list):
            window = expected.get("window")
            at = self.clock.wall
            # The mock server sets Date to the scenario start plus the server offset plus the
            # current exchange's window start (CONTRACT.md, "Runners").
            at = self.clock.wall + self.clock.server_offset
            if window is not None:
                at = _parse_time(
                    self.scenario.get("clock", {}).get("start", "2026-12-01T12:00:00Z")
                )
                at += self.clock.server_offset + float(window[0])
            headers_list.append(("Date", _http_date(at)))
        if fault == "truncated-body":
            full_length = len(body_bytes)
            body_bytes = body_bytes[: full_length // 2]
            headers_list.append(("Content-Length", str(full_length)))
            if 200 <= int(reply.get("status", 200)) < 300:
                raise httpx2.ReadError("scripted truncated body", request=request)
            return httpx2.Response(
                int(reply.get("status", 200)),
                headers=headers_list,
                stream=_CutStream(body_bytes),
                request=request,
            )
        if fault == "bad-encoding":
            headers_list.append(("Content-Encoding", "gzip"))
            body_bytes = body_bytes[: len(body_bytes) // 2] + b"\x00not-gzip-data" * 8
        elif reply.get("encoding"):
            encoding = reply["encoding"]
            body_bytes = (CONFORMANCE / "scenarios" / encoding["file"]).read_bytes()
            headers_list.append(("Content-Encoding", encoding["contentEncoding"]))
        return httpx2.Response(
            int(reply.get("status", 200)),
            headers=headers_list,
            content=body_bytes,
            request=request,
        )


class _CutStream(httpx2.SyncByteStream, httpx2.AsyncByteStream):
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


def _http_date(epoch: float) -> str:
    import email.utils

    return email.utils.formatdate(epoch, usegmt=True)


def _api_key(scenario: dict[str, Any]) -> str:
    client = scenario.get("client", {})
    value = client.get("apiKey") or client.get("env", {}).get("ALSOASKED_API_KEY")
    if value == "$sandboxKey":
        return "aa-sandbox-conformance0000000000000000000000000000"
    if value == "$liveKey":
        return "aa-live-conformance0000000000000000000000000000"
    return value or ""


def _reply_body(reply: dict[str, Any]) -> bytes:
    body = reply.get("body")
    if body is None:
        return b""
    if "json" in body:
        return json.dumps(body["json"], separators=(",", ":")).encode()
    if "text" in body:
        return str(body["text"]).encode()
    if "file" in body:
        data = (CONFORMANCE / "scenarios" / body["file"]).read_bytes()
        return base64.b64decode(data) if body["file"].endswith(".b64") else data
    generated = body["generated"]
    if generated["kind"] == "search":
        return b"".join(
            _generated_search(int(generated.get("terms", 1)), int(generated.get("depth", 2)))
        )
    if generated["kind"] == "filler-html":
        size = int(generated["bytes"])
        return (b"<html><body>" + b"<p>Bad gateway.</p>" * (size // 19 + 1))[:size]
    return b"x" * int(generated["bytes"])


def _generated_search(terms: int, depth: int) -> list[bytes]:
    def result(position: list[int], level: int) -> dict[str, Any]:
        children = (
            [result([*position, index], level + 1) for index in range(1, 4)]
            if level < depth
            else []
        )
        return {
            "question": f"Generated question at {'.'.join(map(str, position))}?",
            "position": position,
            "answer_excerpt": "x" * 100,
            "answer_href": "https://example.com/" + "/".join(map(str, position)),
            "answer_page_title": "Example",
            "ai_overview": False,
            "ai_overview_hrefs": [],
            "ai_overview_page_titles": [],
            "results": children,
        }

    queries = [
        {
            "term": f"generated term {index}",
            "status": "success",
            "language_fallback": False,
            "region_fallback": False,
            "results": [result([1], 1)],
        }
        for index in range(terms)
    ]
    search = {
        "id": "9J1VrsN0ku2E6xW8M5Xh3zylpfZgIcba",
        "language": "en",
        "region": "gb",
        "latitude": 51.5072,
        "longitude": -0.1276,
        "status": "success",
        "deleted": False,
        "depth": depth,
        "cached": False,
        "created_at": "2023-01-01T00:00:00+00:00",
        "updated_at": "2023-01-01T00:00:00+00:00",
        "cached_at": None,
        "queries": queries,
    }
    return [json.dumps(search, separators=(",", ":")).encode()]


def _normalise_value(value: Any) -> Any:
    """Dump an SDK value into the contract's camelCase normalised shape."""
    if isinstance(value, enum.Enum):
        return value.value
    if isinstance(value, alsoasked.Coordinates):
        return {"latitude": value.latitude, "longitude": value.longitude}
    if isinstance(value, alsoasked.Search):
        return {
            "id": value.id,
            "language": value.language,
            "region": value.region,
            "coordinates": None
            if value.coordinates is None
            else {"latitude": value.coordinates.latitude, "longitude": value.coordinates.longitude},
            "status": value.status,
            "deleted": value.deleted,
            "depth": value.depth,
            "cached": value.cached,
            "createdAt": value.created_at,
            "updatedAt": value.updated_at,
            "cachedAt": value.cached_at,
            "queries": [_normalise_value(query) for query in value.queries],
            "isComplete": value.is_complete,
            "isDeleted": value.is_deleted,
            "resultsDepthFirst": [
                list(position)
                for query in value.queries
                for position in _result_positions(query.results)
            ],
        }
    if isinstance(value, alsoasked.SearchSummary):
        return {
            "id": value.id,
            "language": value.language,
            "region": value.region,
            "coordinates": None
            if value.coordinates is None
            else {"latitude": value.coordinates.latitude, "longitude": value.coordinates.longitude},
            "status": value.status,
            "deleted": value.deleted,
            "depth": value.depth,
            "cached": value.cached,
            "createdAt": value.created_at,
            "updatedAt": value.updated_at,
            "cachedAt": value.cached_at,
            "terms": list(value.terms),
            "isDeleted": value.is_deleted,
        }
    if isinstance(value, alsoasked.SearchPage):
        return {
            "results": [_normalise_value(item) for item in value.results],
            "total": value.total,
            "page": value.page,
        }
    if isinstance(value, alsoasked.Account):
        return {
            "id": value.id,
            "name": value.name,
            "email": value.email,
            "planType": value.plan_type,
            "credits": value.credits,
            "planCredits": value.plan_credits,
            "payAsYouGoCredits": value.pay_as_you_go_credits,
            "creditsResetAt": value.credits_reset_at,
            "registeredAt": value.registered_at,
        }
    if isinstance(value, alsoasked.Query):
        return {
            "term": value.term,
            "status": value.status,
            "languageFallback": value.language_fallback,
            "regionFallback": value.region_fallback,
            "results": [_normalise_value(result) for result in value.results],
            "isSuccess": value.is_success,
            "resultsDepthFirst": [list(position) for position in _result_positions(value.results)],
        }
    if isinstance(value, alsoasked.Result):
        return {
            "question": value.question,
            "position": list(value.position),
            "answerExcerpt": value.answer_excerpt,
            "answerHref": value.answer_href,
            "answerPageTitle": value.answer_page_title,
            "aiOverview": value.ai_overview,
            "aiOverviewHrefs": list(value.ai_overview_hrefs),
            "aiOverviewPageTitles": list(value.ai_overview_page_titles),
            "results": [_normalise_value(child) for child in value.results],
            "resultsDepthFirst": [list(position) for position in _result_positions(value.results)],
        }
    if isinstance(value, alsoasked.ResponseMeta):
        return {
            "requestId": value.request_id,
            "rayId": value.ray_id,
            "credits": value.credits,
            "rateLimit": None
            if value.rate_limit is None
            else {
                "limit": value.rate_limit.limit,
                "remaining": value.rate_limit.remaining,
                "resetAt": value.rate_limit.reset_at,
            },
            "idempotencyKey": value.idempotency_key,
            "replayed": value.replayed,
        }
    if isinstance(value, alsoasked.WebhookEvent):
        return {
            "eventId": value.event_id,
            "format": value.format,
            "type": value.type,
            "environment": value.environment,
            "search": _normalise_value(value.search),
        }
    if dataclasses.is_dataclass(value):
        return {
            _camel(field.name): _normalise_value(getattr(value, field.name))
            for field in dataclasses.fields(value)
        }
    if isinstance(value, dt.datetime):
        return _rfc3339(value)
    if isinstance(value, (list, tuple)):
        return [_normalise_value(item) for item in value]
    if isinstance(value, dict):
        return {key: _normalise_value(item) for key, item in value.items()}
    return value


def _result_positions(results: tuple[alsoasked.Result, ...]) -> list[list[int]]:
    out: list[list[int]] = []
    for result in results:
        out.append(list(result.position))
        out.extend(_result_positions(result.results))
    return out


def _camel(name: str) -> str:
    head, *tail = name.split("_")
    return head + "".join(part.title() for part in tail)


def _camel_to_snake(name: str) -> str:
    return re.sub(r"(?<!^)(?=[A-Z])", "_", name).lower()


def _rfc3339(value: dt.datetime) -> str:
    moment = value.astimezone(dt.UTC)
    text = moment.strftime("%Y-%m-%dT%H:%M:%S")
    if moment.microsecond:
        text += f".{moment.microsecond:06d}".rstrip("0")
    return text + "Z"


def _normalise_error(error: BaseException) -> dict[str, Any]:
    if not isinstance(error, AlsoAskedError):
        return {"class": type(error).__name__, "message": str(error)}
    class_name = type(error).__name__
    class_name = {
        "APIError": "ApiError",
        "APIConnectionError": "ApiConnectionError",
        "APITimeoutError": "ApiTimeoutError",
    }.get(class_name, class_name)
    out: dict[str, Any] = {
        "class": class_name,
        "message": error.message,
        "retryable": error.retryable,
        "requestId": error.request_id,
        "rayId": error.ray_id,
        "credits": error.credits,
        "rateLimit": None
        if error.rate_limit is None
        else {
            "limit": error.rate_limit.limit,
            "remaining": error.rate_limit.remaining,
            "resetAt": _rfc3339(error.rate_limit.reset_at),
        },
        "retryAfter": error.retry_after,
        "searchId": error.search_id,
    }
    for name in (
        "type",
        "status_code",
        "request_ids",
        "ray_ids",
        "attempts",
        "idempotency_key",
        "content_type",
        "body_excerpt",
        "field_errors",
        "page",
        "search_inputs",
        "first_sent_at",
        "retry_before",
        "last_search",
        "reason",
        "allow",
        "location",
        "argument",
    ):
        if hasattr(error, name):
            value = getattr(error, name)
            if name == "field_errors":
                value = [{"field": item.field, "message": item.message} for item in value]
            elif name == "search_inputs":
                value = {
                    "terms": list(value.terms),
                    "language": value.language,
                    "region": value.region,
                    "depth": value.depth,
                    "fresh": value.fresh,
                    "notifyWebhooks": value.notify_webhooks,
                    "coordinates": _normalise_value(value.coordinates),
                }
            elif name in {"first_sent_at", "retry_before"}:
                value = _rfc3339(value)
            elif name == "last_search":
                value = _normalise_value(value)
            elif name in {"request_ids", "ray_ids"}:
                value = list(value)
            out[_camel(name)] = value
    if class_name == "IdempotencyKeyMismatchError":
        # The contract represents the absence of an `errors` member as an empty list.
        out.setdefault("fieldErrors", [])
    return out


def _match(actual: Any, expected: Any) -> bool:
    if expected == "$any":
        return True
    if expected == "$absent":
        return actual is None
    if expected == "$uuid4":
        return (
            isinstance(actual, str)
            and re.fullmatch(
                r"[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}",
                actual,
            )
            is not None
        )
    if isinstance(expected, dict):
        if not isinstance(actual, dict):
            return False
        return all(key in actual and _match(actual[key], value) for key, value in expected.items())
    if isinstance(expected, list):
        return (
            isinstance(actual, list)
            and len(actual) == len(expected)
            and all(_match(a, e) for a, e in zip(actual, expected, strict=True))
        )
    if isinstance(expected, bool):
        return type(actual) is bool and actual == expected
    if isinstance(expected, (int, float)):
        if isinstance(actual, bool) or not isinstance(actual, (int, float)):
            return False
        return float(actual) == float(expected)
    if isinstance(actual, dt.datetime):
        return _rfc3339(actual) == cast("str", expected)
    return cast("bool", actual == expected)


def _missing(actual: Any, expected: Any, path: str = "value") -> list[str]:
    out: list[str] = []
    if isinstance(expected, dict) and isinstance(actual, dict) and "meta" in actual:
        actual = {key: value for key, value in actual.items() if key != "meta"}
    if _match(actual, expected):
        return out
    if isinstance(expected, dict) and isinstance(actual, dict):
        for key, value in expected.items():
            if key not in actual:
                out.append(f"{path}.{key} missing")
            else:
                out.extend(_missing(actual[key], value, f"{path}.{key}"))
    elif isinstance(expected, list) and isinstance(actual, list):
        if len(actual) != len(expected):
            out.append(f"{path} length {len(actual)} != {len(expected)}")
        for index, (a, e) in enumerate(zip(actual, expected, strict=False)):
            out.extend(_missing(a, e, f"{path}[{index}]"))
    else:
        out.append(f"{path}: {actual!r} != {expected!r}")
    return out


def _resolve_arg(value: Any, steps: dict[str, Any]) -> Any:
    if isinstance(value, dict):
        if "$ref" in value:
            parts = str(value["$ref"]).split(".")
            current = steps[parts[0]]
            for part in parts[1:]:
                if part == "error":
                    continue
                if isinstance(current, dict):
                    current = current.get(part)
                else:
                    current = getattr(current, _camel_to_snake(part), None)
            return current
        if "$number" in value:
            return {"NaN": float("nan"), "Infinity": float("inf"), "-Infinity": float("-inf")}[
                value["$number"]
            ]
        if "$set" in value:
            return set(value["$set"])
        if "$frozenset" in value:
            return frozenset(value["$frozenset"])
        if "seconds" in value:
            return value["seconds"]
        return {key: _resolve_arg(item, steps) for key, item in value.items()}
    if isinstance(value, list):
        return [_resolve_arg(item, steps) for item in value]
    return value


async def _call_async(client: Any, call: str, args: dict[str, Any], steps: dict[str, Any]) -> Any:
    args = _resolve_arg(args, steps)
    args = {_camel_to_snake(key): value for key, value in args.items()}
    if isinstance(args.get("coordinates"), dict):
        args["coordinates"] = alsoasked.Coordinates(**args["coordinates"])
    if call == "op.performSearch":
        return await client.perform_search(**args)
    if call == "op.startSearch":
        return await client.start_search(**args)
    if call == "op.getAccount":
        return await client.get_account(**args)
    if call == "op.getSearch":
        return await client.get_search(**args)
    if call == "op.deleteSearch":
        return await client.delete_search(**args)
    if call == "op.listSearches":
        return await client.list_searches(**args)
    if call == "helper.waitForSearch":
        return await client.wait_for_search(**args)
    if call == "helper.iterateSearches":
        return [item async for item in client.iterate_searches(**args)]
    if call == "helper.newIdempotencyKey":
        return client.new_idempotency_key()
    if call == "helper.verifyWebhook":
        return _verify_vector(_load_vector(args["vector"]))
    if call == "helper.signWebhookForTesting":
        return _call(client, call, args, steps)
    msg = f"unknown call {call}"
    raise AssertionError(msg)


def _call(client: Any, call: str, args: dict[str, Any], steps: dict[str, Any]) -> Any:
    args = _resolve_arg(args, steps)
    args = {_camel_to_snake(key): value for key, value in args.items()}
    if isinstance(args.get("coordinates"), dict):
        args["coordinates"] = alsoasked.Coordinates(**args["coordinates"])
    if call == "op.performSearch":
        return client.perform_search(**args)
    if call == "op.startSearch":
        return client.start_search(**args)
    if call == "op.getAccount":
        return client.get_account(**args)
    if call == "op.getSearch":
        return client.get_search(**args)
    if call == "op.deleteSearch":
        return client.delete_search(**args)
    if call == "op.listSearches":
        return client.list_searches(**args)
    if call == "helper.waitForSearch":
        return client.wait_for_search(**args)
    if call == "helper.iterateSearches":
        return list(client.iterate_searches(**args))
    if call == "helper.newIdempotencyKey":
        return client.new_idempotency_key()
    if call == "helper.verifyWebhook":
        vector = _load_vector(args["vector"])
        return _verify_vector(vector)
    if call == "helper.signWebhookForTesting":
        vector = _load_vector(args["vector"])
        key = vector["signingKey"]
        if isinstance(key, dict):
            key = key["key"]
            if key == "synthetic-1":
                key = _synthetic_key(1)
            elif key == "synthetic-2":
                key = _synthetic_key(2)
        timestamp = vector["signedWith"].get("timestamp", vector["now"])
        return alsoasked.testing.sign_webhook_for_testing(
            base64.b64decode(vector["body"]["base64"]), key, int(timestamp)
        )
    msg = f"unknown call {call}"
    raise AssertionError(msg)


def _load_vector(name: str) -> dict[str, Any]:
    return cast(
        "dict[str, Any]",
        json.loads((CONFORMANCE / f"webhooks/vectors/{name}.json").read_text(encoding="utf-8")),
    )


def _verify_vector(vector: dict[str, Any]) -> Any:
    body = base64.b64decode(vector["body"]["base64"])
    headers = {name: value for name, value in vector["headers"]}
    key = vector["signingKey"]
    if isinstance(key, dict):
        key = key["key"]
        if key == "synthetic-1":
            key = _synthetic_key(1)
        elif key == "synthetic-2":
            key = _synthetic_key(2)
    # The vector's `now` is the scenario clock's fixed instant.
    import alsoasked._webhooks as webhooks

    original = webhooks._now
    webhooks._now = lambda: float(vector["now"])
    try:
        return alsoasked.verify_webhook(body, headers, key)
    finally:
        webhooks._now = original


def _synthetic_key(n: int) -> str:
    import hashlib

    return hashlib.sha384(
        f"also-asked-sdk-conformance synthetic webhook signing key {n}".encode()
    ).hexdigest()


def _build_client(
    scenario: dict[str, Any],
    clock: VirtualClock,
    transport: httpx2.BaseTransport | None,
    *,
    async_client: bool = False,
    own_http: bool = False,
) -> tuple[Any, InProcessTransport | None]:
    client_spec = scenario.get("client", {})
    key = _api_key(scenario)
    env_base = client_spec.get("env", {}).get("ALSOASKED_BASE_URL")
    options = dict(client_spec.get("options", {}))
    explicit_base = "baseUrl" in options
    raw_base_url = options.pop("baseUrl", None) or env_base
    is_construct = "construct" in scenario.get("expect", {})
    base_url = raw_base_url if is_construct else (raw_base_url or "http://127.0.0.1/v1.1")
    if isinstance(base_url, str):
        base_url = base_url.replace("$mockBaseUrl", "http://127.0.0.1/s/inprocess/v1.1")
        base_url = base_url.replace("$mockSessionUrl", "http://127.0.0.1/s/inprocess")
        base_url = base_url.replace("$closedPortBaseUrl", "http://127.0.0.1:1/v1.1")
    # Construction cases use real inference; request cases point at the in-process mock.
    if is_construct and raw_base_url is None:
        base_url = None
    elif raw_base_url == "$mockSessionUrl":
        base_url = "http://127.0.0.1/s/inprocess"
    for name in ("requestTimeout", "maxRetryWait"):
        if name in options:
            options[name] = options[name]["seconds"]
    options.pop("httpClient", None)
    if "userAgentSuffix" in options:
        options["user_agent_suffix"] = options.pop("userAgentSuffix")
    kwargs = {
        "environment": options.pop("environment", None),
        "base_url": base_url,
        "request_timeout": options.pop("requestTimeout", None),
        "max_retries": options.pop("maxRetries", 2),
        "max_retry_wait": options.pop("maxRetryWait", 60.0),
        "user_agent_suffix": options.pop("user_agent_suffix", None),
    }
    seam = client_spec.get("seams", {})
    if transport is None:
        transport = InProcessTransport(
            scenario, clock, base_path=_base_path(base_url or "http://127.0.0.1/v1.1")
        )
    cls = alsoasked.AsyncAlsoAskedClient if async_client else AlsoAskedClient
    if async_client:
        http: httpx2.AsyncClient | httpx2.Client = httpx2.AsyncClient(
            transport=cast("httpx2.AsyncBaseTransport | None", transport)
        )
    else:
        http = httpx2.Client(transport=cast("httpx2.BaseTransport | None", transport))
    construct = client_spec.get("construct")
    # A scenario with a real-time ceiling runs on the SDK's own HTTP client, which holds the total.
    injected = None if own_http else cast("Any", http)
    if construct == "fromEnv":
        previous = {
            name: os.environ.get(name) for name in ("ALSOASKED_API_KEY", "ALSOASKED_BASE_URL")
        }
        os.environ["ALSOASKED_API_KEY"] = key
        env_base_url = client_spec.get("env", {}).get("ALSOASKED_BASE_URL")
        if env_base_url:
            env_base_url = env_base_url.replace("$mockBaseUrl", "http://127.0.0.1/s/inprocess/v1.1")
            env_base_url = env_base_url.replace("$mockSessionUrl", "http://127.0.0.1/s/inprocess")
            os.environ["ALSOASKED_BASE_URL"] = env_base_url
        else:
            os.environ.pop("ALSOASKED_BASE_URL", None)
        try:
            env_kwargs = {k: v for k, v in kwargs.items() if k != "base_url"}
            if explicit_base:
                env_kwargs["base_url"] = base_url
            client = cls.from_env(http_client=injected, **env_kwargs)
        finally:
            for name, value in previous.items():
                if value is None:
                    os.environ.pop(name, None)
                else:
                    os.environ[name] = value
    else:
        client = cls(key, http_client=injected, **kwargs)
    client._transport.clock = cast("Any", clock)
    client._transport.random = _sequence(scenario.get("random", [0]))
    if isinstance(transport, InProcessTransport):
        original_build_request = http.build_request

        def build_request(*args: Any, **kwargs: Any) -> httpx2.Request:
            built = original_build_request(*args, **kwargs)
            timeout = kwargs.get("timeout")
            if timeout is not None:
                built.extensions["x-alsoasked-time-to-headers"] = getattr(timeout, "read", None)
            return built

        http.build_request = build_request  # type: ignore[method-assign]
    if async_client:

        async def virtual_sleep(seconds: float) -> None:
            clock.sleep(seconds)

        client._transport._async_sleep_seam = virtual_sleep
    keys = scenario.get("keys")
    client._transport.key_factory = KeySeam(keys)
    if "bodyInactivityLimit" in seam:
        client._transport.body_inactivity_limit = seam["bodyInactivityLimit"]["seconds"]
    return client, transport if isinstance(transport, InProcessTransport) else None


def _base_path(base_url: str) -> str:
    from urllib.parse import urlsplit

    path = urlsplit(base_url).path
    return path.removesuffix("/")


def _sequence(values: list[Any]) -> Any:
    index = 0

    def next_value() -> Any:
        nonlocal index
        value = values[min(index, len(values) - 1)]
        index += 1
        return value

    return next_value


class KeySeam:
    """The key seam: the scenario's ``keys`` in order, or real UUIDs when the scenario has none.

    Asking for more keys than the list holds fails the run (CONTRACT.md, "Seams"). The seam hands
    out a distinct stand-in key so the run continues to its own checks and reports the overuse.
    """

    def __init__(self, values: list[str] | None) -> None:
        self.values = values
        self.asked = 0

    def __call__(self) -> str:
        self.asked += 1
        if self.values is None:
            return str(uuid.uuid4())
        if self.asked > len(self.values):
            return f"overflow-key-{self.asked:04d}"
        return self.values[self.asked - 1]

    def failures(self) -> list[str]:
        """Return the failure for asking for more keys than the scenario lists."""
        if self.values is not None and self.asked > len(self.values):
            return [
                f"the SDK asked for {self.asked} keys, but the scenario lists {len(self.values)}"
            ]
        return []


def repeated_sentences(message: str) -> list[str]:
    """Return a failure for each sentence a message says twice (CONTRACT.md, "Runners")."""
    sentences = [part.strip() for part in re.split(r"(?<=[.!?])\s+", message) if part.strip()]
    return [
        f"message repeats {sentence!r}"
        for sentence in dict.fromkeys(sentences)
        if sentences.count(sentence) > 1
    ]


def distinct_key_failures(scenario: dict[str, Any], inprocess: Any) -> list[str]:
    """Return the failure for exchanges that must carry different Idempotency-Key values."""
    names = scenario.get("expect", {}).get("distinctIdempotencyKeys", [])
    if not names or inprocess is None:
        return []
    keys = [item.get("key") for item in inprocess.exchanges if item["id"] in names]
    if len(keys) != len(set(keys)):
        return [f"Idempotency-Key values of {', '.join(names)} must all differ"]
    return []


def real_time_failures(expected: dict[str, Any], seconds: float) -> list[str]:
    """Return the failure for a wire-only call that outlived ``expect.realTime.max``."""
    ceiling = expected.get("realTime", {}).get("max")
    if ceiling is not None and seconds > ceiling:
        return [f"the call took {seconds:.2f} real seconds, over the {ceiling} s ceiling"]
    return []


def key_failures(client: Any) -> list[str]:
    """Return the key seam's failures for a client built by ``_build_client``."""
    seam = client._transport.key_factory
    return seam.failures() if isinstance(seam, KeySeam) else []


def _run_construct(
    scenario: dict[str, Any],
    expected: dict[str, Any],
    clock: VirtualClock,
    transport: httpx2.BaseTransport | None,
) -> list[str]:
    """Run a construction check in process and return its failures.

    Construction never needs a socket: the socket pass runs the steps of a scenario that also
    checks construction, while this check always runs in process.
    """
    failures: list[str] = []
    try:
        client, _ = _build_client(scenario, clock, transport)
    except BaseException as error:
        if "error" not in expected:
            return [f"unexpected construction error {error}"]
        actual = _normalise_error(error)
        want = expected["error"]
        if actual.get("class") != want["class"]:
            failures.append(f"construct class {actual.get('class')} != {want['class']}")
        message = str(actual.get("message", ""))
        for text in want.get("messageContains", []):
            if _fill_placeholder(text, scenario) not in message:
                failures.append(f"construct message lacks {text!r}")
        if want.get("secretsAbsent"):
            secret = _api_key(scenario)
            forms = [str(error), repr(error)]
            try:
                forms.append(__import__("traceback").format_exception(error))
            except Exception as exc:
                failures.append(f"construct secret forms failed: {exc}")
            try:
                forms.append(repr(__import__("pickle").loads(__import__("pickle").dumps(error))))
            except Exception as exc:
                failures.append(f"pickle form failed: {exc}")
            if secret and any(secret in str(form) for form in forms):
                failures.append("API key appears in construction error")
        return failures
    if "error" in expected:
        return ["construction succeeded"]
    value = {
        "environment": None if client.environment is None else str(client.environment),
        "baseUrl": client._base_url,
        "defaults": client._defaults(),
    }
    failures = _missing(value, expected["value"], "construct")
    if expected.get("secretsAbsent"):
        secret = _api_key(scenario)
        forms = [repr(client), repr(client._transport)]
        if secret and any(secret in form for form in forms):
            failures.append("API key appears in client")
    client.close()
    return failures


def _result(failures: list[str], pass_name: str) -> dict[str, Any]:
    """Return a result entry for one scenario pass."""
    if failures:
        return {"status": "failed", "reason": "; ".join(failures[:8]), "pass": [pass_name]}
    return {"status": "passed", "pass": [pass_name]}


def run_scenario(
    scenario_id: str,
    case: str | None = None,
    *,
    socket_pass: bool = False,
    server: MockServer | None = None,
) -> dict[str, Any]:
    """Run one scenario (and case) and return its result entry."""
    scenario = load_scenario(scenario_id, case)
    clock_spec = scenario.get("clock", {})
    start = _parse_time(clock_spec.get("start", "2026-12-01T12:00:00Z"))
    clock = VirtualClock(start, float(clock_spec.get("serverOffset", 0)))
    transport: httpx2.BaseTransport | None = None
    http_client: httpx2.Client | None = None
    session_id: str | None = None
    if socket_pass:
        assert server is not None
        time_scale = 1.0 if "wire-only" in scenario["tags"] else 0.01
        created = server.create_session(scenario_id, case, time_scale=time_scale)
        session_id = created["id"]
        scenario = copy.deepcopy(scenario)
        options = scenario.setdefault("client", {}).setdefault("options", {})
        raw_base = options.get("baseUrl")
        if raw_base is None or str(raw_base).startswith("$mock"):
            options["baseUrl"] = created["baseUrl"]
        else:
            for placeholder, value in created["placeholders"].items():
                if isinstance(options.get("baseUrl"), str):
                    options["baseUrl"] = options["baseUrl"].replace(placeholder, value)
        transport = httpx2.HTTPTransport()
        http_client = httpx2.Client(transport=transport)
    expected = scenario["expect"]
    pass_name = "socket" if socket_pass else "in-process"
    if "construct" in expected and not scenario.get("steps"):
        construct_only_failures = _run_construct(scenario, expected["construct"], clock, transport)
        return _result(construct_only_failures, "in-process")
    if "construct" in expected:
        construct_failures = _run_construct(scenario, expected["construct"], clock, transport)
        if "error" in expected["construct"]:
            # A failed construction has no client to run the steps with; the construction error
            # is the whole result, on both passes.
            return _result(construct_failures, pass_name)
    else:
        construct_failures = []
    own_http = socket_pass and "realTime" in expected
    if socket_pass and http_client is not None and not own_http:
        client, inprocess = _build_client(scenario, clock, transport, async_client=False)
        client._http = http_client
        client._owns_http = False
    else:
        client, inprocess = _build_client(
            scenario, clock, transport, async_client=False, own_http=own_http
        )
    steps: dict[str, Any] = {}
    step_outcomes: dict[str, Any] = {}
    cancel_events = sorted(
        (step for step in scenario["steps"] if "cancel" in step), key=lambda item: item["at"]
    )
    started_at = clock.mono
    real_started = time.monotonic()
    cancel_index = 0
    for step in scenario["steps"]:
        if "cancel" in step:
            continue
        while cancel_index < len(cancel_events) and cancel_events[cancel_index]["at"] <= clock.mono:
            cancel_index += 1
        calls = step.get("parallel", [step])
        results: dict[str, Any] = {}
        cancelled_call = next(
            (event for event in cancel_events if event["cancel"] in {call["id"] for call in calls}),
            None,
        )
        if cancelled_call is not None:
            clock.cancel_at = cancelled_call["at"]
            for call in calls:
                results[call["id"]] = _invoke(call, client, steps)
            steps.update(results)
            step_outcomes.update(results)
            continue
        if len(calls) > 1:
            threads = []
            for call in calls:
                thread = threading.Thread(
                    target=lambda call=call, results=results: results.setdefault(
                        call["id"], _invoke(call, client, steps)
                    )
                )
                thread.start()
                threads.append(thread)
            for thread in threads:
                thread.join()
        else:
            call = calls[0]
            results[call["id"]] = _invoke(call, client, steps)
        step_outcomes.update(results)
        steps.update(results)
    elapsed = clock.mono - started_at
    failures: list[str] = list(construct_failures)
    failures.extend(key_failures(client))
    failures.extend(real_time_failures(expected, time.monotonic() - real_started))
    failures.extend(distinct_key_failures(scenario, inprocess))
    for step_id, outcome in expected.get("steps", {}).items():
        actual = steps.get(step_id)
        failures.extend(_check_outcome(step_id, actual, outcome, scenario))
    if "elapsed" in expected:
        bounds = expected["elapsed"]
        if not bounds.get("min", 0) <= elapsed <= bounds.get("max", float("inf")):
            failures.append(f"elapsed {elapsed} outside {bounds}")
    if inprocess is not None and not cancel_events:
        if inprocess.remaining:
            failures.append(f"unconsumed exchanges: {inprocess.remaining}")
        for exchange in inprocess.exchanges:
            failures.extend(exchange.get("failures", []))
        failures.extend(f"unexpected request {item}" for item in inprocess.unexpected)
    if session_id is not None:
        assert server is not None
        verdict = server.verdict(session_id)
        failures.extend(verdict.get("failures", []))
        if verdict.get("unconsumed") and not (
            cancel_events and all(event["at"] <= 0 for event in cancel_events)
        ):
            failures.append(f"unconsumed {verdict['unconsumed']}")
        unchecked = [
            item
            for item in verdict.get("unchecked", [])
            if "the reset comes before it is read" not in item
            and "(checked in process)" not in item
        ]
        if unchecked:
            failures.append(f"unchecked {unchecked}")
    client.close()
    return _result(failures, pass_name)


class _Cancelled(BaseException):
    """Marker for a scenario call cancelled on the virtual clock."""


async def _invoke_async(call: dict[str, Any], client: Any, steps: dict[str, Any]) -> Any:
    if "call" not in call:
        return None
    try:
        return await _call_async(client, call["call"], call.get("args", {}), steps)
    except BaseException as error:
        return error


def _invoke(call: dict[str, Any], client: Any, steps: dict[str, Any]) -> Any:
    if "call" not in call:
        return None
    try:
        return _call(client, call["call"], call.get("args", {}), steps)
    except BaseException as error:
        return error


def _check_outcome(
    step_id: str, actual: Any, expected: dict[str, Any], scenario: dict[str, Any]
) -> list[str]:
    failures: list[str] = []
    if "error" in expected:
        want = expected["error"]
        if not isinstance(actual, BaseException):
            return [f"{step_id}: expected error {want['class']}, got {type(actual).__name__}"]
        actual_error = _normalise_error(actual)
        if actual_error.get("class") != want["class"]:
            failures.append(f"{step_id}: error {actual_error.get('class')} != {want['class']}")
        for key, value in want.items():
            if key == "bodyExcerptLength":
                if len(actual_error.get("bodyExcerpt") or "") != value:
                    failures.append(f"{step_id}: bodyExcerpt length != {value}")
                continue
            if key in {
                "class",
                "messageContains",
                "messageNotContains",
                "present",
                "absent",
                "fields",
                "secretsAbsent",
            }:
                continue
            if key == "argument":
                expected_value = _fill_placeholder(value, scenario)
                if actual_error.get("argument") != expected_value:
                    failures.append(
                        f"{step_id}: argument {actual_error.get('argument')!r} "
                        f"!= {expected_value!r}"
                    )
                continue
            mapped = _camel(key)
            if not _match(actual_error.get(mapped), value):
                failures.append(f"{step_id}: {mapped} {actual_error.get(mapped)!r} != {value!r}")
        for present in want.get("present", []):
            if actual_error.get(_camel(present)) is None:
                failures.append(f"{step_id}: {present} missing")
        for absent in want.get("absent", []):
            if actual_error.get(_camel(absent)) is not None:
                failures.append(f"{step_id}: {absent} present")
        message = str(actual_error.get("message", ""))
        for text in want.get("messageContains", []):
            text = _fill_placeholder(text, scenario)
            if text not in message:
                failures.append(f"{step_id}: message lacks {text!r}")
        for text in want.get("messageNotContains", []):
            if _fill_placeholder(text, scenario) in message:
                failures.append(f"{step_id}: message contains {text!r}")
        failures.extend(f"{step_id}: {problem}" for problem in repeated_sentences(message))
        if want.get("secretsAbsent"):
            secret = _api_key(scenario)
            forms = [str(actual), repr(actual)]
            try:
                forms.append(__import__("traceback").format_exception(actual))
            except Exception as exc:
                failures.append(f"{step_id}: secret forms failed: {exc}")
            try:
                forms.append(repr(__import__("pickle").loads(__import__("pickle").dumps(actual))))
            except Exception:
                # Pickle support is asserted by a dedicated test; the scenario only requires
                # that any successful serialisation omits the key.
                pass
            if any(secret in str(form) for form in forms):
                failures.append(f"{step_id}: API key appears in error forms")
        for key, value in want.get("fields", {}).items():
            if not _match(actual_error.get(_camel(key)), value):
                failures.append(f"{step_id}: field {key} mismatch")
        return failures
    value = _normalise_value(actual)
    if "cancelled" in expected:
        if not isinstance(actual, _Cancelled):
            failures.append(f"{step_id}: expected cancellation, got {type(actual).__name__}")
        return failures
    if "meta" in expected:
        if not isinstance(
            actual,
            (
                alsoasked.Search,
                alsoasked.SearchSummary,
                alsoasked.Account,
                alsoasked.SearchPage,
                alsoasked.ResponseMeta,
            ),
        ):
            failures.append(f"{step_id}: value has no meta")
        else:
            meta = (
                actual
                if isinstance(actual, alsoasked.ResponseMeta)
                else getattr(actual, "meta", None)
            )
            if meta is None:
                failures.append(f"{step_id}: meta missing")
            else:
                normalised_meta = _normalise_value(meta)
                for key in expected["meta"].get("present", []):
                    if normalised_meta.get(_camel(key)) is None:
                        failures.append(f"{step_id}: meta.{key} missing")
                for meta_key in expected["meta"].get("absent", []):
                    meta_value = normalised_meta.get(_camel(meta_key))
                    if meta_key == "replayed" and meta_value is False:
                        continue
                    if meta_value is not None:
                        failures.append(f"{step_id}: meta.{meta_key} present")
                for meta_key, meta_value in expected["meta"].items():
                    if meta_key in {"present", "absent"}:
                        continue
                    if not _match(normalised_meta.get(_camel(meta_key)), meta_value):
                        failures.append(f"{step_id}: meta.{meta_key} mismatch")
    if "value" in expected:
        failures.extend(_missing(value, expected["value"], step_id))
    # The normalized value is only used for value comparisons; meta is compared above.
    return failures


def _fill_placeholder(text: str, scenario: dict[str, Any]) -> str:
    values: dict[str, Any] = {
        "arg.searchId": "search_id",
        "input.coordinates": "coordinates",
        "op.performSearch": "perform_search",
        "helper.waitForSearch": "wait_for_search",
        "input.terms": "terms",
        "input.idempotencyKey": "idempotency_key",
        "call.waitForSearch": 'wait_for_search("9J1VrsN0ku2E6xW8M5Xh3zylpfZgIcba")',
    }
    key = "00000000-0000-4000-8000-000000000001"
    for exchange in scenario.get("exchanges", []):
        required = exchange.get("request", {}).get("headers", {}).get("required", {})
        candidate = required.get("Idempotency-Key")
        if isinstance(candidate, str) and re.fullmatch(r"[0-9a-f-]{36}", candidate):
            key = candidate
            break
    for step in scenario.get("steps", []):
        candidate = step.get("args", {}).get("idempotencyKey")
        if isinstance(candidate, str):
            key = candidate
            break
    values["call.performSearchWithKey"] = f'perform_search(terms, idempotency_key="{key}")'
    return cast("str", MESSAGES.fill(text, values))


def _parse_time(value: str) -> float:
    return dt.datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()


class MockServer:
    """Start and control the conformance mock server."""

    def __init__(self) -> None:
        self.process: subprocess.Popen[bytes] | None = None
        self.port = 0
        self.tempdir = tempfile.TemporaryDirectory(prefix=f"alsoasked-mock-{os.getpid()}-")
        self.port_file = Path(self.tempdir.name) / "port"

    def start(self) -> None:
        self.port_file.unlink(missing_ok=True)
        self.process = subprocess.Popen(
            [
                sys.executable,
                str(CONFORMANCE / "mock/server.py"),
                "--port",
                "0",
                "--port-file",
                str(self.port_file),
            ],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            text = self.port_file.read_text().strip() if self.port_file.exists() else ""
            if text:
                self.port = int(text)
                return
            time.sleep(0.01)
        msg = "mock server didn't start"
        raise RuntimeError(msg)

    def stop(self) -> None:
        if self.process is not None:
            self.process.terminate()
            self.process.wait(timeout=10)
            self.process = None
        self.tempdir.cleanup()

    def _request(
        self, method: str, path: str, body: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        data = json.dumps(body).encode() if body is not None else None
        request = urllib.request.Request(
            f"http://127.0.0.1:{self.port}{path}",
            data=data,
            method=method,
            headers={"Content-Type": "application/json"},
        )
        with urllib.request.urlopen(request, timeout=10) as response:
            return cast("dict[str, Any]", json.loads(response.read()))

    def create_session(
        self, scenario_id: str, case: str | None = None, *, time_scale: float = 1.0
    ) -> dict[str, Any]:
        return self._request(
            "POST",
            "/_mock/sessions",
            {"scenario": scenario_id, "case": case, "timeScale": time_scale},
        )

    def verdict(self, session_id: str) -> dict[str, Any]:
        return self._request("GET", f"/_mock/sessions/{session_id}")


def run_async_scenario(
    scenario_id: str,
    case: str | None = None,
    *,
    socket_pass: bool = False,
    server: MockServer | None = None,
) -> dict[str, Any]:
    """Run one scenario against the asyncio client."""
    import asyncio

    async def run() -> dict[str, Any]:
        scenario = load_scenario(scenario_id, case)
        clock_spec = scenario.get("clock", {})
        start = _parse_time(clock_spec.get("start", "2026-12-01T12:00:00Z"))
        clock = VirtualClock(start, float(clock_spec.get("serverOffset", 0)))
        transport: httpx2.AsyncBaseTransport | httpx2.BaseTransport | None = None
        http_client: httpx2.AsyncClient | None = None
        session_id: str | None = None
        if socket_pass:
            assert server is not None
            time_scale = 1.0 if "wire-only" in scenario["tags"] else 0.01
            created = server.create_session(scenario_id, case, time_scale=time_scale)
            session_id = created["id"]
            options = scenario.setdefault("client", {}).setdefault("options", {})
            raw_base = options.get("baseUrl")
            if raw_base is None or str(raw_base).startswith("$mock"):
                options["baseUrl"] = created["baseUrl"]
            else:
                for placeholder, value in created["placeholders"].items():
                    if isinstance(options.get("baseUrl"), str):
                        options["baseUrl"] = options["baseUrl"].replace(placeholder, value)
            transport = httpx2.AsyncHTTPTransport()
            http_client = httpx2.AsyncClient(transport=transport)
        expected = scenario["expect"]
        if "construct" in expected and not scenario.get("steps"):
            # Construction is shared with the sync client.
            construct_only_failures = _run_construct(
                scenario,
                expected["construct"],
                clock,
                cast("httpx2.BaseTransport | None", transport),
            )
            return _result(construct_only_failures, "in-process")
        if "construct" in expected:
            construct_failures = _run_construct(
                scenario,
                expected["construct"],
                clock,
                cast("httpx2.BaseTransport | None", transport),
            )
            if "error" in expected["construct"]:
                return _result(construct_failures, "socket" if socket_pass else "in-process")
        else:
            construct_failures = []
        client, inprocess = _build_client(
            scenario,
            clock,
            cast("httpx2.BaseTransport | None", transport),
            async_client=True,
        )
        if http_client is not None:
            client._http = http_client
            client._owns_http = False
        steps: dict[str, Any] = {}
        started_at = clock.mono
        real_started = time.monotonic()
        cancel_events = sorted(
            (step for step in scenario["steps"] if "cancel" in step),
            key=lambda item: item["at"],
        )
        for step in scenario["steps"]:
            if "cancel" in step:
                continue
            calls = step.get("parallel", [step])
            cancelled = next(
                (
                    event
                    for event in cancel_events
                    if event["cancel"] in {call["id"] for call in calls}
                ),
                None,
            )
            if cancelled is not None:
                clock.cancel_at = cancelled["at"]
            for call in calls:
                steps[call["id"]] = await _invoke_async(call, client, steps)
        elapsed = clock.mono - started_at
        failures: list[str] = list(construct_failures)
        failures.extend(key_failures(client))
        failures.extend(real_time_failures(expected, time.monotonic() - real_started))
        failures.extend(distinct_key_failures(scenario, inprocess))
        for step_id, outcome in expected.get("steps", {}).items():
            actual = steps.get(step_id)
            failures.extend(_check_outcome(step_id, actual, outcome, scenario))
        if "elapsed" in expected:
            bounds = expected["elapsed"]
            if not bounds.get("min", 0) <= elapsed <= bounds.get("max", float("inf")):
                failures.append(f"elapsed {elapsed} outside {bounds}")
        if inprocess is not None and not cancel_events:
            if inprocess.remaining:
                failures.append(f"unconsumed exchanges: {inprocess.remaining}")
            for exchange in inprocess.exchanges:
                failures.extend(exchange.get("failures", []))
            failures.extend(f"unexpected request {item}" for item in inprocess.unexpected)
        if session_id is not None:
            assert server is not None
            verdict = server.verdict(session_id)
            failures.extend(verdict.get("failures", []))
            if verdict.get("unconsumed") and not (
                cancel_events and all(event["at"] <= 0 for event in cancel_events)
            ):
                failures.append(f"unconsumed {verdict['unconsumed']}")
            unchecked = [
                item
                for item in verdict.get("unchecked", [])
                if "the reset comes before it is read" not in item
                and "(checked in process)" not in item
            ]
            if unchecked:
                failures.append(f"unchecked {unchecked}")
        await client.close()
        return _result(failures, "socket" if socket_pass else "in-process")

    return asyncio.run(run())


def _runtime_requirement(requirement: str) -> bool:
    """Return whether a case's runtime requirement holds."""
    if "compression.zstd" in requirement:
        try:
            import compression.zstd  # type: ignore[import-not-found]  # noqa: F401
        except ImportError:
            return False
        return True
    if "brotli" in requirement:
        return importlib.util.find_spec("brotli") is not None
    return True
