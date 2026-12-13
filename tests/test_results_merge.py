"""The results merge and the deadline-lane rule the conformance runner relies on."""

from __future__ import annotations

import pytest
from conformance_support import scenarios
from conformance_support.run_results import expected_results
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
        "lifecycle/deadline-ends-429-sleep-after-ambiguous",
        "lifecycle/deadline-ends-429-sleep-before-ambiguous",
        "lifecycle/deadline-option-error-carries-key#poll-sleep",
        "lifecycle/deadline-option-error-carries-key#rate-limit-sleep",
        "lifecycle/deadline-option-error-carries-key#synchronous-post",
        "lifecycle/typed-500-deadline-cut",
        "requests/deadline-below-request-timeout",
    }
