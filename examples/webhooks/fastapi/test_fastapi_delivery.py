"""Deliver the mock server's production-shaped webhooks to a running FastAPI app."""

import logging
import os
import threading
import time
from collections.abc import Iterator

os.environ.setdefault("ALSOASKED_API_KEY", "aa-sandbox-" + "0" * 32)
os.environ.setdefault("ALSOASKED_BASE_URL", "http://127.0.0.1/v1.1")
os.environ.setdefault("ALSOASKED_WEBHOOK_SIGNING_KEY", "0" * 96)

import pytest
import uvicorn
from fastapi_app import app

from webhook_delivery import DeliveryResult, MockDeliveries, free_port

SEARCH_ID = "9J1VrsN0ku2E6xW8M5Xh3zylpfZgIcba"


@pytest.fixture
def live_url() -> Iterator[str]:
    port = free_port()
    config = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error")
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 10
    while not server.started:
        if time.monotonic() > deadline:
            msg = "uvicorn didn't start"
            raise RuntimeError(msg)
        time.sleep(0.01)
    try:
        yield f"http://127.0.0.1:{port}/webhooks/alsoasked"
    finally:
        server.should_exit = True
        thread.join(timeout=10)


def test_mock_deliveries(live_url: str, caplog: pytest.LogCaptureFixture) -> None:
    """Every production delivery shape gets the expected response."""
    expected = {
        "valid": 204,
        "tampered": 401,
        "stale": 401,
        "empty": 204,
        "other-environment": 204,
        "large": 204,
    }
    caplog.set_level(logging.INFO)
    results: dict[str, DeliveryResult] = {}
    with MockDeliveries() as mock:
        for kind, status in expected.items():
            caplog.clear()
            result = mock.deliver(live_url, kind)
            results[kind] = result
            assert result["status"] == status, (kind, result)
            messages = list(caplog.messages)
            if kind in {"valid", "large"}:
                assert f"Queue search {SEARCH_ID}" in messages, (kind, messages)
            else:
                assert not any("Queue search" in message for message in messages), (kind, messages)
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
