"""Every webhook vector of the corpus and the checker vectors, through the SDK and the matchers."""

from __future__ import annotations

import json
from typing import cast

import pytest
from conformance_support import scenarios
from conformance_support.matchers import vector_failure
from conformance_support.normalise import match, missing
from conformance_support.runner import run_vector
from conformance_support.scenarios import CONFORMANCE, owed_vector_names, vector_names

CHECKER_VECTORS = cast(
    "list[dict[str, object]]",
    json.loads((CONFORMANCE / "scenarios" / "checker-vectors.json").read_text(encoding="utf-8"))[
        "vectors"
    ],
)


@pytest.mark.parametrize("name", owed_vector_names())
def test_webhook_vector(name: str) -> None:
    assert run_vector(name)["status"] == "passed"


def test_the_manifest_lists_every_vector_file() -> None:
    names = [
        str(item["name"]) for item in cast("list[dict[str, object]]", scenarios.MANIFEST["vectors"])
    ]
    assert vector_names() == sorted(names)


@pytest.mark.parametrize(
    "vector", CHECKER_VECTORS, ids=[str(item["id"]) for item in CHECKER_VECTORS]
)
def test_checker_vector(vector: dict[str, object]) -> None:
    assert (vector_failure(vector) is not None) is vector["mustFail"]


def test_absent_matches_a_missing_or_null_key_at_every_level() -> None:
    assert match({}, {"language": "$absent"})
    assert match({"language": None}, {"language": "$absent"})
    assert not match({"language": "en"}, {"language": "$absent"})
    nested = {"searchInputs": {"terms": ["a"], "options": {"region": "$absent"}}}
    assert match({"searchInputs": {"terms": ["a"], "options": {}}}, nested)
    assert match({"searchInputs": {"terms": ["a"], "options": {"region": None}}}, nested)
    assert not match({"searchInputs": {"terms": ["a"], "options": {"region": "gb"}}}, nested)
    assert match([{"a": 1}], [{"a": 1, "b": "$absent"}])
    assert missing({"a": {}}, {"a": {"b": "$absent"}}) == []
    assert missing({"a": {"b": 1}}, {"a": {"b": "$absent"}}) != []
    assert missing({}, {"a": 1}) == ["value.a missing"]
