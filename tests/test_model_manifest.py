"""The public model dataclasses compared with the conformance model manifest."""

from __future__ import annotations

import dataclasses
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
