"""Merge two conformance results documents, combining pass names.

Usage:
    uv run --locked python tools/merge_results.py in-process.json socket.json out.json
"""

import json
import sys
from pathlib import Path
from typing import Any


def merge(into: dict[str, Any], new: dict[str, Any]) -> None:
    """Merge one pass or client lane into a results document.

    The pass names combine, and so do the passes a runtime condition left out (``notApplicable``).
    A scenario whose runs end differently is a failure: no lane's pass is hidden behind another
    lane's skip, and no skip is hidden behind another lane's pass.
    """
    target = into.setdefault("results", {})
    for key, result in new.items():
        existing = target.get(key)
        if existing is None:
            target[key] = result
            continue
        if existing["status"] != result["status"]:
            failing = next(
                (item for item in (existing, result) if item["status"] == "failed"), None
            )
            if failing is not None:
                reason = failing.get("reason", "failed in one run")
            else:
                reason = f"{existing['status']} in one run, {result['status']} in another"
            existing["status"] = "failed"
            existing["reason"] = reason
        existing["pass"] = sorted(set(existing.get("pass", [])) | set(result.get("pass", [])))
        left_out = {**existing.get("notApplicable", {}), **result.get("notApplicable", {})}
        if left_out:
            existing["notApplicable"] = left_out


def main(argv: list[str]) -> int:
    """Merge the in-process and socket results into one document."""
    if len(argv) != 4:  # noqa: PLR2004 - argv length
        sys.stderr.write("usage: merge_results.py <in-process> <socket> <output>\n")
        return 2
    first = json.loads(Path(argv[1]).read_text(encoding="utf-8"))
    second = json.loads(Path(argv[2]).read_text(encoding="utf-8"))
    merge(first, second["results"])
    Path(argv[3]).write_text(json.dumps(first, indent=2) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
