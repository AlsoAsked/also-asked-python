"""Run the frozen corpus, dump raw observations, and write the results document.

Examples, from the SDK root:

    uv run --locked python tests/conformance_support/run_results.py \
        --mode in-process --client both --output .cache/results-in-process.json
    uv run --locked python tests/conformance_support/run_results.py \
        --mode socket --client both --output .cache/results-socket.json

Each pass writes its raw observations beside its results file
(``observations-<mode>-<client>.json``) and asks the conformance repository's
``tools/check_observations.py`` to check them into the results entries. Then merge the two results
files and validate with conformance/tools/check_results.py.
"""

from __future__ import annotations

import argparse
import json
import platform
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from conformance_support import checker, mock_server, runner, scenarios

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools"))
from contract_tag import contract_tag  # noqa: E402
from merge_results import merge  # noqa: E402


def _git_in_contract(*args: str) -> str:
    return subprocess.check_output(
        [shutil.which("git") or "git", "-C", str(ROOT / "conformance"), *args], text=True
    ).strip()


def _contract_commit() -> str:
    return _git_in_contract("rev-parse", "HEAD")


def _contract_tag() -> str:
    return contract_tag()


def expected_results() -> list[tuple[str, dict[str, Any], dict[str, Any] | None, str]]:
    expected: list[tuple[str, dict[str, Any], dict[str, Any] | None, str]] = []
    for entry in scenarios.MANIFEST["scenarios"]:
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


def run_vectors() -> dict[str, Any]:
    """Run every file of ``webhooks/vectors/``, as the manifest lists them, keyed by observation."""
    return {
        f"webhook-vector/{name}": runner.observe_vector(name)
        for name in scenarios.owed_vector_names()
    }


def unmet_conditions(mode: str, entry: dict[str, Any], case: dict[str, Any] | None) -> list[str]:
    """Return the scenario's and the case's ``requires`` that don't hold for this pass.

    A condition can leave out only the passes the manifest's ``conditions`` give it, today the
    socket pass alone, so the in-process pass always runs (CONTRACT.md, "Runners").
    """
    conditions = {item["requires"]: item for item in scenarios.MANIFEST.get("conditions", [])}
    required = [item.get("requires") for item in (entry, case or {})]
    return [
        requirement
        for requirement in required
        if requirement is not None
        and mode in conditions.get(requirement, {}).get("passes", [])
        and not scenarios.runtime_requirement(requirement)
    ]


def left_out(unmet: list[str], *, wire_only: bool) -> dict[str, Any]:
    """Return the result of a socket pass this runtime can't run.

    A wire-only scenario needs only that pass, so the whole result is not-applicable; any other
    keeps the in-process pass it ran and names the socket pass in ``notApplicable``.
    """
    reason = "; ".join(f"doesn't hold on this runtime: {item}" for item in unmet)
    if wire_only:
        return {"status": "not-applicable", "reason": reason, "pass": []}
    return {"status": "passed", "pass": [], "notApplicable": {"socket": reason}}


def run_pass(mode: str, client: str) -> tuple[dict[str, Any], dict[str, Any]]:
    """Run every applicable scenario and return its observations and left-out results."""
    observations: dict[str, Any] = {}
    left_out_results: dict[str, Any] = {}
    server = mock_server.MockServer() if mode == "socket" else None
    if server is not None:
        server.start()
    try:
        for key, entry, case, scenario_id in expected_results():
            tags = entry["tags"]
            if mode == "socket" and ("in-process" in tags or "local" in tags):
                continue
            if mode == "in-process" and "wire-only" in tags:
                continue
            if client == "async" and scenarios.is_deadline_scenario(
                scenario_id, case["name"] if case else None
            ):
                continue
            unmet = unmet_conditions(mode, entry, case)
            if unmet:
                left_out_results[key] = left_out(unmet, wire_only="wire-only" in tags)
                continue
            if client == "async":
                observations[key] = runner.observe_async_scenario(
                    scenario_id,
                    case["name"] if case else None,
                    socket_pass=mode == "socket",
                    server=server,
                )
            else:
                observations[key] = runner.observe_scenario(
                    scenario_id,
                    case["name"] if case else None,
                    socket_pass=mode == "socket",
                    server=server,
                )
    finally:
        if server is not None:
            server.stop()
    return observations, left_out_results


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
        "contract": _contract_tag(),
        "contractCommit": _contract_commit(),
        "runtime": f"{platform.python_implementation()} {platform.python_version()}",
        "results": {},
    }
    if args.merge and args.output.exists():
        document = json.loads(args.output.read_text(encoding="utf-8"))
    for client in clients:
        observations, left_out_results = run_pass(args.mode, client)
        if args.mode == "in-process" and client == clients[0]:
            observations.update(run_vectors())
        observations_document: dict[str, Any] = {
            "format": checker.module().FORMAT,
            "sdk": document["sdk"],
            "sdkVersion": document["sdkVersion"],
            "contract": document["contract"],
            "contractCommit": document["contractCommit"],
            "runtime": document["runtime"],
            "mode": args.mode,
            "client": client,
            "observations": observations,
        }
        observations_path = args.output.with_name(f"observations-{args.mode}-{client}.json")
        observations_path.parent.mkdir(parents=True, exist_ok=True)
        observations_path.write_text(
            json.dumps(observations_document, indent=2) + "\n", encoding="utf-8"
        )
        checked = checker.check_document(observations_document)
        merge(checked, left_out_results)
        merge(document, checked["results"])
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
