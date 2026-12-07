"""Test the FastAPI handler with signed bodies (plan section 2.17)."""

import os
import time

os.environ.setdefault("ALSOASKED_API_KEY", "aa-sandbox-" + "0" * 32)
os.environ.setdefault("ALSOASKED_BASE_URL", "http://127.0.0.1/v1.1")
os.environ.setdefault("ALSOASKED_WEBHOOK_SIGNING_KEY", "0" * 96)

from alsoasked.testing import SAMPLE_WEBHOOK_BODY, sign_webhook_for_testing
from fastapi.testclient import TestClient
from fastapi_app import app

KEY = "0" * 96


def test_valid_tampered_stale() -> None:
    """A valid event is accepted; a tampered or stale one is rejected."""
    client = TestClient(app)
    for label, signed_body, sent_body, timestamp, expected in [
        ("valid", SAMPLE_WEBHOOK_BODY, SAMPLE_WEBHOOK_BODY, int(time.time()), 204),
        ("tampered", SAMPLE_WEBHOOK_BODY, SAMPLE_WEBHOOK_BODY + b" ", int(time.time()), 401),
        ("stale", SAMPLE_WEBHOOK_BODY, SAMPLE_WEBHOOK_BODY, int(time.time()) - 301, 401),
        ("empty", b"", b"", int(time.time()), 204),
    ]:
        headers = sign_webhook_for_testing(signed_body, KEY, timestamp)
        response = client.post(
            "/webhooks/alsoasked",
            content=sent_body,
            headers={
                "Content-Type": "application/json",
                "X-AlsoAsked-Signature": headers["x-alsoasked-signature"],
                "X-AlsoAsked-Timestamp": headers["x-alsoasked-timestamp"],
            },
        )
        assert response.status_code == expected, label
