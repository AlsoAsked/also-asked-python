"""The checks a runner makes beyond comparing outcomes."""

from __future__ import annotations

import re
from typing import Any

import alsoasked
from conformance_support.clients import KeySeam
from conformance_support.inprocess import Cancelled
from conformance_support.normalise import camel, match, missing, normalise_error, normalise_value
from conformance_support.scenarios import api_key, fill_placeholder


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


def check_outcome(
    step_id: str, actual: Any, expected: dict[str, Any], scenario: dict[str, Any]
) -> list[str]:
    failures: list[str] = []
    if "error" in expected:
        want = expected["error"]
        if not isinstance(actual, BaseException):
            return [f"{step_id}: expected error {want['class']}, got {type(actual).__name__}"]
        actual_error = normalise_error(actual)
        if actual_error.get("class") != want["class"]:
            failures.append(f"{step_id}: error {actual_error.get('class')} != {want['class']}")
        for key, value in want.items():
            if key == "bodyExcerptLength":
                if len(actual_error.get("bodyExcerpt") or "") != value:
                    failures.append(f"{step_id}: bodyExcerpt length != {value}")
                continue
            if key in {
                "class",
                "messageContains",
                "messageNotContains",
                "present",
                "absent",
                "fields",
                "secretsAbsent",
            }:
                continue
            if key == "argument":
                expected_value = fill_placeholder(value, scenario)
                if actual_error.get("argument") != expected_value:
                    failures.append(
                        f"{step_id}: argument {actual_error.get('argument')!r} "
                        f"!= {expected_value!r}"
                    )
                continue
            mapped = camel(key)
            if not match(actual_error.get(mapped), value):
                failures.append(f"{step_id}: {mapped} {actual_error.get(mapped)!r} != {value!r}")
        for present in want.get("present", []):
            if actual_error.get(camel(present)) is None:
                failures.append(f"{step_id}: {present} missing")
        for absent in want.get("absent", []):
            if actual_error.get(camel(absent)) is not None:
                failures.append(f"{step_id}: {absent} present")
        message = str(actual_error.get("message", ""))
        for text in want.get("messageContains", []):
            text = fill_placeholder(text, scenario)
            if text not in message:
                failures.append(f"{step_id}: message lacks {text!r}")
        for text in want.get("messageNotContains", []):
            if fill_placeholder(text, scenario) in message:
                failures.append(f"{step_id}: message contains {text!r}")
        failures.extend(f"{step_id}: {problem}" for problem in repeated_sentences(message))
        if want.get("secretsAbsent"):
            secret = api_key(scenario)
            forms = [str(actual), repr(actual)]
            try:
                forms.append(__import__("traceback").format_exception(actual))
            except Exception as exc:
                failures.append(f"{step_id}: secret forms failed: {exc}")
            try:
                forms.append(repr(__import__("pickle").loads(__import__("pickle").dumps(actual))))
            except Exception:
                # Pickle support is asserted by a dedicated test; the scenario only requires
                # that any successful serialisation omits the key.
                pass
            if any(secret in str(form) for form in forms):
                failures.append(f"{step_id}: API key appears in error forms")
        for key, value in want.get("fields", {}).items():
            if not match(actual_error.get(camel(key)), value):
                failures.append(f"{step_id}: field {key} mismatch")
        return failures
    value = normalise_value(actual)
    if "cancelled" in expected:
        if not isinstance(actual, Cancelled):
            failures.append(f"{step_id}: expected cancellation, got {type(actual).__name__}")
        return failures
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
