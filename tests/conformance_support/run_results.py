"""Run the frozen corpus and write the results document CONTRACT.md's runner section defines.

Examples, from the SDK root:

    uv run --locked python tests/conformance_support/run_results.py \
        --mode in-process --client both --output .cache/results-in-process.json
    uv run --locked python tests/conformance_support/run_results.py \
        --mode socket --client both --output .cache/results-socket.json

Then merge the two files and validate with conformance/tools/check_results.py.
"""

from __future__ import annotations

import argparse
import json
import platform
import subprocess
import sys
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from conformance_support import runner  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]


def _contract_commit() -> str:
    return subprocess.check_output(
        ["/usr/bin/git", "-C", str(ROOT / "conformance"), "rev-parse", "HEAD"], text=True
    ).strip()


def _is_deadline_only(entry: dict[str, Any], case: dict[str, Any] | None) -> bool:
    if entry["id"].startswith(("lifecycle/deadline", "requests/deadline")):
        return True
    return case is not None and "deadline" in json.dumps(case)


def _expected() -> list[tuple[str, dict[str, Any], dict[str, Any] | None, str]]:
    expected: list[tuple[str, dict[str, Any], dict[str, Any] | None, str]] = []
    for entry in runner.MANIFEST["scenarios"]:
        languages = entry.get("onlyFor", ["python"])
        if "python" not in languages:
            continue
        cases = entry["cases"] or [None]
        for case in cases:
            if case is not None:
                if "python" not in case.get("onlyFor", ["python"]):
                    continue
                key = f"{entry['id']}#{case['name']}"
            else:
                key = entry["id"]
            expected.append((key, entry, case, entry["id"]))
    return expected


def run_pass(mode: str, client: str) -> dict[str, Any]:
    """Run every applicable scenario for one transport mode and client kind."""
    results: dict[str, Any] = {}
    server = runner.MockServer() if mode == "socket" else None
    if server is not None:
        server.start()
    try:
        for key, entry, case, scenario_id in _expected():
            tags = entry["tags"]
            if mode == "socket" and ("in-process" in tags or "local" in tags):
                continue
            if mode == "in-process" and "wire-only" in tags:
                continue
            if client == "async" and _is_deadline_only(entry, case):
                results[key] = {
                    "status": "skipped",
                    "reason": "async Python has no deadline option; native cancellation covers it",
                    "pass": [],
                }
                continue
            requirement = case.get("requires") if case else None
            if requirement is not None and not runner._runtime_requirement(requirement):
                results[key] = {
                    "status": "not-applicable",
                    "reason": f"{requirement} is not available on this runtime",
                    "pass": [],
                }
                continue
            if client == "async":
                outcome = runner.run_async_scenario(
                    scenario_id,
                    case["name"] if case else None,
                    socket_pass=mode == "socket",
                    server=server,
                )
            else:
                outcome = runner.run_scenario(
                    scenario_id,
                    case["name"] if case else None,
                    socket_pass=mode == "socket",
                    server=server,
                )
            results[key] = outcome
    finally:
        if server is not None:
            server.stop()
    return results


def merge(into: dict[str, Any], new: dict[str, Any]) -> None:
    """Merge one pass into a results document, combining pass names."""
    target = into.setdefault("results", {})
    for key, result in new.items():
        existing = target.get(key)
        if existing is None:
            target[key] = result
            continue
        if existing["status"] != result["status"]:
            statuses = {existing["status"], result["status"]}
            if "skipped" in statuses:
                skipped = existing if existing["status"] == "skipped" else result
                other = result if skipped is existing else existing
                reason = skipped.get("reason", "skipped in one pass")
                if other["status"] == "passed":
                    other["status"] = "skipped"
                    other["reason"] = reason
                skipped["status"] = "skipped"
                skipped["reason"] = reason
                existing = skipped if other["status"] == "skipped" else other
            else:
                previous = existing["status"]
                existing["status"] = "failed"
                existing["reason"] = f"{previous} in one pass, {result['status']} in another"
        existing["pass"] = sorted(set(existing.get("pass", [])) | set(result.get("pass", [])))


def main(argv: list[str] | None = None) -> int:
    """Run the requested passes and write the JSON document."""
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--mode", choices=["in-process", "socket"], required=True)
    parser.add_argument("--client", choices=["sync", "async", "both"], default="both")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--merge", action="store_true", help="merge into an existing output file")
    parser.add_argument("--sdk-version", default="0.0.0")
    args = parser.parse_args(argv)
    clients = ["sync", "async"] if args.client == "both" else [args.client]
    document: dict[str, Any] = {
        "sdk": "python",
        "sdkVersion": args.sdk_version,
        "contract": "contract-v1.0.1",
        "contractCommit": _contract_commit(),
        "runtime": f"{platform.python_implementation()} {platform.python_version()}",
        "results": {},
    }
    if args.merge and args.output.exists():
        document = json.loads(args.output.read_text(encoding="utf-8"))
    for client in clients:
        merge(document, run_pass(args.mode, client))
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(document, indent=2) + "\n", encoding="utf-8")
    failed = [
        key
        for key, result in document["results"].items()
        if result["status"] == "failed" and not key.startswith("controls/")
    ]
    print(f"{len(document['results'])} results, {len(failed)} unexpected failures")
    for key in failed[:40]:
        print(f"{key}: {document['results'][key].get('reason', '')}")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
