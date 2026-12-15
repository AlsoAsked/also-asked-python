"""The checks a runner makes beyond comparing outcomes."""

from __future__ import annotations

import json
import pickle
import re
import traceback
from typing import Any, cast

import alsoasked
from conformance_support.clients import KeySeam
from conformance_support.inprocess import Cancelled
from conformance_support.matchers import (
    has_cause_failure,
    message_not_contains_failure,
    search_inputs_omit_failure,
    secret_failure,
    serialised_drops_failure,
    serialised_keeps_failure,
    string_forms_failure,
)
from conformance_support.normalise import camel, match, missing, normalise_error, normalise_value
from conformance_support.scenarios import CONFORMANCE, fill_placeholder, scenario_secrets

_schema_cache: dict[str, Any] | None = None


def _schema() -> dict[str, Any]:
    global _schema_cache  # noqa: PLW0603
    if _schema_cache is None:
        _schema_cache = cast(
            "dict[str, Any]",
            json.loads(
                (CONFORMANCE / "scenarios" / "schema" / "scenario.schema.json").read_text(
                    encoding="utf-8"
                )
            ),
        )
    return _schema_cache


def repeated_sentences(message: str) -> list[str]:
    """Return a failure for each sentence a message says twice (CONTRACT.md, "Runners")."""
    sentences = [part.strip() for part in re.split(r"(?<=[.!?])\s+", message) if part.strip()]
    return [
        f"message repeats {sentence!r}"
        for sentence in dict.fromkeys(sentences)
        if sentences.count(sentence) > 1
    ]


def distinct_key_failures(scenario: dict[str, Any], inprocess: Any) -> list[str]:
    """Return the failure for exchanges that must carry different Idempotency-Key values."""
    names = scenario.get("expect", {}).get("distinctIdempotencyKeys", [])
    if not names or inprocess is None:
        return []
    keys = [item.get("key") for item in inprocess.exchanges if item["id"] in names]
    if len(keys) != len(set(keys)):
        return [f"Idempotency-Key values of {', '.join(names)} must all differ"]
    return []


def real_time_failures(expected: dict[str, Any], seconds: float) -> list[str]:
    """Return the failure for a wire-only call that outlived ``expect.realTime.max``."""
    ceiling = expected.get("realTime", {}).get("max")
    if ceiling is not None and seconds > ceiling:
        return [f"the call took {seconds:.2f} real seconds, over the {ceiling} s ceiling"]
    return []


def key_failures(client: Any) -> list[str]:
    """Return the key seam's failures for a client built by ``build_client``."""
    seam = client._transport.key_factory
    return seam.failures() if isinstance(seam, KeySeam) else []


def _json_form(value: object) -> list[str]:
    """Return the JSON text of a value, or the failure text if it can't be serialised."""
    try:
        return [json.dumps(value, default=str)]
    except Exception as error:
        return [f"json failed: {error!r}"]


def _local_forms(value: object, seen: set[int]) -> list[str]:
    """Return the string, debug, vars and JSON forms of one value."""
    forms = [str(value), repr(value)]
    try:
        attributes = vars(value)
    except TypeError:
        attributes = None
    if attributes is not None:
        forms.append(repr(attributes))
        forms.extend(_json_form(attributes))
    forms.extend(_json_form(value))
    if isinstance(value, BaseException):
        forms.append("".join(traceback.format_exception(value)))
        forms.append(repr(value.args))
        forms.extend(_json_form(value.args))
        for linked in (value.__cause__, value.__context__):
            if linked is not None:
                forms.extend(_string_forms(linked, seen))
    return forms


def _string_forms(value: object, seen: set[int]) -> list[str]:
    """Return every form of a value, including its raw pickle bytes and restored state."""
    identity = id(value)
    if identity in seen:
        return []
    seen.add(identity)
    forms = _local_forms(value, seen)
    try:
        serialised = pickle.dumps(value)
    except Exception as error:
        forms.append(f"pickle failed: {error!r}")
    else:
        forms.append(serialised.decode("utf-8", errors="replace"))
        forms.append(serialised.decode("latin-1"))
        try:
            restored = pickle.loads(serialised)  # noqa: S301 - the runner's own value
        except Exception as error:
            forms.append(f"unpickle failed: {error!r}")
        else:
            restored_identity = id(restored)
            if restored_identity not in seen:
                seen.add(restored_identity)
                forms.extend(_local_forms(restored, seen))
    return forms


def string_forms(value: object) -> list[str]:
    """Return every string form of a value or an error that a secret must stay out of."""
    return _string_forms(value, set())


def display_forms(value: object) -> list[str]:
    """Return the string, debug and repr forms a ``stringFormsOmit`` expectation checks."""
    forms = [str(value), repr(value)]
    if isinstance(value, BaseException):
        forms.append("".join(traceback.format_exception(value)))
    return forms


def serialised_form(error: BaseException) -> dict[str, Any]:
    """Return the error's ``pickle`` round trip by concept name, without null fields.

    ``cause`` is the restored error's ``__cause__`` (the ``errorField.cause`` row).
    """
    restored = pickle.loads(pickle.dumps(error))  # noqa: S301 - the runner's own error
    fields = normalise_error(restored)
    fields["cause"] = restored.__cause__
    return {name: value for name, value in fields.items() if value is not None}


