"""The runner's key seam fails an SDK that generates more keys than a scenario lists."""

from __future__ import annotations

from typing import TYPE_CHECKING, cast

from conformance_support import runner

from alsoasked._transport import Transport

if TYPE_CHECKING:
    import pytest

SCENARIO = "safety/outcome-unknown-after-ambiguous-post"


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
