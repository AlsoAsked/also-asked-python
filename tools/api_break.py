# ruff: noqa: S603, S607
"""Report public API changes against the last tag with griffe (plan section 4.1).

Report-only before 1.0.0; the script exits 0 and prints the report so CI can show it.

Usage:
    uv run --locked python tools/api_break.py
"""

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def main() -> int:
    """Run griffe check against the previous tag, or report that there is no baseline."""
    tag = subprocess.run(
        ["git", "describe", "--tags", "--abbrev=0", "--match", "v*"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    if tag.returncode != 0:
        sys.stdout.write("no v* tag yet: no API baseline to compare (report-only before 1.0.0)\n")
        return 0
    baseline = tag.stdout.strip()
    sys.stdout.write(f"baseline {baseline}\n")
    return subprocess.run(
        [
            sys.executable,
            "-m",
            "griffe",
            "check",
            "alsoasked",
            "--search",
            "src",
            "--against",
            baseline,
        ],
        cwd=ROOT,
        check=False,
    ).returncode


if __name__ == "__main__":
    raise SystemExit(main())
