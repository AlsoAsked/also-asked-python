"""Install the lowest direct dependencies in a fresh venv and run the suite.

uv rejects --locked with --resolution lowest-direct, so this is its own job. It deliberately uses
`uv pip install` without --locked; this script also records whether `exclude-newer` is honoured.

Usage:
    uv run --locked python tools/lowest_direct.py
"""

import datetime as dt
import json
import os
import subprocess
import sys
import urllib.request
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


def newest_release_inside_cooldown() -> str | None:
    """Return the newest httpx2 release published less than seven days ago.

    Returns:
        The version, or ``None`` when no release is inside the window.
    """
    with urllib.request.urlopen("https://pypi.org/pypi/httpx2/json", timeout=30) as response:
        payload = json.loads(response.read())
    cutoff = dt.datetime.now(dt.UTC) - dt.timedelta(days=7)
    candidates = []
    for version, files in payload["releases"].items():
        if not files:
            continue
        uploaded = dt.datetime.fromisoformat(files[0]["upload_time_iso_8601"])
        if uploaded > cutoff:
            candidates.append((uploaded, version))
    return max(candidates)[1] if candidates else None


def run_probe(command: list[str], *, env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    """Run a probe whose nonzero exit proves the cooldown; return it without raising."""
    return subprocess.run(  # noqa: S603
        command,
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=600,
        check=False,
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
            "griffe==2.4.1",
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
    probe_version = newest_release_inside_cooldown()
    if probe_version is None:
        sys.stdout.write("exclude-newer probe skipped: no httpx2 release is inside the cooldown\n")
    else:
        probe = run_probe(
            [
                "uv",
                "pip",
                "install",
                "--python",
                str(VENV / "bin" / "python"),
                "--resolution",
                "lowest-direct",
                "--dry-run",
                f"httpx2=={probe_version}",
            ],
            env=env,
        )
        output = probe.stdout + probe.stderr
        # uv reports the release as filtered; a network failure or any other error isn't proof.
        if probe.returncode != 0 and "exclude-newer" not in output:
            sys.stderr.write(
                f"exclude-newer probe failed for another reason: {output.strip()[:500]}\n"
            )
            return 1
        if probe.returncode == 0 and f"httpx2=={probe_version}" in output:
            sys.stderr.write(
                f"exclude-newer failed: uv installed httpx2 {probe_version} inside the cooldown\n"
            )
            return 1
        if probe.returncode == 0:
            sys.stderr.write(
                f"exclude-newer probe failed for another reason: {output.strip()[:500]}\n"
            )
            return 1
        sys.stdout.write(
            f"exclude-newer held: uv pip install filtered httpx2 {probe_version} "
            "inside the 7-day cooldown\n"
        )
    run(
        [str(VENV / "bin" / "python"), "-m", "pytest", "-q", "-p", "no:cacheprovider"],
        cwd=ROOT,
        env=env,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
