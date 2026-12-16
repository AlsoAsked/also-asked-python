"""Direct unit tests for the conformance harness's matchers, checks and normalisation."""

from __future__ import annotations

import datetime as dt
import os

import pytest
from conformance_support import checks, matchers, normalise
from conformance_support.inprocess import Cancelled
from conformance_support.scenarios import CONFORMANCE

import alsoasked

SCHEMA = CONFORMANCE / "scenarios" / "schema" / "scenario.schema.json"
SCENARIO = {"client": {"apiKey": "aa-sandbox-secret-key"}}


def _require_schema() -> None:
    if not SCHEMA.is_file():
        if os.environ.get("CI"):
            pytest.fail("the conformance submodule is empty; run git submodule update --init")
        pytest.skip("run git submodule update --init for the conformance suite")


def test_matchers_cover_pass_and_fail_for_each_rule() -> None:
    assert matchers.secret_failure(["key"], ["clean"]) is None
    assert matchers.secret_failure(["key"], ["contains key"]) is not None
    assert matchers.secret_failure(["  key  "], ["xkeyy"]) is not None
    assert matchers.secret_failure([""], [""]) is None
    assert matchers.string_forms_failure(["secret"], ["clean"]) is None
    assert matchers.string_forms_failure(["secret"], ["has secret"]) is not None
    assert matchers.message_not_contains_failure(["bad"], "good") is None
    assert matchers.message_not_contains_failure(["bad"], "very bad") is not None
    assert matchers.exactly_once_failure([("A", "1")], ["A"]) is None
    assert matchers.exactly_once_failure([("A", "1"), ("a", "2")], ["A"]) is not None
    uuid = "00000000-0000-4000-8000-000000000001"
    assert matchers.uuid4_failure([("Idempotency-Key", uuid)], "Idempotency-Key") is None
    assert matchers.uuid4_failure([("Idempotency-Key", "x")], "Idempotency-Key") is not None
    assert matchers.replayed_failure({"replayed": True}, True) is None
    assert matchers.replayed_failure({"replayed": False}, True) is not None
    assert matchers.replayed_failure({"replayed": 1}, True) is not None
    assert matchers.request_ids_failure(["a", "b"], ["a", "b"]) is None
    assert matchers.request_ids_failure(["b", "a"], ["a", "b"]) is not None
    assert matchers.has_cause_failure(ValueError("x")) is None
    assert matchers.has_cause_failure(None) is not None
    assert matchers.serialised_keeps_failure({"a": 1}, ["a"]) is None
    assert matchers.serialised_keeps_failure({"a": 1}, ["b"]) is not None
    assert matchers.serialised_drops_failure({"a": 1}, ["b"]) is None
    assert matchers.serialised_drops_failure({"a": 1}, ["a"]) is not None
    assert matchers.search_inputs_omit_failure({"terms": ["x"]}, ["secret"]) is None
    assert matchers.search_inputs_omit_failure({"terms": ["secret"]}, ["secret"]) is not None
    assert matchers.match_failure({"a": 1}, {"a": 1}) is None
    assert matchers.match_failure({"a": 1}, {"a": 2}) is not None


def test_vector_failure_reports_unknown_keys_and_failures() -> None:
    assert (
        matchers.vector_failure({"actual": {"strings": []}, "expect": {"secretsAbsent": True}})
        is None
    )
    assert (
        matchers.vector_failure(
            {
                "actual": {"strings": ["key"]},
                "secrets": ["key"],
                "expect": {"secretsAbsent": True},
            }
        )
        is not None
    )
    assert "unknown expectation key" in (
        matchers.vector_failure({"actual": {}, "expect": {"nope": 1}}) or ""
    )
    success = matchers.vector_failure(
        {
            "actual": {
                "headers": [["Idempotency-Key", "00000000-0000-4000-8000-000000000001"]],
                "meta": {"replayed": True},
                "requestIds": ["r1"],
                "cause": ValueError("x"),
                "serialised": {"message": "x"},
                "searchInputs": {"terms": ["x"]},
                "value": {"ok": True},
            },
            "expect": {
                "exactlyOnce": ["Idempotency-Key"],
                "uuid4": "Idempotency-Key",
                "replayed": True,
                "requestIds": ["r1"],
                "hasCause": True,
                "serialisedKeeps": ["message"],
                "serialisedDrops": ["cause"],
                "searchInputsOmit": ["secret"],
                "match": {"ok": True},
            },
        }
    )
    assert success is None


def test_error_failures_accepts_a_matching_expectation() -> None:
    _require_schema()
    error = alsoasked.ValidationError(
        "bad input",
        status_code=422,
        request_ids=("req_1",),
        ray_ids=("ray_1",),
        ray_id="ray_1",
        attempts=2,
        idempotency_key="key",
        field_errors=(alsoasked.FieldError(field="terms", message="bad"),),
        retry_after=1.5,
    )
    want = {
        "class": "ValidationError",
        "messageContains": ["bad input"],
        "messageNotContains": ["forbidden"],
        "present": ["requestId", "rayId", "retryAfter", "attempts"],
        "absent": ["credits", "searchId"],
        "fields": {"field_errors": [{"field": "terms", "message": "bad"}]},
        "bodyExcerptLength": 0,
        "hasCause": False,
        "serialisedKeeps": ["message", "fieldErrors"],
        "serialisedDrops": ["cause"],
        "searchInputsOmit": ["secret"],
        "secretsAbsent": True,
    }
    assert checks.error_failures("s1", error, want, SCENARIO) == []


