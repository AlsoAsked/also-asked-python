"""Start the conformance mock server for the socket pass."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path
from typing import Any, cast

from conformance_support.scenarios import CONFORMANCE


class MockServer:
    """Start and control the conformance mock server."""

    def __init__(self) -> None:
        self.process: subprocess.Popen[bytes] | None = None
        self.port = 0
        self.tempdir = tempfile.TemporaryDirectory(prefix=f"alsoasked-mock-{os.getpid()}-")
        self.port_file = Path(self.tempdir.name) / "port"

    def start(self) -> None:
        self.port_file.unlink(missing_ok=True)
        self.process = subprocess.Popen(
            [
                sys.executable,
                str(CONFORMANCE / "mock/server.py"),
                "--port",
                "0",
                "--port-file",
                str(self.port_file),
            ],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            text = self.port_file.read_text().strip() if self.port_file.exists() else ""
            if text:
                self.port = int(text)
                return
            time.sleep(0.01)
        msg = "mock server didn't start"
        raise RuntimeError(msg)

    def stop(self) -> None:
        if self.process is not None:
            self.process.terminate()
            self.process.wait(timeout=10)
            self.process = None
        self.tempdir.cleanup()

    def _request(
        self, method: str, path: str, body: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        data = json.dumps(body).encode() if body is not None else None
        request = urllib.request.Request(
            f"http://127.0.0.1:{self.port}{path}",
            data=data,
            method=method,
            headers={"Content-Type": "application/json"},
        )
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(request, timeout=10) as response:
            return cast("dict[str, Any]", json.loads(response.read()))

    def create_session(
        self, scenario_id: str, case: str | None = None, *, time_scale: float = 1.0
    ) -> dict[str, Any]:
        return self._request(
            "POST",
            "/_mock/sessions",
            {"scenario": scenario_id, "case": case, "timeScale": time_scale},
        )

    def verdict(self, session_id: str) -> dict[str, Any]:
        return self._request("GET", f"/_mock/sessions/{session_id}")

    def connects(self) -> list[dict[str, Any]]:
        """Return the proxy CONNECT lines the server has seen."""
        response = self._request("GET", "/_mock/connects")
        return cast("list[dict[str, Any]]", response.get("connects", []))

    def clear_connects(self) -> None:
        """Clear the proxy CONNECT lines the server has seen."""
        self._request("DELETE", "/_mock/connects")
