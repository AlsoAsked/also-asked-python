"""Load scenarios, vectors and the manifest, and the small helpers that read them."""

from __future__ import annotations

import base64
import datetime as dt
import importlib
import importlib.util
import json
import re
import sys
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

import alsoasked

ROOT = Path(__file__).resolve().parents[2]


CONFORMANCE = ROOT / "conformance"


DEFAULT_CLOCK_START = 1796126400.0


if TYPE_CHECKING:
    MANIFEST: dict[str, Any]

_manifest_cache: dict[str, Any] | None = None
_messages_cache: Any = None


def manifest() -> dict[str, Any]:
    """Return the frozen scenario manifest, loading it on first use."""
    global _manifest_cache  # noqa: PLW0603
    if _manifest_cache is None:
        _manifest_cache = cast(
            "dict[str, Any]",
            json.loads((CONFORMANCE / "scenarios/manifest.json").read_text(encoding="utf-8")),
        )
    return _manifest_cache


def __getattr__(name: str) -> Any:
    if name == "MANIFEST":
        return manifest()
    msg = f"module {__name__!r} has no attribute {name!r}"
    raise AttributeError(msg)


def _messages() -> Any:
    global _messages_cache  # noqa: PLW0603
    if _messages_cache is None:
        sys.path.insert(0, str(CONFORMANCE))
        _messages_cache = importlib.import_module("tools.messages").Messages("python")
    return _messages_cache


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
    entry = next(item for item in manifest()["scenarios"] if item["id"] == scenario_id)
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


def load_vector(name: str) -> dict[str, Any]:
    return cast(
        "dict[str, Any]",
        json.loads((CONFORMANCE / f"webhooks/vectors/{name}.json").read_text(encoding="utf-8")),
    )


def vector_signing_key(vector: dict[str, Any]) -> str:
    """Return a vector's signing key, resolving the synthetic key IDs."""
    key = vector["signingKey"]
    if isinstance(key, dict):
        key = key["key"]
        if key == "synthetic-1":
            key = synthetic_key(1)
        elif key == "synthetic-2":
            key = synthetic_key(2)
    return cast("str", key)


def vector_names() -> list[str]:
    """Return the name of every webhook vector file in the corpus."""
    return sorted(path.stem for path in (CONFORMANCE / "webhooks/vectors").glob("*.json"))


def owed_vector_names() -> list[str]:
    """Return the vectors Python reports: those the manifest doesn't limit to other languages."""
    return sorted(
        item["name"]
        for item in manifest()["vectors"]
        if "python" in item.get("onlyFor", ["python"])
    )


def scenario_secrets(scenario: dict[str, Any]) -> list[str]:
    """Return the API key and the signing key of every webhook vector the scenario's steps use."""
    secrets = [api_key(scenario)]
    stack = list(scenario.get("steps", []))
    while stack:
        step = stack.pop()
        stack.extend(step.get("parallel", []))
        name = step.get("args", {}).get("vector")
        if isinstance(name, str):
            secrets.append(vector_signing_key(load_vector(name)))
    return [secret for secret in secrets if secret.strip()]


def verify_vector(vector: dict[str, Any]) -> Any:
    body = base64.b64decode(vector["body"]["base64"])
    grouped: dict[str, list[str]] = {}
    for name, value in vector["headers"]:
        grouped.setdefault(name, []).append(value)
    headers: dict[str, Any] = {
        name: values[0] if len(values) == 1 else values for name, values in grouped.items()
    }
    key = vector_signing_key(vector)
    # The vector's `now` is the scenario clock's fixed instant.
    import alsoasked._webhooks as webhooks

    original = webhooks._now
    webhooks._now = lambda: float(vector["now"])
    try:
        return alsoasked.verify_webhook(body, headers, key)
    finally:
        webhooks._now = original


def api_key(scenario: dict[str, Any]) -> str:
    client = scenario.get("client", {})
    value = client.get("apiKey") or client.get("env", {}).get("ALSOASKED_API_KEY")
    if value == "$sandboxKey":
        return "aa-sandbox-conformance0000000000000000000000000000"
    if value == "$liveKey":
        return "aa-live-conformance0000000000000000000000000000"
    return value or ""


def reply_body(reply: dict[str, Any]) -> bytes:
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
            generated_search(int(generated.get("terms", 1)), int(generated.get("depth", 2)))
        )
    if generated["kind"] == "filler-html":
        size = int(generated["bytes"])
        return (b"<html><body>" + b"<p>Bad gateway.</p>" * (size // 19 + 1))[:size]
    return b"x" * int(generated["bytes"])


def generated_search(terms: int, depth: int) -> list[bytes]:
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


def fill_placeholder(text: str, scenario: dict[str, Any]) -> str:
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
    return cast("str", _messages().fill(text, values))


def parse_time(value: str) -> float:
    return dt.datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()


def synthetic_key(n: int) -> str:
    import hashlib

    return hashlib.sha384(
        f"also-asked-sdk-conformance synthetic webhook signing key {n}".encode()
    ).hexdigest()


def runtime_requirement(requirement: str) -> bool:
    """Return whether a case's runtime requirement holds.

    An encoding case runs when httpx2 asks for that encoding, as the scenario says: the API sends
    it only then, so a runtime that asks for an encoding the SDK can't decode fails the case.
    """
    from accept_encoding import asked_for  # the tests directory is on sys.path

    if "zstd" in requirement:
        return "zstd" in asked_for()
    if "brotli" in requirement:
        return "br" in asked_for()
    return True


def result(failures: list[str], pass_name: str) -> dict[str, Any]:
    """Return a result entry for one scenario pass."""
    if failures:
        return {"status": "failed", "reason": "; ".join(failures[:8]), "pass": [pass_name]}
    return {"status": "passed", "pass": [pass_name]}
