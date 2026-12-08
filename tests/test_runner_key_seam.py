"""The runner's key seam fails an SDK that generates more keys than a scenario lists."""

from __future__ import annotations

from typing import TYPE_CHECKING, cast

from conformance_support import checks, runner

from alsoasked._transport import Transport

if TYPE_CHECKING:
    import pytest

SCENARIO = "safety/outcome-unknown-after-ambiguous-post"


def test_a_key_that_changes_between_attempts_fails_the_in_process_pass(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    original = Transport._headers
    sent: list[str] = []

    def changing(
        self: Transport, *, post: bool, idempotency_key: str | None = None
    ) -> dict[str, str]:
        headers = original(self, post=post, idempotency_key=idempotency_key)
        if post and idempotency_key is not None:
            sent.append(idempotency_key)
            headers["Idempotency-Key"] = f"{idempotency_key[:-2]}{len(sent):02d}"
        return headers

    monkeypatch.setattr(Transport, "_headers", changing)
    for scenario in ("faults/reset-after-write-replay", "idempotency/first-request-never-arrived"):
        for result in (runner.run_scenario(scenario), runner.run_async_scenario(scenario)):
            assert result["status"] == "failed", scenario
            assert "Idempotency-Key" in cast("str", result["reason"]), scenario


def test_a_message_that_says_a_sentence_twice_fails() -> None:
    assert checks.repeated_sentences("Rate limited. Retry after 5 seconds. Retry after 5 seconds.")
    assert not checks.repeated_sentences("Rate limited. Retry after 5 seconds. (req_1)")


def test_a_scenario_with_distinct_keys_fails_when_two_attempts_share_one() -> None:
    class Fake:
        def __init__(self, keys: list[str]) -> None:
            self.exchanges: list[dict[str, str]] = [
                {"id": f"x{index}", "key": key} for index, key in enumerate(keys, start=1)
            ]

    scenario = {"expect": {"distinctIdempotencyKeys": ["x1", "x2"]}}
    assert checks.distinct_key_failures(scenario, Fake(["a", "a"]))
    assert not checks.distinct_key_failures(scenario, Fake(["a", "b"]))


def test_a_scenario_with_listed_keys_passes_when_the_sdk_asks_for_one() -> None:
    assert runner.run_scenario(SCENARIO)["status"] == "passed"
    assert runner.run_async_scenario(SCENARIO)["status"] == "passed"


def test_an_sdk_that_generates_a_key_per_attempt_fails_the_run(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    original = Transport.new_idempotency_key

    def per_attempt(self: Transport) -> str:
        _ = original(self)
        return original(self)

    monkeypatch.setattr(Transport, "new_idempotency_key", per_attempt)
    for result in (runner.run_scenario(SCENARIO), runner.run_async_scenario(SCENARIO)):
        assert result["status"] == "failed"
        assert "asked for 2 keys, but the scenario lists 1" in cast("str", result["reason"])
