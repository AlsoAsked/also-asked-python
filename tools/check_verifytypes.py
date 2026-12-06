"""Fail unless basedpyright's --verifytypes report is complete and fully documented (contract).

Usage:
    uv run --locked basedpyright --verifytypes alsoasked --ignoreexternal --outputjson > report.json
    uv run --locked python tools/check_verifytypes.py report.json

It requires ``typeCompleteness.completenessScore`` to be 1 and ``missingFunctionDocStringCount`` and
``missingClassDocStringCount`` to be 0. basedpyright exits non-zero when the score is below 1, so
the mise task keeps the report even then and lets this script say why.
"""

import json
import sys
from pathlib import Path
from typing import cast


def problems(report: dict[str, object]) -> list[str]:
    """Return why a report fails the gate, or nothing."""
    completeness = cast("dict[str, object]", report["typeCompleteness"])
    found: list[str] = []
    if completeness["completenessScore"] != 1:
        found.append(f"completenessScore is {completeness['completenessScore']}, not 1")
    keys = ("missingFunctionDocStringCount", "missingClassDocStringCount")
    found.extend(f"{key} is {completeness[key]}, not 0" for key in keys if completeness[key] != 0)
    symbols = cast("list[dict[str, object]]", completeness.get("symbols", []))
    found.extend(
        f"{symbol['name']}: {diagnostic['message']}"
        for symbol in symbols
        for diagnostic in cast("list[dict[str, object]]", symbol.get("diagnostics", []))
    )
    return found


def main(argv: list[str]) -> int:
    """Run the command line."""
    if len(argv) != 1:
        _ = sys.stderr.write("usage: check_verifytypes.py <report.json>\n")
        return 2
    report = cast("dict[str, object]", json.loads(Path(argv[0]).read_text(encoding="utf-8")))
    found = problems(report)
    for problem in found:
        _ = sys.stderr.write(f"{problem}\n")
    completeness = cast("dict[str, object]", report["typeCompleteness"])
    score = completeness["completenessScore"]
    functions = completeness["missingFunctionDocStringCount"]
    classes = completeness["missingClassDocStringCount"]
    summary = f"completeness {score}, {functions} functions and {classes} classes undocumented"
    _ = sys.stdout.write(f"verifytypes: {summary}\n")
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
