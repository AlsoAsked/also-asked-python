"""Deliver the mock server's production-shaped webhooks to a running Django app."""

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
from webhook_delivery import MockDeliveries, free_port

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


def test_mock_deliveries(live_url: str) -> None:
    """Every production delivery shape gets the expected response."""
    expected = {
        "valid": 204,
        "tampered": 401,
        "stale": 401,
        "empty": 204,
        "other-environment": 204,
        "large": 204,
    }
    with MockDeliveries() as mock:
        results = {kind: mock.deliver(live_url, kind) for kind in expected}
    for kind, status in expected.items():
        result = results[kind]
        assert result["status"] == status, (kind, result)
    sent = {name.lower() for name, _ in results["large"]["sent"]}
    assert "x-alsoasked-signature" in sent
    assert "content-length" in sent
