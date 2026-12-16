"""Install the lowest direct dependencies in a fresh venv and run the suite.

uv rejects --locked with --resolution lowest-direct, so this is its own job. It deliberately uses
`uv pip install` without --locked.

Usage:
    uv run --locked python tools/lowest_direct.py
"""

import os
import subprocess
import sys
from pathlib import Path
from typing import cast

ROOT = Path(__file__).resolve().parent.parent
VENV = ROOT / ".cache" / "lowest-direct"


def run(command: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
    """Run a command with a time limit."""
    if kwargs:
        return subprocess.run(  # noqa: S603
            command,
            check=True,
            text=True,
            timeout=600,
            cwd=cast("str | Path", kwargs.get("cwd", ROOT)),
            env=cast("dict[str, str]", kwargs.get("env", os.environ)),
            capture_output=bool(kwargs.get("capture_output", False)),
        )
    return subprocess.run(  # noqa: S603
        command, check=True, text=True, timeout=600, cwd=ROOT
    )


def main() -> int:
    """Create the venv, install lowest-direct, print the resolved versions and test."""
    if VENV.exists():
        subprocess.run(["rm", "-rf", str(VENV)], check=True)  # noqa: S603,S607 - fixed cache path
    run(["uv", "venv", "--python", sys.executable, str(VENV)])
    env = dict(os.environ)
    env["VIRTUAL_ENV"] = str(VENV)
    env["PATH"] = f"{VENV / 'bin'}:{env['PATH']}"
    run(
        [
            "uv",
            "pip",
            "install",
            "--python",
            str(VENV / "bin" / "python"),
            "--resolution",
            "lowest-direct",
            ".",
        ],
        cwd=ROOT,
        env=env,
    )
    run(
        [
            "uv",
            "pip",
            "install",
            "--python",
            str(VENV / "bin" / "python"),
            "--resolution",
            "lowest-direct",
            "pytest==9.2.0",
            "anyio==4.16.0",
            "typing_extensions",
            # httpx2 asks for zstd when this imports; the suite checks the SDK decodes it.
            "backports-zstd==1.8.1; python_full_version < '3.14'",
        ],
        cwd=ROOT,
        env=env,
    )
    versions = run(
        [
            "uv",
            "pip",
            "list",
            "--python",
            str(VENV / "bin" / "python"),
            "--format",
            "freeze",
        ],
        cwd=ROOT,
        env=env,
        capture_output=True,
    )
    sys.stdout.write(versions.stdout)
    httpx = next(
        (line for line in versions.stdout.splitlines() if line.startswith("httpx2==")), "httpx2"
    )
    sys.stdout.write(f"lowest-direct resolved {httpx}\n")
    run(
        [str(VENV / "bin" / "python"), "-m", "pytest", "-q", "-p", "no:cacheprovider"],
        cwd=ROOT,
        env=env,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
