"""Focused tests for the edges the conformance scenarios don't reach.

These cover the webhook verifier, v1 normalisation, error pickling and the local validation paths.
"""

from __future__ import annotations

import dataclasses
import datetime as dt
import json
import pickle
from typing import Any, cast

import pytest
from error_helpers import error_json

import alsoasked
import alsoasked._webhooks as webhooks
from alsoasked import (
    AlsoAskedClient,
    AsyncAlsoAskedClient,
    Coordinates,
    Environment,
    SearchStatus,
)
from alsoasked._codec import (
    DecodeError,
    decode_coordinates,
    decode_response_json,
    decode_search,
    decode_webhook,
    normalise_v1,
    parse_datetime,
)
from alsoasked._errors import (
    APIError,
    InvalidArgumentError,
    WebhookBodyTooLargeError,
    WebhookMalformedBodyError,
    WebhookVerificationError,
)
from alsoasked.testing import SAMPLE_WEBHOOK_BODY, sign_webhook_for_testing

KEY = "0" * 96
NOW = 1796126400


def test_parse_datetime_reads_only_rfc_3339_with_a_zone() -> None:
    fallback = dt.datetime(2020, 1, 1, tzinfo=dt.UTC)
    assert parse_datetime(None) is None
    assert parse_datetime("not a date", default=fallback) == fallback
    noon = dt.datetime(2026, 12, 1, 12, 0, tzinfo=dt.UTC)
    for value in (
        "2026-12-01T12:00:00Z",
        "2026-12-01t12:00:00z",
        "2026-12-01T12:00:00+00:00",
        "2026-12-01T17:30:00+05:30",
        "2026-12-01T07:00:00-05:00",
    ):
        assert parse_datetime(value) == noon, value
    # A fraction of any length is truncated, never rounded, to microseconds.
    assert parse_datetime("2026-12-01T12:00:00.9999999999Z") == noon.replace(microsecond=999999)
    assert parse_datetime("2026-12-01T12:00:00.5Z") == noon.replace(microsecond=500000)
    for value in (
        "2026-12-01T12:00:00",
        "2026-12-01",
        "2026-12-01 12:00:00Z",
        "Tue, 01 Dec 2026 12:00:00 GMT",
        "2026-02-30T12:00:00Z",
        "2026-12-01T24:00:00Z",
        "2026-12-01T12:00:00+24:00",
        "2026-12-01T12:00:00+05:60",
        "2026-12-01T12:00:00+99:00",
        "0001-01-01T00:00:00+01:00",
        "9999-12-31T23:59:59-01:00",
        "2026-12-01T12:00Z",
        "\uff12026-12-01T12:00:00Z",
    ):
        assert parse_datetime(value, default=fallback) == fallback, value
    assert parse_datetime(1796126400, default=fallback) == fallback
    assert parse_datetime("0001-01-01T00:00:00Z") == dt.datetime(1, 1, 1, tzinfo=dt.UTC)
    assert parse_datetime("9999-12-31T23:59:59Z") == dt.datetime(
        9999, 12, 31, 23, 59, 59, tzinfo=dt.UTC
    )
    converted = parse_datetime("2026-12-01T17:30:00+05:30")
    assert converted is not None
    assert converted.tzinfo is dt.UTC


def test_normalise_v1_rejects_bad_shapes() -> None:
    with pytest.raises(DecodeError):
        normalise_v1({"queries": "not a list"})
    with pytest.raises(DecodeError):
        normalise_v1({"queries": [1]})
    with pytest.raises(DecodeError):
        normalise_v1({"queries": [{"results": "no"}]})
    with pytest.raises(DecodeError):
        normalise_v1({"queries": [{"results": [1]}]})


def test_normalise_v1_nested_results() -> None:
    body = {
        "status": "success",
        "queries": [
            {
                "term": "x",
                "results": [
                    {"question": "parent", "results": [{"question": "child", "results": []}]}
                ],
            }
        ],
    }
    out = cast("dict[str, list[dict[str, object]]]", normalise_v1(cast("Any", body)))
    query = out["queries"][0]
    assert query["status"] == "success"
    results = cast("list[dict[str, object]]", query["results"])
    assert results[0]["position"] == [1]
    assert cast("list[dict[str, object]]", results[0]["results"])[0]["position"] == [1, 1]
    # A root that is also nested isn't listed twice.
    nested = {
        "status": "success",
        "queries": [
            {
                "term": "x",
                "results": [
                    {"question": "same", "results": []},
                    {"question": "parent", "results": [{"question": "same", "results": []}]},
                ],
            }
        ],
    }
    nested_out = cast("dict[str, list[dict[str, object]]]", normalise_v1(cast("Any", nested)))
    assert len(cast("list[object]", nested_out["queries"][0]["results"])) == 1
    empty = cast(
        "dict[str, list[object]]",
        normalise_v1(cast("Any", {"status": "success", "queries": []})),
    )
    assert empty["queries"] == []