def error_failures(
    prefix: str, actual: object, want: dict[str, Any], scenario: dict[str, Any]
) -> list[str]:
    """Compare an error with an error expectation; each failure opens with the key it failed."""
    if not isinstance(actual, BaseException):
        return [f"{prefix}: expected error {want['class']}, got {type(actual).__name__}"]
    error_keys = frozenset(_schema()["$defs"]["errorExpectation"]["properties"])
    failures = [
        f"{prefix}: unknown expectation key {key!r}" for key in want if key not in error_keys
    ]
    error = normalise_error(actual)
    if error.get("class") != want["class"]:
        failures.append(f"{prefix}: error {error.get('class')} != {want['class']}")
    for key, value in want.items():
        if key == "bodyExcerptLength":
            length = len(error.get("bodyExcerpt") or "")
            if length != value:
                failures.append(f"{prefix}: bodyExcerptLength {length} != {value}")
        elif key == "argument" and isinstance(value, dict):
            argument = error.get("argument")
            if not isinstance(argument, str) or re.search(value["pattern"], argument) is None:
                failures.append(f"{prefix}: argument {argument!r} !~ {value['pattern']!r}")
        elif key == "argument":
            expected_value = fill_placeholder(value, scenario)
            if error.get("argument") != expected_value:
                failures.append(
                    f"{prefix}: argument {error.get('argument')!r} != {expected_value!r}"
                )
        elif key == "fields":
            for name, field in value.items():
                if not match(error.get(camel(name)), field):
                    failures.append(f"{prefix}: fields.{name} mismatch")
        elif key == "present":
            failures.extend(
                f"{prefix}: present {name} is missing"
                for name in value
                if error.get(camel(name)) is None
            )
        elif key == "absent":
            failures.extend(
                f"{prefix}: absent {name} is set"
                for name in value
                if error.get(camel(name)) is not None
            )
        elif key == "hasCause":
            problem = has_cause_failure(actual.__cause__) if value else None
            if problem:
                failures.append(f"{prefix}: hasCause: {problem}")
        elif key in {"serialisedKeeps", "serialisedDrops"}:
            check = (
                serialised_keeps_failure if key == "serialisedKeeps" else serialised_drops_failure
            )
            problem = check(serialised_form(actual), value)
            if problem:
                failures.append(f"{prefix}: {key}: {problem}")
        elif key == "searchInputsOmit":
            problem = search_inputs_omit_failure(error.get("searchInputs") or {}, value)
            if problem:
                failures.append(f"{prefix}: searchInputsOmit: {problem}")
        elif key not in {"class", "messageContains", "messageNotContains", "secretsAbsent"}:
            mapped = camel(key)
            if not match(error.get(mapped), value):
                failures.append(f"{prefix}: {mapped} {error.get(mapped)!r} != {value!r}")
    message = str(error.get("message", ""))
    failures.extend(
        f"{prefix}: message lacks {text!r}"
        for text in (fill_placeholder(item, scenario) for item in want.get("messageContains", []))
        if text not in message
    )
    forbidden = [fill_placeholder(item, scenario) for item in want.get("messageNotContains", [])]
    problem = message_not_contains_failure(forbidden, message)
    if problem:
        failures.append(f"{prefix}: message {problem.removeprefix('the message ')}")
    failures.extend(f"{prefix}: {problem}" for problem in repeated_sentences(message))
    if want.get("secretsAbsent"):
        problem = secret_failure(scenario_secrets(scenario), string_forms(actual))
        if problem:
            failures.append(f"{prefix}: secretsAbsent: {problem}")
    return failures


def check_outcome(
    step_id: str, actual: Any, expected: dict[str, Any], scenario: dict[str, Any]
) -> list[str]:
    outcome_keys = frozenset(_schema()["$defs"]["outcome"]["properties"])
    failures = [
        f"{step_id}: unknown expectation key {key!r}" for key in expected if key not in outcome_keys
    ]
    if "error" in expected:
        return failures + error_failures(step_id, actual, expected["error"], scenario)
    value = normalise_value(actual)
    if "cancelled" in expected:
        if not isinstance(actual, Cancelled):
            failures.append(f"{step_id}: expected cancellation, got {type(actual).__name__}")
        return failures
    if expected.get("secretsAbsent"):
        problem = secret_failure(scenario_secrets(scenario), string_forms(actual))
        if problem:
            failures.append(f"{step_id}: secretsAbsent: {problem}")
    if "stringFormsOmit" in expected:
        omitted = [
            str(value[name])
            for name in expected["stringFormsOmit"]
            if isinstance(value, dict) and value.get(name) is not None
        ]
        problem = string_forms_failure(omitted, display_forms(actual))
        if problem:
            failures.append(f"{step_id}: stringFormsOmit: {problem}")
    if "meta" in expected:
        if not isinstance(
            actual,
            (
                alsoasked.Search,
                alsoasked.SearchSummary,
                alsoasked.Account,
                alsoasked.SearchPage,
                alsoasked.ResponseMeta,
            ),
        ):
            failures.append(f"{step_id}: value has no meta")
        else:
            meta = (
                actual
                if isinstance(actual, alsoasked.ResponseMeta)
                else getattr(actual, "meta", None)
            )
            if meta is None:
                failures.append(f"{step_id}: meta missing")
            else:
                normalised_meta = normalise_value(meta)
                for key in expected["meta"].get("present", []):
                    if normalised_meta.get(camel(key)) is None:
                        failures.append(f"{step_id}: meta.{key} missing")
                for meta_key in expected["meta"].get("absent", []):
                    meta_value = normalised_meta.get(camel(meta_key))
                    if meta_key == "replayed" and meta_value is False:
                        continue
                    if meta_value is not None:
                        failures.append(f"{step_id}: meta.{meta_key} present")
                for meta_key, meta_value in expected["meta"].items():
                    if meta_key in {"present", "absent"}:
                        continue
                    if not match(normalised_meta.get(camel(meta_key)), meta_value):
                        failures.append(f"{step_id}: meta.{meta_key} mismatch")
    if "value" in expected:
        failures.extend(missing(value, expected["value"], step_id))
    # The normalized value is only used for value comparisons; meta is compared above.
    return failures
