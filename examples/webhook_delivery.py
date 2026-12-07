"""Deliver production-shaped webhooks from the conformance mock server to a loopback app.

The tests start their framework on a loopback port and ask the mock server's
``/_mock/deliver`` route to sign and send each case. Standard library only.
"""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path
from typing import Any, TypedDict, cast

ROOT = Path(__file__).resolve().parents[1]
SERVER = ROOT / "conformance" / "mock" / "server.py"


class DeliveryResult(TypedDict):
    """The mock server's record of one delivery."""

    kind: str
    environment: str
    bytes: int
    status: int
    headers: list[list[str]]
    body: str
    sent: list[list[str]]


class MockDeliveries:
    """A running conformance mock server that delivers signed webhooks."""

    def __init__(self) -> None:
        self._tempdir = tempfile.TemporaryDirectory(prefix="alsoasked-deliveries-")
        self._port_file = Path(self._tempdir.name) / "port"
        self._process: subprocess.Popen[bytes] | None = None
        self.port = 0

    def __enter__(self) -> MockDeliveries:
        self._process = subprocess.Popen(  # noqa: S603 - fixed conformance server path
            [
                sys.executable,
                "-I",
                "-S",
                str(SERVER),
                "--port",
                "0",
                "--port-file",
                str(self._port_file),
            ],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            if self._port_file.exists() and self._port_file.read_text().strip():
                self.port = int(self._port_file.read_text())
                return self
            if self._process.poll() is not None:
                msg = "the conformance mock server exited"
                raise RuntimeError(msg)
            time.sleep(0.01)
        msg = "the conformance mock server didn't start"
        raise RuntimeError(msg)

    def __exit__(self, *exc: object) -> None:
        if self._process is not None:
            self._process.terminate()
            self._process.wait(timeout=10)
            self._process = None
        self._tempdir.cleanup()

    def deliver(self, url: str, kind: str, *, environment: str = "sandbox") -> DeliveryResult:
        """Send one delivery of ``kind`` and return the mock's delivery record."""
        body = json.dumps(
            {
                "url": url,
                "signingKey": "0" * 96,
                "kind": kind,
                "environment": environment,
            }
        ).encode()
        request = urllib.request.Request(
            f"http://127.0.0.1:{self.port}/_mock/deliver",
            data=body,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(request, timeout=30) as response:
            return cast("DeliveryResult", json.loads(response.read()))


def free_port() -> int:
    """Return an unused loopback TCP port."""
    import socket

    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])
