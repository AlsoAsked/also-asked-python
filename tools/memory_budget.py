"""Decode the generated 1,000-term depth-3 body and report peak memory and time.

The plan (sections 2.12 and 6 step 4) makes Python the SDK that sets the figure the other SDKs
compare with. It runs weekly and in each release's verify job; it gates nothing except that the
decode must complete.

Usage:
    uv run --locked python tools/memory_budget.py
"""

import importlib.util
import json
import resource
import sys
import time
from pathlib import Path
from typing import cast

from alsoasked._codec import decode_search


def generated_body(terms: int = 1000, depth: int = 3) -> bytes:
    """Return the conformance mock's generated search body, built in memory.

    Args:
        terms: The number of search terms.
        depth: The result-tree depth.

    Returns:
        The generated JSON body.
    """
    root = Path(__file__).resolve().parent.parent
    spec = importlib.util.spec_from_file_location(
        "alsoasked_conformance_mock", root / "conformance/mock/server.py"
    )
    if spec is None or spec.loader is None:  # pragma: no cover
        msg = "cannot load the conformance mock"
        raise RuntimeError(msg)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    chunks = cast("list[bytes]", module.generated_search(terms, depth))
    return b"".join(chunks)


def main() -> int:
    """Decode once and print the JSON figure the docs page and release runbook record."""
    body = generated_body()
    # ru_maxrss is a peak, so measure the decode in a fresh process to get the decode-only delta.
    baseline_kib = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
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
        "baselineRssMiB": round(baseline_kib / 1024, 1),
        "peakRssMiB": round(peak_kib / 1024, 1),
        "decodePeakDeltaMiB": round((peak_kib - baseline_kib) / 1024, 1),
        "decodeSeconds": round(elapsed, 2),
        "runtime": sys.version.split()[0],
    }
    sys.stdout.write(json.dumps(result, indent=2) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
