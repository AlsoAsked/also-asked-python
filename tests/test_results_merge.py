"""The results merge and the deadline-lane rule the conformance runner relies on."""

from __future__ import annotations

import pytest
from conformance_support import scenarios
from conformance_support.run_results import expected_results, left_out, unmet_conditions
from merge_results import merge

Document = dict[str, dict[str, dict[str, object]]]


def result(status: str, *passes: str, reason: str | None = None) -> dict[str, object]:
    document: dict[str, object] = {"status": status, "pass": list(passes)}
    if reason is not None:
        document["reason"] = reason
    return document


def test_merge_combines_pass_names_of_equal_statuses() -> None:
    document: Document = {"results": {"a": result("passed", "in-process")}}
    merge(document, {"a": result("passed", "socket"), "b": result("passed", "socket")})
    assert document["results"]["a"] == result("passed", "in-process", "socket")
    assert document["results"]["b"]["status"] == "passed"


def test_a_lane_that_does_not_report_a_scenario_leaves_the_other_lane_passing() -> None:
    document: Document = {"results": {"deadline": result("passed", "in-process")}}
    merge(document, {"other": result("passed", "in-process")})
    assert document["results"]["deadline"]["status"] == "passed"


@pytest.mark.parametrize("other", ["skipped", "not-applicable", "failed"])
def test_merge_does_not_hide_a_disagreement(other: str) -> None:
    document: Document = {"results": {"a": result("passed", "in-process")}}
    merge(document, {"a": result(other, "in-process", reason="why")})
    assert document["results"]["a"]["status"] == "failed"
    assert document["results"]["a"]["reason"]


def test_merge_keeps_the_failing_lanes_reason() -> None:
    document: Document = {"results": {"a": result("failed", "in-process", reason="boom")}}
    merge(document, {"a": result("passed", "socket")})
    assert document["results"]["a"]["reason"] == "boom"


def test_merge_keeps_the_socket_pass_a_runtime_condition_left_out() -> None:
    document: Document = {"results": {"a": result("passed", "in-process")}}
    socket: dict[str, object] = {
        "status": "passed",
        "pass": [],
        "notApplicable": {"socket": "no brotli"},
    }
    merge(document, {"a": socket})
    assert document["results"]["a"] == {
        "status": "passed",
        "pass": ["in-process"],
        "notApplicable": {"socket": "no brotli"},
    }


def test_a_runtime_condition_leaves_out_only_the_socket_pass(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    condition = "brotli is importable"

    def never(_requirement: str) -> bool:
        return False

    monkeypatch.setattr(scenarios, "runtime_requirement", never)
    entry = {"id": "x", "requires": condition}
    assert unmet_conditions("in-process", entry, None) == []
    assert unmet_conditions("socket", entry, None) == [condition]
    assert unmet_conditions("socket", {"id": "x"}, {"name": "c", "requires": condition}) == [
        condition
    ]
    assert unmet_conditions("socket", {"id": "x", "requires": "unknown"}, None) == []
    whole = left_out([condition], wire_only=True)
    assert whole["status"] == "not-applicable"
    assert whole["pass"] == []
    part = left_out([condition], wire_only=False)
    assert part["status"] == "passed"
    assert part["notApplicable"] == {"socket": f"doesn't hold on this runtime: {condition}"}


def test_the_deadline_lane_is_found_by_a_step_argument() -> None:
    steps: list[object] = [
        {"id": "s1", "call": "op.getAccount", "args": {"deadline": {"seconds": 5}}}
    ]
    assert scenarios.has_deadline_argument(steps)
    assert scenarios.has_deadline_argument(
        [{"parallel": [{"id": "s2", "args": {"terms": ["a"], "deadline": {"seconds": 1}}}]}]
    )
    assert not scenarios.has_deadline_argument(
        [{"id": "s1", "call": "op.getAccount", "args": {}, "note": "deadline"}]
    )


def test_exactly_the_deadline_scenarios_skip_the_async_lane() -> None:
    flagged = {
        key
        for key, _entry, case, scenario_id in expected_results()
        if scenarios.is_deadline_scenario(scenario_id, case["name"] if case else None)
    }
    assert flagged == {
        "faults/deadline-after-answered-attempt#429-sleep",
        "faults/deadline-after-answered-attempt#typed-500-backoff",
        "faults/deadline-on-delete-search#429-sleep",
        "faults/deadline-on-delete-search#typed-500-backoff",
        "faults/deadline-on-iterate-searches-page",
        "lifecycle/deadline-ends-429-sleep-after-ambiguous",
        "lifecycle/deadline-ends-429-sleep-before-ambiguous",
        "lifecycle/deadline-option-error-carries-key#poll-sleep",
        "lifecycle/deadline-option-error-carries-key#rate-limit-sleep",
        "lifecycle/deadline-option-error-carries-key#synchronous-post",
        "lifecycle/deadline-passed-before-first-attempt",
        "lifecycle/start-search-deadline#429-sleep",
        "lifecycle/start-search-deadline#lost-then-429",
        "lifecycle/start-search-deadline#lost-then-typed-500",
        "lifecycle/start-search-deadline#typed-500",
        "lifecycle/typed-500-deadline-cut",
        "lifecycle/wait-for-search-deadline#poll-gap",
        "lifecycle/wait-for-search-deadline#poll-retry-sleep",
        "lifecycle/wait-for-search-deadline-passed",
        "requests/deadline-below-request-timeout",
    }
