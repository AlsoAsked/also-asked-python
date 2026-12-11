"""Run every runnable example against its example mock session.

Usage:
    uv run --locked python tools/run_examples.py
"""

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
EXAMPLES = ROOT / "examples"
RUNNER = EXAMPLES / "run_example.py"
SERVER = ROOT / "conformance" / "mock" / "server.py"
# Framework and job dependencies live in the examples' own uv project, never the SDK's.
EXAMPLES_PYTHON = EXAMPLES / ".venv" / "bin" / "python"
RUNNABLE = {
    "core/quickstart.py": "quickstart",
    "core/get_account.py": "get_account",
    "core/perform_search.py": "perform_search",
    "core/search_options.py": "search_options",
    "core/start_and_wait.py": "start_and_wait",
    "core/get_search.py": "get_search",
    "core/delete_search.py": "delete_search",
    "core/list_searches.py": "list_searches",
    "core/idempotency_key.py": "idempotency_key",
    "core/custom_http_client.py": "custom_http_client",
    "core/configuration.py": "configuration",
    "core/handle_errors.py": "handle_errors",
    "core/catch_errors.py": "catch_errors",
    "core/safe_resend.py": "safe_resend",
    "core/retry_loop.py": "retry_loop",
    "core/wait_timeout.py": "wait_timeout",
    "core/rate_limits.py": "rate_limits",
    "core/timeouts_and_cancellation.py": "timeouts_and_cancellation",
    "core/bulk_search.py": "bulk_search",
    "core/iterate_searches.py": "iterate_searches",
    "core/verify_webhook.py": "verify_webhook",
    "core/sign_webhook.py": "sign_webhook",
    "jobs/celery_job.py": "queue_job",
    "serverless/lambda_handler.py": "serverless",
    "testing_example.py": "testing",
}


def main() -> int:
    """Run every runnable example and report each failure."""
    if not EXAMPLES_PYTHON.is_file():
        sys.stderr.write("examples/.venv is missing: run `cd examples && uv sync --locked`\n")
        return 2
    failures = 0
    for path, name in RUNNABLE.items():
        command = [
            str(EXAMPLES_PYTHON),
            str(RUNNER),
            "--server",
            str(SERVER),
            "--name",
            name,
            path,
        ]
        if name in {"verify_webhook", "sign_webhook", "testing"}:
            command = [
                str(EXAMPLES_PYTHON),
                str(RUNNER),
                "--no-server",
                "--name",
                name,
                path,
            ]
        completed = subprocess.run(  # noqa: S603 - fixed example paths
            command, cwd=EXAMPLES, capture_output=True, text=True, check=False
        )
        if completed.returncode != 0:
            failures += 1
            sys.stderr.write(f"FAIL {path}: {completed.stdout}{completed.stderr}\n")
        else:
            sys.stdout.write(f"ok {path}\n")
    sys.stdout.write(f"{len(RUNNABLE) - failures}/{len(RUNNABLE)} examples passed\n")
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
