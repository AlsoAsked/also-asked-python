"""Decode the generated 1,000-term depth-3 body and report peak memory and time.

The plan (sections 2.12 and 6 step 4) makes Python the SDK that sets the figure the other SDKs
compare with. It runs weekly and in each release's verify job; it gates nothing except that the
decode must complete.

Usage:
    uv run --locked python tools/memory_budget.py
"""

import json
import resource
import sys
import time
from typing import Any

from alsoasked._codec import decode_search


def generated_body(terms: int = 1000, depth: int = 3) -> bytes:
    """Return the conformance mock's generated search body, built in memory."""
    filler = "Synthetic answer excerpt text that pads each result to a realistic size. " * 22

    def result(position: list[int], level: int) -> dict[str, Any]:
        children = [result([*position, i], level + 1) for i in range(1, 9)] if level < depth else []
        return {
            "question": "Question " + ".".join(map(str, position)) + "?",
            "position": position,
            "answer_excerpt": filler,
            "answer_href": "https://example.com/answers/" + "-".join(map(str, position)),
            "answer_page_title": "Example answers",
            "ai_overview": False,
            "ai_overview_hrefs": None,
            "ai_overview_page_titles": None,
            "results": children,
        }

    head = {
        "id": "9J1VrsN0ku2E6xW8M5Xh3zylpfZgIcba",
        "language": "en",
        "region": "us",
        "latitude": None,
        "longitude": None,
        "status": "success",
        "deleted": False,
        "depth": depth,
        "cached": False,
        "created_at": "2026-12-01T12:00:00+00:00",
        "updated_at": "2026-12-01T12:00:09+00:00",
        "cached_at": None,
    }
    template = {
        "term": "",
        "status": "success",
        "language_fallback": False,
        "region_fallback": False,
        "results": [result([i], 1) for i in range(1, 5)],
    }
    chunks = [(json.dumps(head, separators=(",", ":"))[:-1] + ',"queries":[').encode()]
    for number in range(terms):
        template["term"] = f"term {number + 1}"
        chunks.append(
            ("," if number else "").encode() + json.dumps(template, separators=(",", ":")).encode()
        )
    chunks.append(b"]}")
    return b"".join(chunks)


def main() -> int:
    """Decode once and print the JSON figure the README and release runbook record."""
    body = generated_body()
    start = time.perf_counter()
    search = decode_search(json.loads(body))
    elapsed = time.perf_counter() - start
    peak_kib = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    result = {
        "language": "python",
        "terms": 1000,
        "depth": 3,
        "bodyBytes": len(body),
        "queries": len(search.queries),
        "peakRssMiB": round(peak_kib / 1024, 1),
        "decodeSeconds": round(elapsed, 2),
        "runtime": sys.version.split()[0],
    }
    sys.stdout.write(json.dumps(result, indent=2) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
