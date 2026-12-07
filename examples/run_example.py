"""Run one example against a mock session and compare its stdout with the expected file.

This is the local equivalent of the CI examples job (plan section 2.17). It starts no server: set
ALSOASKED_BASE_URL to a running mock server's session prefix, or pass --server to start one.

Usage:
    uv run --locked python run_example.py core/quickstart.py
    uv run --locked python run_example.py --server ../conformance/mock/server.py core/quickstart.py
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

EXAMPLES = Path(__file__).resolve().parent
EXPECTED = EXAMPLES / "expected"


def start_server(server: Path) -> tuple[subprocess.Popen[bytes], str]:
    """Start the conformance mock server on a loopback port and return its base URL."""
    with tempfile.TemporaryDirectory() as directory:
        port_file = Path(directory) / "port"
        process = subprocess.Popen(
            [sys.executable, "-I", "-S", str(server), "--port", "0", "--port-file", str(port_file)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        for _ in range(100):
            if port_file.exists() and port_file.read_text().strip():
                break
            if process.poll() is not None:
                msg = "the mock server exited"
                raise RuntimeError(msg)
            time.sleep(0.05)
        else:
            process.kill()
            msg = "the mock server didn't write its port"
            raise RuntimeError(msg)
        return process, f"http://127.0.0.1:{port_file.read_text().strip()}"


def session(base: str, example: str) -> str:
    """Open an example session and return the base URL the SDK should use."""
    request = urllib.request.Request(
        f"{base}/_mock/sessions",
        data=b'{"example": "' + example.encode() + b'", "timeScale": 0.01}',
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(request, timeout=10) as response:
        payload = response.read().decode()
    import json

    return str(json.loads(payload)["baseUrl"])


def main(argv: list[str] | None = None) -> int:
    """Run one example and compare its stdout."""
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("example", help="path under examples/, for example core/quickstart.py")
    parser.add_argument("--name", help="the example scenario name (default: the file name)")
    parser.add_argument("--server", type=Path, help="start this mock server first")
    parser.add_argument(
        "--no-server",
        action="store_true",
        help="run an example that needs no API session (webhook verification or testing)",
    )
    parser.add_argument("--write", action="store_true", help="write the expected stdout")
    args = parser.parse_args(argv)
    name = args.name or Path(args.example).stem
    expected_path = EXPECTED / f"{name}.txt"
    server_process: subprocess.Popen[bytes] | None = None
    base = os.environ.get("ALSOASKED_BASE_URL")
    if args.server is not None:
        server_process, base = start_server(args.server)
    if base is None and not args.no_server:
        parser.error("set ALSOASKED_BASE_URL, pass --server, or use --no-server")
    try:
        env = dict(os.environ)
        if base is not None:
            env["ALSOASKED_BASE_URL"] = session(base, name)
        env["ALSOASKED_API_KEY"] = "aa-sandbox-conformance" + "0" * 32
        env["ALSOASKED_WEBHOOK_SIGNING_KEY"] = "0" * 96
        env["PYTHONPATH"] = str(EXAMPLES)
        completed = subprocess.run(
            [sys.executable, str(EXAMPLES / args.example)],
            env=env,
            capture_output=True,
            text=True,
            timeout=120,
            check=False,
        )
    finally:
        if server_process is not None:
            server_process.terminate()
            server_process.wait(timeout=10)
    if completed.returncode != 0:
        sys.stderr.write(completed.stderr)
        return completed.returncode
    if args.write:
        expected_path.parent.mkdir(parents=True, exist_ok=True)
        expected_path.write_text(completed.stdout, encoding="utf-8", newline="\n")
        print(f"wrote {expected_path}")
        return 0
    expected = expected_path.read_text(encoding="utf-8") if expected_path.exists() else None
    if expected is None:
        sys.stderr.write(f"no expected output at {expected_path}; run with --write\n")
        return 2
    if completed.stdout != expected:
        sys.stderr.write(f"stdout differs from {expected_path}:\n")
        sys.stderr.write(completed.stdout)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
