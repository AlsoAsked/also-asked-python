"""Sandbox smoke suite (plan section 4.6).

Runs on push to ``main`` and in the release verify job. Reads the rate-limit and credit thresholds
first; on a push, below a threshold it skips, and in a release verify job it fails. Exact request
counts are asserted for ``[server_error]``, ``[unexpected_error]`` and ``[rate_limit]``; the replay,
402, ``[error]``, ``[no_results]``, ``[delay N]`` and ``[timeout]`` cases run as well. It never
prints response bodies and never touches production.

Usage:
    uv run --locked python tools/sandbox_smoke.py [--release]
"""

import argparse
import os
import sys
import uuid

import httpx2

from alsoasked import (
    AlsoAskedClient,
    Environment,
    InsufficientCreditsError,
    RateLimitError,
    SearchOutcomeUnknownError,
    ServerError,
)

MIN_CREDITS = 40
MIN_RATE_REMAINING = 40
TERMS = ["alsoasked sandbox smoke", "when to plant broad beans"]


class CountingClient:
    """An httpx2 client that counts requests while the SDK uses it."""

    def __init__(self) -> None:
        """Create the counting transport."""
        self.count = 0
        self._http = httpx2.Client(
            transport=httpx2.HTTPTransport(),
            event_hooks={"request": [self._on_request]},
        )

    def _on_request(self, request: httpx2.Request) -> None:
        self.count += 1

    def reset(self) -> None:
        """Zero the counter."""
        self.count = 0

    def close(self) -> None:
        """Close the underlying HTTP client."""
        self._http.close()


def _client(key: str, **kwargs: object) -> AlsoAskedClient:
    return AlsoAskedClient(
        key,
        environment=Environment.SANDBOX,
        max_retry_wait=0,
        **kwargs,  # pyright: ignore[reportArgumentType]
    )


def _expect(condition: bool, message: str) -> None:
    if not condition:
        msg = f"smoke assertion failed: {message}"
        raise AssertionError(msg)


def main() -> int:
    """Run the smoke suite, or skip on a push when the thresholds are too low."""
    parser = argparse.ArgumentParser(description=__doc__)
    _ = parser.add_argument(
        "--release",
        action="store_true",
        help="fail instead of skip when the key or thresholds are unavailable",
    )
    args = parser.parse_args()
    key = os.environ.get("ALSOASKED_API_KEY") or os.environ.get("ALSOASKED_SANDBOX_KEY")
    if not key:
        if args.release:
            sys.stderr.write("ALSOASKED_API_KEY is required in a release verify job\n")
            return 1
        sys.stdout.write("no sandbox key; skipping the smoke suite\n")
        return 0

    with _client(key) as account_client:
        account = account_client.get_account()
        rate = account.meta.rate_limit if account.meta else None
        remaining = rate.remaining if rate is not None else MIN_RATE_REMAINING
        credit_balance = account.credits
        sys.stdout.write(
            f"sandbox account reachable; credits={credit_balance} rate_remaining={remaining}\n"
        )
        if credit_balance < MIN_CREDITS or remaining < MIN_RATE_REMAINING:
            message = (
                f"sandbox thresholds too low: credits={credit_balance} (need {MIN_CREDITS}), "
                f"rate remaining={remaining} (need {MIN_RATE_REMAINING})"
            )
            if args.release:
                sys.stderr.write(message + "\n")
                return 1
            sys.stdout.write("skipping: " + message + "\n")
            return 0

    counting = CountingClient()
    try:
        with _client(key, http_client=counting._http) as client:
            _smoke_searches(client, counting)
    finally:
        counting.close()
    sys.stdout.write("sandbox smoke suite passed\n")
    return 0


def _smoke_searches(client: AlsoAskedClient, counting: CountingClient, key: str) -> None:
    # [server_error]: 3 POSTs with the same key, then ServerError.
    counting.reset()
    key = str(uuid.uuid4())
    try:
        client.start_search("[server_error]", idempotency_key=key)
        raise AssertionError("expected ServerError")
    except ServerError as error:
        _expect(error.idempotency_key == key, "server_error carries the key")
    _expect(counting.count == 3, f"[server_error] sent {counting.count} requests, expected 3")

    # [unexpected_error]: 3 POSTs with the same key, then SearchOutcomeUnknownError.
    counting.reset()
    key = str(uuid.uuid4())
    try:
        client.start_search("[unexpected_error]", idempotency_key=key)
        raise AssertionError("expected SearchOutcomeUnknownError")
    except SearchOutcomeUnknownError as error:
        _expect(error.idempotency_key == key, "outcome-unknown carries the key")
    _expect(counting.count == 3, f"[unexpected_error] sent {counting.count} requests, expected 3")

    # [rate_limit]: 3 POSTs, then RateLimitError; one request with maxRetries or maxRetryWait 0.
    counting.reset()
    try:
        client.start_search("[rate_limit]")
        raise AssertionError("expected RateLimitError")
    except RateLimitError:
        pass
    _expect(counting.count == 3, f"[rate_limit] sent {counting.count} requests, expected 3")
    for kwargs in ({"max_retries": 0}, {"max_retry_wait": 0}):
        counting.reset()
        with _client(key, http_client=counting._http, **kwargs) as one:
            try:
                one.start_search("[rate_limit]")
                raise AssertionError("expected RateLimitError")
            except RateLimitError:
                pass
        _expect(counting.count == 1, f"[rate_limit] {kwargs} sent {counting.count} requests")

    # Replay: start_search with a stored key, then perform_search with the same key.
    counting.reset()
    key = str(uuid.uuid4())
    started = client.start_search(TERMS, idempotency_key=key)
    replayed = client.perform_search(TERMS, idempotency_key=key)
    _expect(replayed.id == started.id, "replay returns the same search")
    _expect(replayed.meta is not None and replayed.meta.replayed, "replay is marked replayed")

    # The free 402: 251 terms at depth 3, one request, InsufficientCreditsError.
    counting.reset()
    try:
        client.start_search([f"smoke term {index}" for index in range(251)], depth=3)
        raise AssertionError("expected InsufficientCreditsError")
    except InsufficientCreditsError:
        pass
    _expect(counting.count == 1, f"402 case sent {counting.count} requests, expected 1")

    # The search-status terms and the wait helper.
    for term in ("[error]", "[no_results]", "[delay 1]"):
        client.start_search(term)
    started = client.start_search("[timeout]")
    waited = client.wait_for_search(started.id, wait_timeout=120)
    _expect(waited.is_complete, "[timeout] eventually completes")

    # The iterator stops after a few pages and never asserts total.
    seen = 0
    for summary in client.iterate_searches(count=100):
        _ = summary
        seen += 1
        if seen >= 2:
            break


if __name__ == "__main__":
    raise SystemExit(main())
