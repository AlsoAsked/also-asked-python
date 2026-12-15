"""The public model dataclasses compared with the conformance model manifest."""

from __future__ import annotations

import dataclasses
import datetime as dt
import json
import os
import re
from pathlib import Path
from typing import TypedDict, cast

import pytest

from alsoasked import (
    Account,
    Coordinates,
    FieldError,
    Query,
    RateLimit,
    ResponseMeta,
    Result,
    Search,
    SearchPage,
    SearchSummary,
    WebhookEvent,
)
from alsoasked._codec import (
    DecodeError,
    decode_account,
    decode_field_errors,
    decode_page,
    decode_search,
    decode_webhook,
)

MANIFEST = Path(__file__).resolve().parents[1] / "conformance" / "spec" / "models.json"


class ManifestField(TypedDict):
    concept: str
    missing: object


class ManifestModel(TypedDict):
    fields: list[ManifestField]


def _manifest() -> dict[str, ManifestModel]:
    if not MANIFEST.is_file():
        if os.environ.get("CI"):
            pytest.fail("the conformance submodule is empty; run git submodule update --init")
        pytest.skip("run git submodule update --init for the conformance suite")
    document = cast("dict[str, object]", json.loads(MANIFEST.read_text(encoding="utf-8")))
    return cast("dict[str, ManifestModel]", document["models"])


def _snake(concept: str) -> str:
    return re.sub(r"(?<!^)(?=[A-Z])", "_", concept).lower()


def _expected_missing(missing: object) -> object:
    if missing == "1970-01-01T00:00:00Z":
        return dt.datetime(1970, 1, 1, tzinfo=dt.UTC)
    if missing == "derived":
        return "v1"
    if isinstance(missing, list):
        return tuple(cast("list[object]", missing))
    return missing


def _empty_meta() -> ResponseMeta:
    return ResponseMeta(
        request_id=None,
        ray_id=None,
        credits=None,
        rate_limit=None,
        idempotency_key=None,
        replayed=False,
    )


def test_public_models_match_the_manifest() -> None:
    manifest = _manifest()
    models = {
        "Search": Search,
        "SearchSummary": SearchSummary,
        "SearchPage": SearchPage,
        "Query": Query,
        "Result": Result,
        "Account": Account,
        "FieldError": FieldError,
        "WebhookEvent": WebhookEvent,
        "Coordinates": Coordinates,
        "RateLimit": RateLimit,
        "ResponseMeta": ResponseMeta,
    }
    assert set(models) == set(manifest)
    for name, model in models.items():
        expected = {_snake(field["concept"]) for field in manifest[name]["fields"]}
        actual = {
            field.name
            for field in dataclasses.fields(model)
            if field.name != "meta" and not field.name.startswith("_")
        }
        assert actual == expected, name


def test_missing_fields_decode_to_the_manifest_defaults() -> None:
    manifest = _manifest()
    meta = _empty_meta()
    search_wire: dict[str, object] = {"id": "id"}
    summary_wire: dict[str, object] = {"results": [{"id": "id"}]}
    page_wire: dict[str, object] = {}
    query_wire: dict[str, object] = {"id": "id", "queries": [{}]}
    result_wire: dict[str, object] = {"id": "id", "queries": [{"results": [{}]}]}
    account_wire: dict[str, object] = {"id": "id"}
    field_error_wire: list[object] = [{}]
    defaults: dict[str, object] = {
        "Search": decode_search(search_wire),
        "SearchSummary": decode_page(summary_wire, meta=meta).results[0],
        "SearchPage": decode_page(page_wire, meta=meta),
        "Query": decode_search(query_wire).queries[0],
        "Result": decode_search(result_wire).queries[0].results[0],
        "Account": decode_account(account_wire, meta=meta),
        "FieldError": decode_field_errors(field_error_wire)[0],
        "WebhookEvent": decode_webhook(b'{"id":"id"}'),
    }
    for name, instance in defaults.items():
        for field in manifest[name]["fields"]:
            missing = field["missing"]
            if missing == "error":
                continue
            if name == "WebhookEvent" and field["concept"] == "search":
                continue
            actual = cast("object", getattr(instance, _snake(field["concept"])))
            assert actual == _expected_missing(missing), (name, field["concept"])


@pytest.mark.parametrize("wire", [{}, {"id": None}])
def test_a_missing_required_id_fails_to_decode(wire: dict[str, object]) -> None:
    with pytest.raises(DecodeError):
        _ = decode_search(wire)
    with pytest.raises(DecodeError):
        _ = decode_account(wire, meta=_empty_meta())
    with pytest.raises(DecodeError):
        _ = decode_page({"results": [wire]}, meta=_empty_meta())
