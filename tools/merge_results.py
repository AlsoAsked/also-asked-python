"""Merge two conformance results documents, combining pass names.

Usage:
    uv run --locked python tools/merge_results.py in-process.json socket.json out.json
"""

import json
import sys
from pathlib import Path
from typing import Any


def merge(into: dict[str, Any], new: dict[str, Any]) -> None:
    """Merge one pass into a results document."""
    target = into.setdefault("results", {})
    for key, result in new.items():
        existing = target.get(key)
        if existing is None:
            target[key] = result
            continue
        if existing["status"] != result["status"]:
            statuses = {existing["status"], result["status"]}
            if "skipped" in statuses:
                # A skip in one pass never hides a pass in the other: a skipped lane records its
                # reason, but the result stays passed when the other lane passed.
                skipped = existing if existing["status"] == "skipped" else result
                other = result if skipped is existing else existing
                reason = skipped.get("reason", "skipped in one pass")
                if other["status"] == "passed":
                    existing = other
                    existing["reason"] = reason
                else:
                    skipped["status"] = "skipped"
                    skipped["reason"] = reason
                    existing = skipped if other["status"] == "skipped" else other
            else:
                previous = existing["status"]
                existing["status"] = "failed"
                existing["reason"] = f"{previous} in one pass, {result['status']} in another"
        existing["pass"] = sorted(set(existing.get("pass", [])) | set(result.get("pass", [])))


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