def test_error_failures_reports_each_failure_branch() -> None:
    _require_schema()
    error = alsoasked.InvalidArgumentError("terms")
    scenario = {"client": {"apiKey": "aa-sandbox-secret"}}
    assert checks.error_failures("s1", "not an error", {"class": "X"}, scenario)
    unknown = checks.error_failures(
        "s1", error, {"class": "InvalidArgumentError", "bogus": 1}, scenario
    )
    assert any("unknown expectation key" in failure for failure in unknown)
    assert checks.error_failures("s1", error, {"class": "Other"}, scenario)
    assert checks.error_failures(
        "s1", error, {"class": "InvalidArgumentError", "argument": {"pattern": "^x"}}, scenario
    )
    assert checks.error_failures(
        "s1", error, {"class": "InvalidArgumentError", "argument": "x"}, scenario
    )
    assert checks.error_failures(
        "s1", error, {"class": "InvalidArgumentError", "present": ["credits"]}, scenario
    )
    assert checks.error_failures(
        "s1", error, {"class": "InvalidArgumentError", "absent": ["message"]}, scenario
    )
    assert checks.error_failures(
        "s1", error, {"class": "InvalidArgumentError", "messageContains": ["missing"]}, scenario
    )
    assert checks.error_failures(
        "s1", error, {"class": "InvalidArgumentError", "messageNotContains": ["terms"]}, scenario
    )
    assert checks.error_failures(
        "s1", error, {"class": "InvalidArgumentError", "hasCause": True}, scenario
    )
    assert checks.error_failures(
        "s1",
        alsoasked.ConfigurationError("aa-sandbox-secret"),
        {"class": "ConfigurationError", "secretsAbsent": True},
        scenario,
    )
    repeated = alsoasked.APIError("Oops. Oops.", status_code=500)
    assert any(
        "repeats" in failure
        for failure in checks.error_failures("s1", repeated, {"class": "ApiError"}, scenario)
    )


def test_check_outcome_covers_cancellation_value_secrets_and_meta() -> None:
    _require_schema()
    assert checks.check_outcome("s1", Cancelled(), {"cancelled": True}, SCENARIO) == []
    assert checks.check_outcome("s1", 1, {"cancelled": True}, SCENARIO)
    assert checks.check_outcome("s1", {"a": 1}, {"value": {"a": 1}}, SCENARIO) == []
    assert checks.check_outcome("s1", {"a": 1}, {"value": {"a": 2}}, SCENARIO)
    assert checks.check_outcome("s1", {"a": 1}, {"bogus": True}, SCENARIO)
    assert checks.check_outcome("s1", "aa-sandbox-secret-key", {"secretsAbsent": True}, SCENARIO)
    assert checks.check_outcome("s1", {"hidden": "value"}, {"stringFormsOmit": ["hidden"]}, {})
    assert checks.check_outcome("s1", {"a": 1}, {"stringFormsOmit": ["missing"]}, {}) == []
    meta = alsoasked.ResponseMeta(
        request_id="req_1",
        ray_id=None,
        credits=5,
        rate_limit=None,
        idempotency_key=None,
        replayed=False,
    )
    account = alsoasked.Account(
        id="acct",
        name="name",
        email="email@example.test",
        plan_type="free",
        credits=1,
        plan_credits=1,
        pay_as_you_go_credits=0,
        credits_reset_at=dt.datetime(2026, 1, 1, tzinfo=dt.UTC),
        registered_at=dt.datetime(2026, 1, 1, tzinfo=dt.UTC),
        meta=meta,
    )
    expected_meta = {
        "meta": {
            "present": ["requestId"],
            "absent": ["replayed", "idempotencyKey"],
            "credits": 5,
        }
    }
    assert checks.check_outcome("s1", account, expected_meta, SCENARIO) == []
    assert checks.check_outcome("s1", account, {"meta": {"present": ["rayId"]}}, SCENARIO)
    assert checks.check_outcome("s1", account, {"meta": {"credits": 6}}, SCENARIO)
    assert checks.check_outcome("s1", {"a": 1}, {"meta": {"present": ["requestId"]}}, SCENARIO)


def test_normalise_conversions_and_error_shapes() -> None:
    assert normalise.camel("field_errors") == "fieldErrors"
    assert normalise.camel_to_snake("fieldErrors") == "field_errors"
    moment = dt.datetime(2026, 12, 1, 12, 0, 0, 123456, tzinfo=dt.UTC)
    assert normalise.rfc3339(moment) == "2026-12-01T12:00:00.123Z"
    assert normalise.rfc3339(dt.datetime(1, 1, 1, tzinfo=dt.UTC)) == "0001-01-01T00:00:00Z"
    assert (
        normalise.rfc3339(dt.datetime(9999, 12, 31, 23, 59, 59, tzinfo=dt.UTC))
        == "9999-12-31T23:59:59Z"
    )
    error = alsoasked.IdempotencyKeyMismatchError("mismatch", status_code=422)
    dumped = normalise.normalise_error(error)
    assert dumped["class"] == "IdempotencyKeyMismatchError"
    assert dumped["fieldErrors"] == []
    assert normalise.match({"a": 1, "b": None}, {"a": "$any", "b": "$absent"})
    assert not normalise.match({"a": True}, {"a": 1})
    assert normalise.missing({"a": {}}, {"a": {"b": "$absent"}}) == []
