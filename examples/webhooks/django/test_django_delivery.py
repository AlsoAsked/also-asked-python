"""Deliver the mock server's production-shaped webhooks to a running Django app."""

import logging
import os
import threading
from collections.abc import Iterator

os.environ.setdefault("ALSOASKED_API_KEY", "aa-sandbox-" + "0" * 32)
os.environ.setdefault("ALSOASKED_BASE_URL", "http://127.0.0.1/v1.1")
os.environ.setdefault("ALSOASKED_WEBHOOK_SIGNING_KEY", "0" * 96)

import django
import pytest
from django.conf import settings
from django.core.servers.basehttp import (
    ThreadedWSGIServer,
    WSGIRequestHandler,
    get_internal_wsgi_application,
)

from webhook_delivery import DeliveryResult, MockDeliveries, free_port

if not settings.configured:
    settings.configure(
        DEBUG=False,
        SECRET_KEY="test",
        ROOT_URLCONF="urls",
        ALLOWED_HOSTS=["127.0.0.1", "localhost"],
        DATA_UPLOAD_MAX_MEMORY_SIZE=1024 * 1024 * 1024,
        MIDDLEWARE=["django.middleware.csrf.CsrfViewMiddleware"],
        INSTALLED_APPS=[],
    )
    django.setup()

import views

SEARCH_ID = "9J1VrsN0ku2E6xW8M5Xh3zylpfZgIcba"


@pytest.fixture
def live_url() -> Iterator[str]:
    port = free_port()
    server = ThreadedWSGIServer(("127.0.0.1", port), WSGIRequestHandler)
    server.set_app(get_internal_wsgi_application())
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{port}/webhooks/alsoasked"
    finally:
        server.shutdown()
        thread.join(timeout=10)
        server.server_close()


def test_mock_deliveries(
    live_url: str, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """Every production delivery shape gets the expected response."""
    expected = {
        "valid": 204,
        "tampered": 401,
        "stale": 401,
        "empty": 204,
        "other-environment": 204,
        "large": 204,
    }
    queued: list[str] = []

    def record(search_id: str) -> None:
        queued.append(search_id)

    monkeypatch.setattr(views, "queue_search", record)
    caplog.set_level(logging.INFO)
    results: dict[str, DeliveryResult] = {}
    with MockDeliveries() as mock:
        for kind, status in expected.items():
            caplog.clear()
            queued.clear()
            result = mock.deliver(live_url, kind)
            results[kind] = result
            assert result["status"] == status, (kind, result)
            if kind in {"valid", "large"}:
                assert queued == [SEARCH_ID], (kind, queued)
            else:
                assert queued == [], (kind, queued)
            messages = list(caplog.messages)
            if kind in {"tampered", "stale"}:
                assert any("failed verification" in message for message in messages), (
                    kind,
                    messages,
                )
            if kind == "empty":
                assert any("unusable body" in message for message in messages), (kind, messages)
    sent = {name.lower() for name, _ in results["large"]["sent"]}
    assert "x-alsoasked-signature" in sent
    assert "content-length" in sent
