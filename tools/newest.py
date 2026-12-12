# ruff: noqa: S603, S607
"""Resolve the newest allowed dependencies in a fresh venv and run the suite.

Usage:
    uv run --locked python tools/newest.py
"""

import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
VENV = ROOT / ".cache" / "newest"


def main() -> int:
    """Create a fresh environment at the newest allowed versions."""
    if VENV.exists():
        subprocess.run(["rm", "-rf", str(VENV)], check=True)
    subprocess.run(["uv", "venv", "--python", sys.executable, str(VENV)], check=True)
    env = dict(os.environ)
    env["VIRTUAL_ENV"] = str(VENV)
    env["PATH"] = f"{VENV / 'bin'}:{env['PATH']}"
    subprocess.run(
        [
            "uv",
            "pip",
            "install",
            "--python",
            str(VENV / "bin" / "python"),
            ".",
            "pytest==9.2.0",
            "anyio==4.16.0",
            "typing_extensions",
            "griffe==2.4.1",
            "brotli==1.2.1",
            "backports-zstd==1.8.1; python_full_version < '3.14'",
        ],
        cwd=ROOT,
        env=env,
        check=True,
    )
    subprocess.run(
        [str(VENV / "bin" / "python"), "-m", "pytest", "-q", "-p", "no:cacheprovider"],
        cwd=ROOT,
        env=env,
        check=True,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
