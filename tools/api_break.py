# ruff: noqa: S603, S607
"""Report public API changes against the last tag with griffe (plan section 4.1).

Report-only before 1.0.0; the script exits 0 and prints the report so CI can show it.

Usage:
    uv run --locked python tools/api_break.py
"""

import argparse
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def main() -> int:
    """Run griffe check against the previous tag, or report that there is no baseline."""
    parser = argparse.ArgumentParser(description=__doc__)
    _ = parser.add_argument(
        "--wheel", type=Path, default=None, help="the built wheel to check, not the source tree"
    )
    args = parser.parse_args()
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
    if args.wheel is not None:
        import tempfile  # noqa: PLC0415
        import zipfile  # noqa: PLC0415

        unpack = tempfile.TemporaryDirectory(prefix="api-break-")
        with zipfile.ZipFile(args.wheel) as archive:
            archive.extractall(unpack.name)
        package = str(Path(unpack.name) / "alsoasked")
    else:
        unpack = None
        package = "alsoasked"
    command = [sys.executable, "-m", "griffe", "check", package, "--against", baseline]
    if args.wheel is None:
        command.extend(["--search", "src"])
    return subprocess.run(command, cwd=ROOT, check=False).returncode


if __name__ == "__main__":
    raise SystemExit(main())
