"""Run the frozen conformance scenarios in process and, on the newest runtime, by socket.

Outside CI the suite skips when the conformance submodule isn't initialised. In CI the
``test_conformance_corpus_is_present`` test fails when it is empty, as section 2.15 requires.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest
from conformance_support import runner

ROOT = Path(__file__).resolve().parents[1]
CONFORMANCE = ROOT / "conformance"
SCENARIOS = CONFORMANCE / "scenarios" / "manifest.json"


def _require_conformance() -> None:
    if not SCENARIOS.is_file():
        if os.environ.get("CI"):
            pytest.fail("the conformance submodule is empty; run git submodule update --init")
        pytest.skip("run git submodule update --init for the conformance suite")


def test_conformance_corpus_is_present() -> None:
    _require_conformance()
    assert runner.MANIFEST["count"] >= 200


@pytest.mark.parametrize(
    ("scenario_id", "case"),
    [
        (entry["id"], case["name"] if case else None)
        for entry in runner.MANIFEST["scenarios"]
        if "wire-only" not in entry["tags"]
        and "local" not in entry["tags"]
        and "python" in entry.get("onlyFor", ["python"])
        for case in (entry["cases"] or [None])
        if not case or "python" in case.get("onlyFor", ["python"])
    ],
    ids=lambda value: str(value),
)
def test_sync_scenario_in_process(scenario_id: str, case: str | None) -> None:
    _require_conformance()
    result = runner.run_scenario(scenario_id, case)
    if "negative-control" in _tags(scenario_id):
        assert result["status"] == "failed", result
        assert result.get("reason")
        return
    assert result["status"] == "passed", result


@pytest.mark.parametrize(
    ("scenario_id", "case"),
    [
        (entry["id"], case["name"] if case else None)
        for entry in runner.MANIFEST["scenarios"]
        if "wire-only" not in entry["tags"]
        and "local" not in entry["tags"]
        and "python" in entry.get("onlyFor", ["python"])
        for case in (entry["cases"] or [None])
        if not case or "python" in case.get("onlyFor", ["python"])
    ],
    ids=lambda value: str(value),
)
def test_async_scenario_in_process(scenario_id: str, case: str | None) -> None:
    _require_conformance()
    if _is_deadline_only(scenario_id, case):
        pytest.skip("async Python has no deadline option; native cancellation covers it")
    result = runner.run_async_scenario(scenario_id, case)
    if "negative-control" in _tags(scenario_id):
        assert result["status"] == "failed", result
        assert result.get("reason")
        return
    assert result["status"] == "passed", result


@pytest.mark.parametrize(
    ("scenario_id", "case"),
    [
        (entry["id"], case["name"] if case else None)
        for entry in runner.MANIFEST["scenarios"]
        if "wire-only" in entry["tags"] and "python" in entry.get("onlyFor", ["python"])
        for case in (entry["cases"] or [None])
        if not case or "python" in case.get("onlyFor", ["python"])
    ],
    ids=lambda value: str(value),
)
def test_sync_wire_scenario(scenario_id: str, case: str | None) -> None:
    _require_conformance()
    if _runtime_requirement(case) is False:
        pytest.skip(_requirement_reason(scenario_id, case))
    server = runner.MockServer()
    server.start()
    try:
        result = runner.run_scenario(scenario_id, case, socket_pass=True, server=server)
    finally:
        server.stop()
    assert result["status"] == "passed", result


@pytest.mark.parametrize(
    ("scenario_id", "case"),
    [
        (entry["id"], case["name"] if case else None)
        for entry in runner.MANIFEST["scenarios"]
        if "wire-only" in entry["tags"] and "python" in entry.get("onlyFor", ["python"])
        for case in (entry["cases"] or [None])
        if not case or "python" in case.get("onlyFor", ["python"])
    ],
    ids=lambda value: str(value),
)
def test_async_wire_scenario(scenario_id: str, case: str | None) -> None:
    _require_conformance()
    if _runtime_requirement(case) is False:
        pytest.skip(_requirement_reason(scenario_id, case))
    server = runner.MockServer()
    server.start()
    try:
        result = runner.run_async_scenario(scenario_id, case, socket_pass=True, server=server)
    finally:
        server.stop()
    assert result["status"] == "passed", result


def _tags(scenario_id: str) -> list[str]:
    entry = next(item for item in runner.MANIFEST["scenarios"] if item["id"] == scenario_id)
    return list(entry["tags"])


def _is_deadline_only(scenario_id: str, case: str | None) -> bool:
    entry = next(item for item in runner.MANIFEST["scenarios"] if item["id"] == scenario_id)
    if entry["id"].startswith(("lifecycle/deadline", "requests/deadline")):
        return True
    if case is None:
        return False
    case_entry = next(item for item in entry["cases"] if item["name"] == case)
    return "deadline" in str(case_entry)


def _runtime_requirement(case: str | None) -> bool | None:
    if case is None:
        return None
    for entry in runner.MANIFEST["scenarios"]:
        for candidate in entry["cases"]:
            if candidate["name"] == case and "requires" in candidate:
                return runner._runtime_requirement(candidate["requires"])
    return None


def _requirement_reason(scenario_id: str, case: str | None) -> str:
    entry = next(item for item in runner.MANIFEST["scenarios"] if item["id"] == scenario_id)
    if case is None:
        return "runtime requirement not met"
    case_entry = next(item for item in entry["cases"] if item["name"] == case)
    return f"{case_entry.get('requires', 'runtime requirement')} is not available on this runtime"
