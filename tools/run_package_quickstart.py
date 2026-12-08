# ruff: noqa: S603, S310
"""Install the built wheel in a clean venv and run the quickstart against a mock session.

Usage:
    uv run --locked python tools/run_package_quickstart.py
"""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_DIST = ROOT / ".cache" / "dist"


def install_requirement(python: Path, requirement: str) -> bool:
    """Install a registry requirement, retrying while the registry's edges catch up.

    Args:
        python: The venv's interpreter.
        requirement: The pip requirement, for example ``alsoasked==1.0.0b1``.

    Returns:
        True once pip succeeds; pip's stderr is printed for each failed attempt.
    """
    for attempt in range(1, 6):
        installed = subprocess.run(
            [str(python), "-m", "pip", "install", requirement],
            check=False,
            capture_output=True,
            text=True,
        )
        if installed.returncode == 0:
            return True
        sys.stderr.write(
            f"pip install {requirement} failed (attempt {attempt}):\n{installed.stderr}"
        )
        time.sleep(10)
    return False


def main() -> int:
    """Start the mock, create a session and run examples/core/quickstart.py.

    Set ``ALSOASKED_DIST_DIR`` to the built distribution directory,
    ``ALSOASKED_REQUIREMENT`` to install the registry package instead of the wheel, and
    ``ALSOASKED_VENV`` to run in a venv the caller already built from the wheel.
    """
    dist = Path(os.environ.get("ALSOASKED_DIST_DIR", DEFAULT_DIST))
    requirement = os.environ.get("ALSOASKED_REQUIREMENT")
    existing = os.environ.get("ALSOASKED_VENV")
    wheel = max(dist.glob("alsoasked-*.whl")) if requirement is None and existing is None else None
    with tempfile.TemporaryDirectory() as directory:
        work = Path(directory)
        venv = Path(existing) if existing is not None else work / "venv"
        if existing is None:
            subprocess.run([sys.executable, "-m", "venv", str(venv)], check=True)
        python = venv / "bin" / "python"
        if wheel is not None:
            subprocess.run(
                [str(python), "-m", "pip", "install", "--no-index", "--no-deps", str(wheel)],
                check=True,
                capture_output=True,
            )
        if requirement is not None and not install_requirement(python, requirement):
            return 1
        requirements = dist / "runtime-requirements.txt"
        if wheel is not None and requirements.is_file():
            uv = shutil.which("uv") or "uv"
            subprocess.run(
                [
                    uv,
                    "pip",
                    "install",
                    "--python",
                    str(python),
                    "--require-hashes",
                    "--requirement",
                    str(requirements),
                ],
                check=True,
                capture_output=True,
            )
        port_file = work / "port"
        server = subprocess.Popen(
            [
                sys.executable,
                "-I",
                "-S",
                str(ROOT / "conformance" / "mock" / "server.py"),
                "--port",
                "0",
                "--port-file",
                str(port_file),
            ],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )

        try:
            for _ in range(200):
                if port_file.exists() and port_file.read_text().strip():
                    break
                time.sleep(0.05)
            else:
                msg = "the mock server didn't start"
                raise RuntimeError(msg)
            base = f"http://127.0.0.1:{port_file.read_text().strip()}"
            parsed_base = urllib.parse.urlsplit(base)
            if parsed_base.scheme != "http" or parsed_base.hostname not in {
                "127.0.0.1",
                "localhost",
            }:
                msg = "the mock server URL is not loopback"
                raise RuntimeError(msg)
            request = urllib.request.Request(
                f"{base}/_mock/sessions",
                data=b'{"example": "quickstart", "timeScale": 0.01}',
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(request, timeout=10) as response:
                session = json.loads(response.read())
            env = dict(os.environ)
            env["ALSOASKED_BASE_URL"] = session["baseUrl"]
            env["ALSOASKED_API_KEY"] = "aa-sandbox-" + "0" * 32
            env["PYTHONPATH"] = str(ROOT / "examples")
            completed = subprocess.run(
                [str(python), str(ROOT / "examples" / "core" / "quickstart.py")],
                env=env,
                capture_output=True,
                text=True,
                timeout=120,
                check=False,
            )
        finally:
            server.terminate()
            server.wait(timeout=10)
    expected = (ROOT / "examples" / "expected" / "quickstart.txt").read_text(encoding="utf-8")
    if completed.returncode != 0:
        sys.stderr.write(completed.stderr)
        return completed.returncode
    if completed.stdout != expected:
        sys.stderr.write(completed.stdout)
        return 1
    sys.stdout.write("the installed wheel's quickstart matches expected stdout\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
