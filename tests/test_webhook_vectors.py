"""Every webhook vector of the corpus through the SDK and the central checker."""

from __future__ import annotations

import os
from typing import cast

import pytest
from conformance_support import checker, scenarios
from conformance_support.runner import run_vector
from conformance_support.scenarios import CONFORMANCE, owed_vector_names, vector_names

MANIFEST = CONFORMANCE / "scenarios" / "manifest.json"
CHECKER_VECTORS_FILE = CONFORMANCE / "scenarios" / "checker-vectors.json"
CORPUS_PRESENT = MANIFEST.is_file() and CHECKER_VECTORS_FILE.is_file()
OWED_VECTORS = owed_vector_names() if CORPUS_PRESENT else []


def _require_conformance() -> None:
    if not CORPUS_PRESENT:
        if os.environ.get("CI"):
            pytest.fail("the conformance submodule is empty; run git submodule update --init")
        pytest.skip("run git submodule update --init for the conformance suite")


@pytest.mark.parametrize(
    "name", OWED_VECTORS or [None], ids=[str(name) for name in OWED_VECTORS] or ["corpus"]
)
def test_webhook_vector(name: str | None) -> None:
    _require_conformance()
    assert name is not None
    assert run_vector(name)["status"] == "passed"


def test_the_manifest_lists_every_vector_file() -> None:
    _require_conformance()
    names = [
        str(item["name"]) for item in cast("list[dict[str, object]]", scenarios.MANIFEST["vectors"])
    ]
    assert vector_names() == sorted(names)


def test_the_central_checker_agrees_with_the_checker_vectors() -> None:
    _require_conformance()
    assert checker.module().checker_vectors.check() == []