def test_normalise_v1_unsuccessful_queries_and_partial_failure() -> None:
    no_results = normalise_v1(
        cast("Any", {"status": "no_results", "queries": [{"term": "x", "results": []}]})
    )
    assert no_results["queries"] == []
    errored = normalise_v1(
        cast("Any", {"status": "error", "queries": [{"term": "x", "results": []}]})
    )
    assert errored["queries"] == []
    without_queries = normalise_v1(cast("Any", {"status": "error", "queries": None}))
    assert without_queries["queries"] is None
    partial = cast(
        "dict[str, list[dict[str, object]]]",
        normalise_v1(
            cast(
                "Any",
                {
                    "status": "success",
                    "queries": [
                        {"term": "with", "results": [{"question": "q", "results": []}]},
                        {"term": "without", "results": []},
                    ],
                },
            )
        ),
    )
    assert len(partial["queries"]) == 2
    assert [item["term"] for item in partial["queries"]] == ["with", "without"]
    assert partial["queries"][0]["status"] == "success"
    assert partial["queries"][1]["status"] is None


def test_decode_response_json_accepts_large_json_numbers_and_wraps_malformed_json(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    wire = decode_response_json(b'{"id": "abc", "n": ' + b"9" * 5000 + b"}")
    assert isinstance(wire, dict)
    assert decode_search(wire).id == "abc"
    with pytest.raises(DecodeError):
        decode_response_json(b"{")
    status_wire = decode_response_json(b'{"status": "internal_server", "n": ' + b"9" * 5000 + b"}")
    assert isinstance(status_wire, dict)
    assert status_wire["status"] == "internal_server"

    def too_deep(*_args: object, **_kwargs: object) -> object:
        raise RecursionError("too deep")

    with monkeypatch.context() as patch:
        patch.setattr(json, "loads", too_deep)
        with pytest.raises(DecodeError):
            decode_response_json(b"[" * 2000 + b"]" * 2000)
    with pytest.raises(DecodeError):
        decode_response_json(b'{"latitude": NaN, "longitude": 0}')
    for body in (
        b'{"latitude": ' + b"9" * 400 + b', "longitude": 1}',
        b'{"latitude": ' + b"9" * 5000 + b', "longitude": 1}',
        b'{"latitude": 1e400, "longitude": 1}',
    ):
        wire = decode_response_json(body)
        assert isinstance(wire, dict)
        assert decode_coordinates(wire) is None


def test_decode_webhook_rejects_bad_bodies() -> None:
    for raw in (
        b"",
        b"not json",
        b"[]",
        b'{"event_id":"e"}',
        b'{"event_id": NaN}',
        b"[" * 2000 + b"]" * 2000,
    ):
        with pytest.raises(DecodeError):
            decode_webhook(raw)


def test_decode_webhook_rejects_an_event_id_that_is_not_a_string() -> None:
    body = json.loads(SAMPLE_WEBHOOK_BODY)
    for event_id in (12345, None, ["e"]):
        with pytest.raises(DecodeError):
            decode_webhook(json.dumps({**body, "event_id": event_id}).encode())


def test_a_wire_boolean_depth_is_unknown() -> None:
    decoded = decode_search(
        {"id": "abc", "status": "success", "queries": [], "depth": False}, meta=None
    )
    assert decoded.depth is None


def test_a_signature_joined_with_another_by_a_comma_uses_its_first_element(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(webhooks, "_now", lambda: float(NOW))
    signed = _signed(SAMPLE_WEBHOOK_BODY, NOW)
    joined = {**signed, "x-alsoasked-signature": signed["x-alsoasked-signature"] + ", " + "0" * 96}
    assert webhooks.verify_webhook(SAMPLE_WEBHOOK_BODY, joined, KEY).event_id
    wrong_first = {
        **signed,
        "x-alsoasked-signature": "0" * 96 + ", " + signed["x-alsoasked-signature"],
    }
    with pytest.raises(WebhookVerificationError):
        webhooks.verify_webhook(SAMPLE_WEBHOOK_BODY, wrong_first, KEY)


def _signed(body: bytes, timestamp: int, key: str = KEY) -> dict[str, str]:
    return sign_webhook_for_testing(body, key, timestamp)


def test_verify_webhook_all_failure_reasons(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(webhooks, "_now", lambda: float(NOW))
    body = SAMPLE_WEBHOOK_BODY
    valid = _signed(body, NOW)
    assert isinstance(webhooks.verify_webhook(body, valid, KEY), alsoasked.WebhookEvent)

    with pytest.raises(WebhookVerificationError) as caught:
        webhooks.verify_webhook(body, {}, KEY)
    assert caught.value.reason == "missing_header"

    with pytest.raises(WebhookVerificationError) as caught:
        webhooks.verify_webhook(
            body, {"X-AlsoAsked-Signature": "x", "X-AlsoAsked-Timestamp": "abc"}, KEY
        )
    assert caught.value.reason == "invalid_timestamp"

    with pytest.raises(WebhookVerificationError) as caught:
        webhooks.verify_webhook(
            body, {"X-AlsoAsked-Signature": "xyz", "X-AlsoAsked-Timestamp": "1"}, KEY
        )
    assert caught.value.reason == "invalid_signature_format"

    with pytest.raises(WebhookVerificationError) as caught:
        webhooks.verify_webhook(body, _signed(body, NOW - 301), KEY)
    assert caught.value.reason == "timestamp_outside_tolerance"

    tampered = dict(valid)
    with pytest.raises(WebhookVerificationError) as caught:
        webhooks.verify_webhook(body + b" ", tampered, KEY)
    assert caught.value.reason == "signature_mismatch"

    api_key = "aa-sandbox-not-a-signing-key"
    with pytest.raises(WebhookVerificationError) as caught:
        webhooks.verify_webhook(body, _signed(body, NOW, "another-non-hex-signing-key"), api_key)
    assert caught.value.reason == "signature_mismatch"
    assert "looks like an API key" in str(caught.value)


def test_verify_webhook_malformed_body_and_config(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(webhooks, "_now", lambda: float(NOW))
    for key in ("", "  ", " padded "):
        with pytest.raises(alsoasked.ConfigurationError):
            webhooks.verify_webhook(b"{}", {}, key)
    with pytest.raises(alsoasked.ConfigurationError):
        webhooks.verify_webhook(b"{}", {}, cast("str", cast("object", 123)))
    with pytest.raises(TypeError):
        webhooks.verify_webhook("not bytes", {}, KEY)  # type: ignore[arg-type]
    malformed = b"{}"
    with pytest.raises(WebhookMalformedBodyError):
        webhooks.verify_webhook(malformed, _signed(malformed, NOW), KEY)
    deep = b"[" * 2000 + b"]" * 2000
    with pytest.raises(WebhookMalformedBodyError):
        webhooks.verify_webhook(deep, _signed(deep, NOW), KEY)
    # A list-valued header uses its first value; names are case-insensitive.
    headers = {
        "X-ALSOASKED-SIGNATURE": [_signed(SAMPLE_WEBHOOK_BODY, NOW)["x-alsoasked-signature"], "x"],
        "X-ALSOASKED-TIMESTAMP": [_signed(SAMPLE_WEBHOOK_BODY, NOW)["x-alsoasked-timestamp"], "x"],
    }
    event = webhooks.verify_webhook(SAMPLE_WEBHOOK_BODY, headers, KEY)
    assert event.event_id == "k3N8y7xBDvJMlXgy19pzKr14jGZamoQg"
    assert event.search.queries[0].results[0].position == (1,)
    empty_list: dict[str, list[str]] = {
        "X-AlsoAsked-Signature": [],
        "X-AlsoAsked-Timestamp": [],
    }
    with pytest.raises(WebhookVerificationError) as caught:
        webhooks.verify_webhook(SAMPLE_WEBHOOK_BODY, empty_list, KEY)
    assert caught.value.reason == "missing_header"


def test_error_pickle_roundtrip_and_json() -> None:
    error = APIError(
        "boom",
        status_code=500,
        type="internal_server",
        request_ids=("req_1",),
        ray_ids=("ray_1",),
        attempts=2,
        idempotency_key="key",
        content_type="text/html",
        body_excerpt="x",
        retryable=True,
        rate_limit=alsoasked.RateLimit(
            limit=1, remaining=0, reset_at=dt.datetime(2026, 1, 1, tzinfo=dt.UTC)
        ),
    )
    restored = pickle.loads(pickle.dumps(error))  # noqa: S301
    assert isinstance(restored, APIError)
    assert restored.status_code == 500
    assert restored.request_ids == ("req_1",)
    assert restored.body_excerpt == "x"
    assert restored.rate_limit is not None
    assert "boom" in repr(restored)
    assert "boom" in error_json(restored)
    # __setstate__ tolerates None and rebuilds all classes.
    restored.__setstate__(None)
    base = alsoasked.AlsoAskedError("x")
    assert pickle.loads(pickle.dumps(base)).message == "x"  # noqa: S301
    for cls in (
        alsoasked.AuthenticationError,
        alsoasked.InsufficientPlanError,
        alsoasked.InsufficientCreditsError,
        alsoasked.BadRequestError,
        alsoasked.NotFoundError,
        alsoasked.UnknownEndpointError,
        alsoasked.IdempotencyKeyMismatchError,
        alsoasked.ServerError,
    ):
        instance = cls("x", status_code=500)
        assert pickle.loads(pickle.dumps(instance)).message == "x"  # noqa: S301


def test_webhook_error_properties() -> None:
    verification = WebhookVerificationError("signature_mismatch", "no")
    assert verification.reason == "signature_mismatch"
    too_large = WebhookBodyTooLargeError(1024)
    assert too_large.max_body_bytes == 1024
    assert "1024" in str(too_large)
    malformed = WebhookMalformedBodyError("bad")
    assert malformed.message == "bad"


def test_invalid_argument_default_message() -> None:
    error = InvalidArgumentError("terms")
    assert error.argument == "terms"
    assert "terms" in str(error)


def test_model_helper_methods() -> None:
    leaf = alsoasked.Result(
        question="leaf",
        position=(1,),
        answer_excerpt=None,
        answer_href=None,
        answer_page_title=None,
        ai_overview=False,
        ai_overview_hrefs=(),
        ai_overview_page_titles=(),
        results=(),
    )
    parent = dataclasses.replace(leaf, results=(leaf,))
    assert list(parent.results_depth_first()) == [leaf]
    query = alsoasked.Query(
        term="t", status="success", language_fallback=None, region_fallback=None, results=(parent,)
    )
    assert list(query.results_depth_first()) == [parent, leaf]
    search = alsoasked.Search(
        id="id",
        language="en",
        region="us",
        coordinates=Coordinates(latitude=1.0, longitude=2.0),
        status=SearchStatus.SUCCESS,
        deleted=False,
        depth=1,
        cached=False,
        created_at=dt.datetime(2026, 1, 1, tzinfo=dt.UTC),
        updated_at=dt.datetime(2026, 1, 1, tzinfo=dt.UTC),
        cached_at=None,
        queries=(query,),
        meta=None,
    )
    assert list(search.results_depth_first()) == [parent, leaf]
    assert search.is_complete
    assert not search.is_deleted
    unknown = dataclasses.replace(search, status="future-status")
    assert unknown.is_complete
    running = dataclasses.replace(search, status="running")
    assert not running.is_complete
    deleted = dataclasses.replace(search, deleted=True)
    assert deleted.is_deleted


def test_replacing_a_search_keeps_its_query_presence() -> None:
    search = decode_search({"id": "x", "status": "brand_new", "queries": None})
    assert not search.is_complete
    assert not dataclasses.replace(search, meta=None).is_complete


def test_client_validation_and_environment() -> None:
    with pytest.raises(alsoasked.ConfigurationError):
        AlsoAskedClient("")
    with pytest.raises(alsoasked.ConfigurationError):
        AlsoAskedClient("aa-sandbox-x y")
    with pytest.raises(alsoasked.ConfigurationError):
        AlsoAskedClient("aa-live-abc", environment=Environment.SANDBOX)
    with pytest.raises(alsoasked.ConfigurationError):
        AlsoAskedClient("unknown", environment=Environment.SANDBOX)
    with pytest.raises(alsoasked.ConfigurationError):
        AlsoAskedClient("unknown")
    with pytest.raises(alsoasked.ConfigurationError):
        AlsoAskedClient("aa-sandbox-abc", base_url="http://example.com/v1.1")
    with pytest.raises(alsoasked.ConfigurationError):
        AlsoAskedClient("aa-sandbox-abc", base_url="https://example.com")
    with pytest.raises(alsoasked.ConfigurationError):
        AlsoAskedClient("aa-sandbox-abc", request_timeout=-1)
    with pytest.raises(alsoasked.ConfigurationError):
        AlsoAskedClient("aa-sandbox-abc", request_timeout=float("inf"))
    with pytest.raises(alsoasked.ConfigurationError):
        AlsoAskedClient("aa-sandbox-abc", max_retries=-1)
    with pytest.raises(alsoasked.ConfigurationError):
        AlsoAskedClient("aa-sandbox-abc", max_retry_wait=-1)
    with pytest.raises(alsoasked.ConfigurationError):
        AlsoAskedClient("aa-sandbox-abc", user_agent_suffix="bad\n")
    with pytest.raises(alsoasked.ConfigurationError):
        AlsoAskedClient("aa-sandbox-abc", environment="staging")
    client = AlsoAskedClient("aa-sandbox-abc")
    assert client.environment is Environment.SANDBOX
    client.close()
    client.close()
    assert client._base_url == "https://sandbox.alsoaskedapi.com/v1.1"
    defaults = client._defaults()
    assert defaults["maxRetries"] == 2
    assert defaults["requestTimeout"] == {
        "synchronousPerformSearchPost": 130,
        "other": 30,
    }


def test_from_env_validation(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("ALSOASKED_API_KEY", raising=False)
    with pytest.raises(alsoasked.ConfigurationError):
        AlsoAskedClient.from_env()
    monkeypatch.setenv("ALSOASKED_API_KEY", "aa-sandbox-abc")
    monkeypatch.setenv("ALSOASKED_BASE_URL", "http://127.0.0.1/v1.1")
    client = AlsoAskedClient.from_env()
    assert client._base_url == "http://127.0.0.1/v1.1"
    client.close()


def test_local_argument_validation() -> None:
    client = AlsoAskedClient("aa-sandbox-abc")
    bad_terms: tuple[object, ...] = ([], set(), frozenset(), [1])
    for terms in bad_terms:
        with pytest.raises(alsoasked.InvalidArgumentError):
            client.perform_search(cast("list[str]", terms))
    with pytest.raises(alsoasked.InvalidArgumentError):
        client.perform_search("ok", coordinates=Coordinates(latitude=float("nan"), longitude=0))
    with pytest.raises(alsoasked.InvalidArgumentError):
        client.get_search("bad/id")
    with pytest.raises(alsoasked.InvalidArgumentError):
        client.perform_search("ok", idempotency_key="bad key")
    client.close()


@pytest.mark.anyio
async def test_async_client_validation() -> None:
    client = AsyncAlsoAskedClient("aa-sandbox-abc")
    assert client.environment is Environment.SANDBOX
    await client.close()
    await client.close()


def test_webhook_bytes_and_sequence_headers(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(webhooks, "_now", lambda: float(NOW))
    body = SAMPLE_WEBHOOK_BODY
    signed = _signed(body, NOW)
    assert isinstance(
        webhooks.verify_webhook(
            body,
            cast("Any", {k.encode(): v.encode() for k, v in signed.items()}),
            KEY,
        ),
        alsoasked.WebhookEvent,
    )
    assert isinstance(
        webhooks.verify_webhook(body, {k: [v] for k, v in signed.items()}, KEY),
        alsoasked.WebhookEvent,
    )
    assert isinstance(
        webhooks.verify_webhook(body, cast("Any", {1: "ignored", **signed}), KEY),
        alsoasked.WebhookEvent,
    )
    with pytest.raises(alsoasked.WebhookVerificationError):
        webhooks.verify_webhook(body, {"X-AlsoAsked-Timestamp": [b"1"]}, KEY)  # type: ignore[list-item]
    with pytest.raises(alsoasked.WebhookVerificationError):
        webhooks.verify_webhook(body, {"X-AlsoAsked-Timestamp": [1]}, KEY)  # type: ignore[list-item]
    with pytest.raises(alsoasked.WebhookVerificationError):
        webhooks.verify_webhook(
            body,
            cast("Any", {"X-AlsoAsked-Timestamp": 1, **signed}),
            KEY,
        )
