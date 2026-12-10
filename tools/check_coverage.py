"""Enforce the plan's coverage floors over shipped library code.

Usage:
    uv run --locked python tools/check_coverage.py

Reads ``.coverage`` from the test run. The overall floor is 90% of statements, and the webhook,
retry and error files need 100%: ``_webhooks.py``, ``_errors.py`` and the request, body, response
and configuration files ``_transport.py``, ``_body.py``, ``_response_errors.py``, ``_response.py``
and ``_config.py``. Generated locale constants are the only exclusion (plan section 4.1).
"""

import json
import subprocess
import sys
from pathlib import Path
from typing import cast

OVERALL_FLOOR = 90.0
CRITICAL_FLOOR = 100.0
CRITICAL = {
    "src/alsoasked/_webhooks.py": CRITICAL_FLOOR,
    "src/alsoasked/_errors.py": CRITICAL_FLOOR,
}
# Request and retry behaviour lives in _transport.py, the body reads in _body.py and the response
# classification in _response_errors.py. The floor applies to each whole file because those paths
# are the risk; any defensive line excluded there carries its reason in-line.
RETRY_FILES = (
    "src/alsoasked/_transport.py",
    "src/alsoasked/_body.py",
    "src/alsoasked/_response_errors.py",
    "src/alsoasked/_response.py",
    "src/alsoasked/_config.py",
    "src/alsoasked/_engine.py",
    "src/alsoasked/_policy.py",
    "src/alsoasked/_call.py",
)


def report() -> dict[str, object]:
    """Return coverage.py's JSON report."""
    output = Path(".cache/coverage.json")
    output.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(  # noqa: S603 - the interpreter running this tool
        [sys.executable, "-m", "coverage", "json", "-o", str(output), "--quiet"],
        check=True,
    )
    return cast("dict[str, object]", json.loads(output.read_text(encoding="utf-8")))


def main() -> int:
    """Check the total and the critical files."""
    data = report()
    totals = cast("dict[str, object]", data["totals"])
    total = float(cast("float", totals["percent_covered"]))
    problems: list[str] = []
    if total < OVERALL_FLOOR:
        problems.append(f"total coverage {total:.1f}% < {OVERALL_FLOOR}%")
    files = cast("dict[str, dict[str, object]]", data["files"])
    for name, floor in {**CRITICAL, **dict.fromkeys(RETRY_FILES, CRITICAL_FLOOR)}.items():
        entry = files.get(name)
        if entry is None:
            problems.append(f"{name} is missing from the coverage report")
            continue
        summary = cast("dict[str, object]", entry["summary"])
        percent = float(cast("float", summary["percent_covered"]))
        sys.stdout.write(f"{name}: {percent:.1f}% (floor {floor:g}%)\n")
        if percent < floor:
            problems.append(f"{name} coverage {percent:.1f}% < {floor:g}%")
    sys.stdout.write(f"total: {total:.1f}% (floor {OVERALL_FLOOR:g}%)\n")
    for problem in problems:
        sys.stderr.write(f"error: {problem}\n")
    return 1 if problems else 0


if __name__ == "__main__":
    raise SystemExit(main())
