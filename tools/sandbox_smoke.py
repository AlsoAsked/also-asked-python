"""Sandbox smoke suite: runs only when ALSOASKED_SANDBOX_KEY is present (plan section 4.6).

The key is an environment secret in CI; locally the suite skips without it. It never prints response
bodies and never touches production.

Usage:
    uv run --locked python tools/sandbox_smoke.py
"""

import os
import sys

from alsoasked import AlsoAskedClient, Environment


def main() -> int:
    """Run the free smoke checks, or skip when no sandbox key is configured."""
    key = os.environ.get("ALSOASKED_SANDBOX_KEY")
    if not key:
        sys.stdout.write("ALSOASKED_SANDBOX_KEY isn't set; skipping the sandbox smoke suite\n")
        return 0
    with AlsoAskedClient(
        key, environment=Environment.SANDBOX, max_retry_wait=0, max_retries=0
    ) as client:
        account = client.get_account()
        sys.stdout.write(f"sandbox account reachable; credits={account.credits}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
