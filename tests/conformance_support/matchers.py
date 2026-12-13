"""The checks a scenario's expectations share with ``scenarios/checker-vectors.json``.

Each function takes observed strings or values and returns why they fail an expectation, or
``None``. The runner calls them on what a call produced, and ``tests/test_webhook_vectors.py`` feeds
them the corpus's vectors, so a gap in one is a gap in the other.
"""

from __future__ import annotations

import json
import re
from typing import Any

from conformance_support.normalise import missing

UUID4 = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$")
VECTOR_KEYS = {
    "secretsAbsent",
    "stringFormsOmit",
    "messageNotContains",
    "exactlyOnce",
    "uuid4",
    "replayed",
    "requestIds",
    "hasCause",
    "serialisedKeeps",
    "serialisedDrops",
    "searchInputsOmit",
    "match",
}


def secret_failure(secrets: list[str], strings: list[str]) -> str | None:
    """Return the failure for a secret, raw or trimmed, in any of the strings."""
    for secret in secrets:
        for form in {secret, secret.strip()}:
            if form and any(form in text for text in strings):
                return "a secret appears in a message or string form"
    return None


def string_forms_failure(omitted: list[str], strings: list[str]) -> str | None:
    """Return the failure for an omitted value that a string form shows."""
    for text in omitted:
        if text and any(text in form for form in strings):
            return f"a string form shows {text!r}"
    return None


def message_not_contains_failure(forbidden: list[str], message: str) -> str | None:
    """Return the failure for forbidden text in the message."""
    for text in forbidden:
        if text in message:
            return f"the message contains {text!r}"
    return None


def exactly_once_failure(
    headers: list[list[str]] | list[tuple[str, str]], names: list[str]
) -> str | None:
    """Return the failure for a header that was sent other than once."""
    for name in names:
        sent = [pair for pair in headers if pair[0].lower() == name.lower()]
        if len(sent) != 1:
            return f"{name} is sent {len(sent)} times"
    return None


def uuid4_failure(headers: list[list[str]] | list[tuple[str, str]], name: str) -> str | None:
    """Return the failure for a header that isn't exactly one version 4 UUID."""
    values = [pair[1] for pair in headers if pair[0].lower() == name.lower()]
    if len(values) != 1 or not UUID4.fullmatch(values[0]):
        return f"{name} isn't one version 4 UUID"
    return None


def replayed_failure(meta: dict[str, Any], wanted: bool) -> str | None:
    """Return the failure for a ``replayed`` that isn't exactly the wanted boolean."""
    return None if meta.get("replayed") is wanted else "meta.replayed differs"


def request_ids_failure(actual: list[str] | None, wanted: list[str]) -> str | None:
    """Return the failure for request IDs that differ or are in another order."""
    return None if actual == wanted else "requestIds differ, or are in another order"


def has_cause_failure(cause: object) -> str | None:
    """Return the failure for an error that dropped its cause."""
    return "the error dropped its cause" if cause is None else None


def serialised_keeps_failure(serialised: dict[str, Any], names: list[str]) -> str | None:
    """Return the failure for fields a serialised error lost."""
    lost = [name for name in names if name not in serialised]
    return f"the serialised error lost {lost}" if lost else None


def serialised_drops_failure(serialised: dict[str, Any], names: list[str]) -> str | None:
    """Return the failure for fields a serialised error still holds."""
    kept = [name for name in names if name in serialised]
    return f"the serialised error still holds {kept}" if kept else None


def search_inputs_omit_failure(search_inputs: dict[str, Any], omitted: list[str]) -> str | None:
    """Return the failure for a value that ``searchInputs`` must omit."""
    text = json.dumps(search_inputs)
    if any(item in text for item in omitted):
        return "searchInputs holds a value it must omit"
    return None


def match_failure(value: Any, expected: Any) -> str | None:
    """Return the failure for a dump the runner's own matcher doesn't match to the expectation."""
    problems = missing(value, expected, "value")
    return problems[0] if problems else None


def vector_failure(vector: dict[str, Any]) -> str | None:
    """Return why a checker vector's observed value fails its expectation, or ``None``."""
    actual = vector["actual"]
    strings: list[str] = actual.get("strings", [])
    for key, wanted in vector["expect"].items():
        problem: str | None
        if key not in VECTOR_KEYS:
            return f"unknown expectation key {key!r}"
        if key == "secretsAbsent":
            problem = secret_failure(vector.get("secrets", []), strings) if wanted else None
        elif key == "stringFormsOmit":
            problem = string_forms_failure(wanted, strings)
        elif key == "messageNotContains":
            problem = message_not_contains_failure(wanted, actual.get("message", ""))
        elif key == "exactlyOnce":
            problem = exactly_once_failure(actual.get("headers", []), wanted)
        elif key == "uuid4":
            problem = uuid4_failure(actual.get("headers", []), wanted)
        elif key == "replayed":
            problem = replayed_failure(actual.get("meta", {}), wanted)
        elif key == "requestIds":
            problem = request_ids_failure(actual.get("requestIds"), wanted)
        elif key == "hasCause":
            problem = has_cause_failure(actual.get("cause")) if wanted else None
        elif key == "serialisedKeeps":
            problem = serialised_keeps_failure(actual.get("serialised", {}), wanted)
        elif key == "serialisedDrops":
            problem = serialised_drops_failure(actual.get("serialised", {}), wanted)
        elif key == "match":
            problem = match_failure(actual.get("value"), wanted)
        else:
            problem = search_inputs_omit_failure(actual.get("searchInputs", {}), wanted)
        if problem:
            return problem
    return None
