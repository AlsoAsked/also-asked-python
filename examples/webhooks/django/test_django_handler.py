"""Test the Django handler with signed bodies."""

import json
import logging
import os
import time
from typing import Any, cast

os.environ.setdefault("ALSOASKED_API_KEY", "aa-sandbox-" + "0" * 32)
os.environ.setdefault("ALSOASKED_BASE_URL", "http://127.0.0.1/v1.1")
os.environ.setdefault("ALSOASKED_WEBHOOK_SIGNING_KEY", "0" * 96)

import alsoasked
import django
import pytest
from alsoasked.testing import SAMPLE_WEBHOOK_BODY, sign_webhook_for_testing
from django.conf import settings
from django.core.exceptions import RequestDataTooBig
from django.test import RequestFactory

if not settings.configured:
    settings.configure(
        DEBUG=False,
        SECRET_KEY="test",
        ROOT_URLCONF="urls",
        ALLOWED_HOSTS=["testserver"],
        DATA_UPLOAD_MAX_MEMORY_SIZE=1024 * 1024 * 1024,
        MIDDLEWARE=[],
        INSTALLED_APPS=[],
    )
    django.setup()

import views
from views import alsoasked_webhook

KEY = "0" * 96
SEARCH_ID = "k3N8y7xBDvJMlXgY6JpzKr14jGZamoQg"
SAMPLE = cast("dict[str, object]", json.loads(SAMPLE_WEBHOOK_BODY))


def _body(environment: str) -> bytes:
    return json.dumps({**SAMPLE, "environment": environment}, separators=(",", ":")).encode()


SANDBOX_BODY = _body("sandbox")
LIVE_BODY = _body("live")
V1_BODY = json.dumps(
    {
        key: value
        for key, value in SAMPLE.items()
        if key not in {"event_id", "event_type", "environment"}
    },
    separators=(",", ":"),
).encode()


def _post(body: bytes, *, sent: bytes | None = None, timestamp: int | None = None) -> Any:
    factory = RequestFactory()
    headers = sign_webhook_for_testing(
        body, KEY, int(time.time()) if timestamp is None else timestamp
    )
    request = factory.post(
        "/webhooks/alsoasked",
        data=body if sent is None else sent,
        content_type="application/json",
        headers={
            "X-AlsoAsked-Signature": headers["x-alsoasked-signature"],
            "X-AlsoAsked-Timestamp": headers["x-alsoasked-timestamp"],
        },
    )
    return alsoasked_webhook(request)


def test_a_valid_event_is_queued(monkeypatch: pytest.MonkeyPatch) -> None:
    queued: list[str] = []

    def record(search_id: str) -> None:
        queued.append(search_id)

    monkeypatch.setattr(views, "queue_search", record)
    response = _post(SANDBOX_BODY)
    assert response.status_code == 204
    assert queued == [SEARCH_ID]


def test_other_environment_v1_and_empty_bodies_are_not_queued(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    queued: list[str] = []

    def record(search_id: str) -> None:
        queued.append(search_id)

    monkeypatch.setattr(views, "queue_search", record)

    def not_ours(_search_id: str) -> bool:
        return False

    def only_search(search_id: str) -> bool:
        return search_id == SEARCH_ID

    monkeypatch.setattr(views, "is_our_search", not_ours)
    for body in (LIVE_BODY, V1_BODY, b""):
        queued.clear()
        assert _post(body).status_code == 204
        assert queued == []
    monkeypatch.setattr(views, "is_our_search", only_search)
    queued.clear()
    assert _post(V1_BODY).status_code == 204
    assert queued == [SEARCH_ID]


def test_tampered_stale_and_malformed_events_are_logged_and_not_queued(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    queued: list[str] = []

    def record(search_id: str) -> None:
        queued.append(search_id)

    monkeypatch.setattr(views, "queue_search", record)
    for label, body, sent, timestamp, expected, warning in [
        ("tampered", SANDBOX_BODY, SANDBOX_BODY + b" ", None, 401, "failed verification"),
        ("stale", SANDBOX_BODY, SANDBOX_BODY, int(time.time()) - 301, 401, "failed verification"),
        ("malformed", b"{}", b"{}", None, 204, "unusable body"),
    ]:
        queued.clear()
        caplog.clear()
        with caplog.at_level(logging.INFO, logger=views.__name__):
            response = _post(body, sent=sent, timestamp=timestamp)
        assert response.status_code == expected, label
        assert any(warning in message for message in caplog.messages), (label, caplog.messages)
        assert queued == []


def test_a_body_over_the_framework_limit_answers_413(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    def too_big(*_args: object, **_kwargs: object) -> object:
        raise RequestDataTooBig("too big")

    monkeypatch.setattr(alsoasked, "verify_webhook", too_big)
    caplog.clear()
    with caplog.at_level(logging.INFO, logger=views.__name__):
        response = _post(SANDBOX_BODY)
    assert response.status_code == 413
    assert any("DATA_UPLOAD_MAX_MEMORY_SIZE" in message for message in caplog.messages)
