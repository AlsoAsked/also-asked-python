"""Test the FastAPI handler with signed bodies."""

import json
import logging
import os
import time
from typing import Any, cast

os.environ.setdefault("ALSOASKED_API_KEY", "aa-sandbox-" + "0" * 32)
os.environ.setdefault("ALSOASKED_BASE_URL", "http://127.0.0.1/v1.1")
os.environ.setdefault("ALSOASKED_WEBHOOK_SIGNING_KEY", "0" * 96)

import fastapi_app
import pytest
from alsoasked.testing import SAMPLE_WEBHOOK_BODY, sign_webhook_for_testing
from fastapi.testclient import TestClient
from fastapi_app import app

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


def _post(client: Any, body: bytes, *, timestamp: int | None = None) -> Any:
    headers = sign_webhook_for_testing(
        body, KEY, int(time.time()) if timestamp is None else timestamp
    )
    return client.post(
        "/webhooks/alsoasked",
        content=body,
        headers={
            "Content-Type": "application/json",
            "X-AlsoAsked-Signature": headers["x-alsoasked-signature"],
            "X-AlsoAsked-Timestamp": headers["x-alsoasked-timestamp"],
        },
    )


def test_a_valid_event_is_queued(caplog: pytest.LogCaptureFixture) -> None:
    client = TestClient(app)
    with caplog.at_level(logging.INFO, logger=fastapi_app.__name__):
        response = _post(client, SANDBOX_BODY)
    assert response.status_code == 204
    assert f"Queue search {SEARCH_ID}" in caplog.messages


def test_other_environment_v1_and_empty_bodies_are_not_queued(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    client = TestClient(app)

    def not_ours(_search_id: str) -> bool:
        return False

    def only_search(search_id: str) -> bool:
        return search_id == SEARCH_ID

    monkeypatch.setattr(fastapi_app, "is_our_search", not_ours)
    for body in (LIVE_BODY, V1_BODY, b""):
        caplog.clear()
        with caplog.at_level(logging.INFO, logger=fastapi_app.__name__):
            response = _post(client, body)
        assert response.status_code == 204
        assert not any("Queue search" in message for message in caplog.messages)
    monkeypatch.setattr(fastapi_app, "is_our_search", only_search)
    caplog.clear()
    with caplog.at_level(logging.INFO, logger=fastapi_app.__name__):
        response = _post(client, V1_BODY)
    assert response.status_code == 204
    assert not any("Queue search" in message for message in caplog.messages)


def test_tampered_stale_and_malformed_events_are_logged_and_not_queued(
    caplog: pytest.LogCaptureFixture,
) -> None:
    client = TestClient(app)
    for label, body, sent, timestamp, expected, warning in [
        ("tampered", SANDBOX_BODY, SANDBOX_BODY + b" ", None, 401, "failed verification"),
        ("stale", SANDBOX_BODY, SANDBOX_BODY, int(time.time()) - 301, 401, "failed verification"),
        ("malformed", b"{}", b"{}", None, 204, "unusable body"),
    ]:
        caplog.clear()
        with caplog.at_level(logging.INFO, logger=fastapi_app.__name__):
            headers = sign_webhook_for_testing(
                body, KEY, int(time.time()) if timestamp is None else timestamp
            )
            response = client.post(
                "/webhooks/alsoasked",
                content=sent,
                headers={
                    "Content-Type": "application/json",
                    "X-AlsoAsked-Signature": headers["x-alsoasked-signature"],
                    "X-AlsoAsked-Timestamp": headers["x-alsoasked-timestamp"],
                },
            )
        assert response.status_code == expected, label
        assert any(warning in message for message in caplog.messages), (label, caplog.messages)
        assert not any("Queue search" in message for message in caplog.messages)
