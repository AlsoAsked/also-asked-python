"""Run the frozen conformance scenarios in process and, on the newest runtime, by socket.

Outside CI the suite skips when the conformance submodule isn't initialised. In CI the
``test_conformance_corpus_is_present`` test fails when it is empty, as section 2.15 requires.
"""

from __future__ import annotations

import copy
import json
import os
from pathlib import Path
from typing import Any, cast

import pytest
from conformance_support import checker, mock_server, runner, scenarios

ROOT = Path(__file__).resolve().parents[1]
CONFORMANCE = ROOT / "conformance"
SCENARIOS = CONFORMANCE / "scenarios" / "manifest.json"


def _require_conformance() -> None:
    if not SCENARIOS.is_file():
        if os.environ.get("CI"):
            pytest.fail("the conformance submodule is empty; run git submodule update --init")
        pytest.skip("run git submodule update --init for the conformance suite")


def _scenario_entries() -> list[dict[str, Any]]:
    if not SCENARIOS.is_file():
        return []
    return cast("list[dict[str, Any]]", scenarios.MANIFEST["scenarios"])


def test_conformance_corpus_is_present() -> None:
    _require_conformance()
    manifest = scenarios.MANIFEST
    entries = cast("list[dict[str, Any]]", manifest["scenarios"])
    assert manifest["count"] == len(entries)
    assert entries
    expanded = list((CONFORMANCE / "scenarios" / "expanded").rglob("*.json"))
    assert len(expanded) == len(entries)
    for entry in entries:
        assert (CONFORMANCE / entry["file"]).is_file(), entry["id"]
    assert {entry["file"] for entry in entries} == {
        str(path.relative_to(CONFORMANCE)) for path in expanded
    }


@pytest.mark.parametrize(
    ("scenario_id", "case"),
    [
        (entry["id"], case["name"] if case else None)
        for entry in _scenario_entries()
        if "wire-only" not in entry["tags"] and "python" in entry.get("onlyFor", ["python"])
        for case in (entry["cases"] or [None])
        if not case or "python" in case.get("onlyFor", ["python"])
    ],
    ids=lambda value: str(value),
)
def test_sync_scenario_in_process(scenario_id: str, case: str | None) -> None:
    _require_conformance()
    unmet = _unmet_conditions(scenario_id, case, "in-process")
    if unmet:
        pytest.skip(_skip_reason(unmet))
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
        for entry in _scenario_entries()
        if "wire-only" not in entry["tags"] and "python" in entry.get("onlyFor", ["python"])
        for case in (entry["cases"] or [None])
        if (not case or "python" in case.get("onlyFor", ["python"]))
        and not scenarios.is_deadline_scenario(entry["id"], case["name"] if case else None)
    ],
    ids=lambda value: str(value),
)
def test_async_scenario_in_process(scenario_id: str, case: str | None) -> None:
    _require_conformance()
    unmet = _unmet_conditions(scenario_id, case, "in-process")
    if unmet:
        pytest.skip(_skip_reason(unmet))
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
        for entry in _scenario_entries()
        if "wire-only" in entry["tags"] and "python" in entry.get("onlyFor", ["python"])
        for case in (entry["cases"] or [None])
        if not case or "python" in case.get("onlyFor", ["python"])
    ],
    ids=lambda value: str(value),
)
def test_sync_wire_scenario(scenario_id: str, case: str | None) -> None:
    _require_conformance()
    unmet = _unmet_conditions(scenario_id, case, "socket")
    if unmet:
        pytest.skip(_skip_reason(unmet))
    server = mock_server.MockServer()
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
        for entry in _scenario_entries()
        if "wire-only" in entry["tags"] and "python" in entry.get("onlyFor", ["python"])
        for case in (entry["cases"] or [None])
        if not case or "python" in case.get("onlyFor", ["python"])
    ],
    ids=lambda value: str(value),
)
def test_async_wire_scenario(scenario_id: str, case: str | None) -> None:
    _require_conformance()
    unmet = _unmet_conditions(scenario_id, case, "socket")
    if unmet:
        pytest.skip(_skip_reason(unmet))
    server = mock_server.MockServer()
    server.start()
    try:
        result = runner.run_async_scenario(scenario_id, case, socket_pass=True, server=server)
    finally:
        server.stop()
    assert result["status"] == "passed", result


def _tags(scenario_id: str) -> list[str]:
    entry = next(item for item in _scenario_entries() if item["id"] == scenario_id)
    return list(entry["tags"])


def _unmet_conditions(scenario_id: str, case: str | None, mode: str) -> list[str]:
    from conformance_support.run_results import unmet_conditions

    entry = next(item for item in _scenario_entries() if item["id"] == scenario_id)
    case_entry = (
        None if case is None else next(item for item in entry["cases"] if item["name"] == case)
    )
    return unmet_conditions(mode, entry, case_entry)


def _skip_reason(unmet: list[str]) -> str:
    return "; ".join(f"doesn't hold on this runtime: {item}" for item in unmet)


def test_the_runner_records_raw_observations_for_the_central_checker() -> None:
    _require_conformance()
    observation = json.loads(json.dumps(runner.observe_scenario("operations/get-account")))
    assert observation["kind"] == "scenario"
    assert observation["pass"] == "in-process"  # noqa: S105 - the pass name, not a password
    assert observation["steps"]["s1"]["kind"] == "value"
    assert observation["requests"]
    scenario = scenarios.load_scenario("operations/get-account")
    result = checker.result_for_scenario(scenario, observation)
    assert result["status"] == "passed", result
    assert result["trace"]["requests"][0]["request"] == "GET /account"
    bad = copy.deepcopy(observation)
    bad["steps"]["s1"]["value"]["credits"] = 999
    failed = checker.result_for_scenario(scenario, bad)
    assert failed["status"] == "failed"
    assert "credits" in failed["reason"]
