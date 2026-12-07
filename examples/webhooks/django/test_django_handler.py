"""Test the Django handler with signed bodies (plan section 2.17)."""

import os
import time

os.environ.setdefault("ALSOASKED_API_KEY", "aa-sandbox-" + "0" * 32)
os.environ.setdefault("ALSOASKED_BASE_URL", "http://127.0.0.1/v1.1")
os.environ.setdefault("ALSOASKED_WEBHOOK_SIGNING_KEY", "0" * 96)

import django
from alsoasked.testing import SAMPLE_WEBHOOK_BODY, sign_webhook_for_testing
from django.conf import settings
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

from views import alsoasked_webhook

KEY = "0" * 96


def test_valid_tampered_stale() -> None:
    """A valid event is accepted; a tampered or stale one is rejected."""
    factory = RequestFactory()
    for label, signed_body, sent_body, timestamp, expected in [
        ("valid", SAMPLE_WEBHOOK_BODY, SAMPLE_WEBHOOK_BODY, int(time.time()), 204),
        ("tampered", SAMPLE_WEBHOOK_BODY, SAMPLE_WEBHOOK_BODY + b" ", int(time.time()), 401),
        ("stale", SAMPLE_WEBHOOK_BODY, SAMPLE_WEBHOOK_BODY, int(time.time()) - 301, 401),
        ("empty", b"", b"", int(time.time()), 204),
    ]:
        headers = sign_webhook_for_testing(signed_body, KEY, timestamp)
        request = factory.post(
            "/webhooks/alsoasked",
            data=sent_body,
            content_type="application/json",
            headers={
                "X-AlsoAsked-Signature": headers["x-alsoasked-signature"],
                "X-AlsoAsked-Timestamp": headers["x-alsoasked-timestamp"],
            },
        )
        response = alsoasked_webhook(request)
        assert response.status_code == expected, label
