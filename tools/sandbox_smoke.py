"""Sandbox smoke suite.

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
from dataclasses import dataclass, field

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
# Budgets: 120 credits per SDK repo, 200 per 300 s per key. The account's live figures
# govern the skip; these are only the local floor when headers are absent.
MAX_PAGES = 2
EXPECTED_RETRIES = 3
TERMS = ["alsoasked sandbox smoke", "when to plant broad beans"]


@dataclass(slots=True)
class Counter:
    """Counts requests through an httpx2 event hook and keeps each response's status.

    Attributes:
        count: The requests sent so far.
        responses: The status and Retry-After of each response since the last reset.
        http: The client to inject.
    """

    count: int = 0
    responses: list[tuple[int, str | None]] = field(default_factory=list)
    http: httpx2.Client = field(init=False)

    def __post_init__(self) -> None:
        """Build the injected HTTP client."""
        self.http = httpx2.Client(
            transport=httpx2.HTTPTransport(),
            event_hooks={"request": [self._on_request], "response": [self._on_response]},
        )

    def _on_request(self, request: httpx2.Request) -> None:
        _ = request
        self.count += 1

    def _on_response(self, response: httpx2.Response) -> None:
        self.responses.append((response.status_code, response.headers.get("Retry-After")))

    def reset(self) -> None:
        """Zero the counter."""
        self.count = 0
        self.responses.clear()

    def close(self) -> None:
        """Close the underlying HTTP client."""
        self.http.close()


def _expect(condition: object, message: str) -> None:
    if not condition:
        msg = f"smoke assertion failed: {message}"
        raise AssertionError(msg)


def _client(
    key: str,
    *,
    http_client: httpx2.Client | None = None,
    max_retries: int = 2,
    max_retry_wait: float = 60.0,
) -> AlsoAskedClient:
    """Create a sandbox client with the suite's defaults.

    Args:
        key: The sandbox API key.
        http_client: An injected client for request counting.
        max_retries: Retries for the smoke cases.
        max_retry_wait: The longest 429 sleep.

    Returns:
        The client.
    """
    return AlsoAskedClient(
        key,
        environment=Environment.SANDBOX,
        max_retries=max_retries,
        max_retry_wait=max_retry_wait,
        http_client=http_client,
    )


def _check_error_terms(api_key: str, client: AlsoAskedClient, counter: Counter) -> None:
    counter.reset()
    key = str(uuid.uuid4())
    try:
        client.start_search("[server_error]", idempotency_key=key)
        msg = "expected ServerError"
        raise AssertionError(msg)
    except ServerError as error:
        _expect(error.idempotency_key == key, "server_error carries the key")
    _expect(
        counter.count == EXPECTED_RETRIES,
        f"[server_error] sent {counter.count} requests, expected 3",
    )

    counter.reset()
    key = str(uuid.uuid4())
    try:
        client.start_search("[unexpected_error]", idempotency_key=key)
        msg = "expected SearchOutcomeUnknownError"
        raise AssertionError(msg)
    except SearchOutcomeUnknownError as error:
        _expect(error.idempotency_key == key, "outcome-unknown carries the key")
    _expect(
        counter.count == EXPECTED_RETRIES,
        f"[unexpected_error] sent {counter.count} requests, expected 3",
    )

    counter.reset()
    try:
        client.start_search("[rate_limit]")
        msg = "expected RateLimitError"
        raise AssertionError(msg)
    except RateLimitError:
        pass
    _expect(
        counter.count == EXPECTED_RETRIES,
        f"[rate_limit] sent {counter.count} requests, expected 3; responses {counter.responses}",
    )
    for overrides in ({"max_retries": 0}, {"max_retry_wait": 0}):
        counter.reset()
        with _client(api_key, http_client=counter.http, **overrides) as one:
            try:
                one.start_search("[rate_limit]")
                msg = "expected RateLimitError"
                raise AssertionError(msg)
            except RateLimitError:
                pass
        _expect(counter.count == 1, f"[rate_limit] {overrides} sent {counter.count} requests")


def _check_replay(client: AlsoAskedClient) -> None:
    key = str(uuid.uuid4())
    started = client.start_search(TERMS, idempotency_key=key)
    replayed = client.perform_search(TERMS, idempotency_key=key)
    _expect(replayed.id == started.id, "replay returns the same search")
    _expect(replayed.meta is not None and replayed.meta.replayed, "replay is marked replayed")


def _check_free_402(client: AlsoAskedClient, counter: Counter) -> None:
    counter.reset()
    terms = [f"smoke term {index}" for index in range(251)]
    try:
        client.start_search(terms, depth=3)
        msg = "expected InsufficientCreditsError"
        raise AssertionError(msg)
    except InsufficientCreditsError:
        pass
    _expect(counter.count == 1, f"402 case sent {counter.count} requests, expected 1")


def _check_terms_and_iterator(client: AlsoAskedClient, slow_id: str) -> None:
    for term in ("[error]", "[no_results]", "[delay 1]"):
        client.start_search(term)
    for seen, _summary in enumerate(client.iterate_searches(count=100), start=1):
        if seen >= MAX_PAGES:
            break
    waited = client.wait_for_search(slow_id, wait_timeout=150)
    _expect(waited.is_complete, "[timeout] eventually completes")


def _threshold_skip(release: bool, credit_balance: int, remaining: int) -> int | None:  # noqa: FBT001
    if credit_balance >= MIN_CREDITS and remaining >= MIN_RATE_REMAINING:
        return None
    message = (
        f"sandbox thresholds too low: credits={credit_balance} (need {MIN_CREDITS}), "
        f"rate remaining={remaining} (need {MIN_RATE_REMAINING})"
    )
    if release:
        sys.stderr.write(message + "\n")
        return 1
    sys.stdout.write("skipping: " + message + "\n")
    return 0


def main() -> int:
    """Run the smoke suite, or skip on a push when the thresholds are too low.

    Returns:
        0 on success or a legitimate skip, 1 on failure.
    """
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
        rate = account.meta.rate_limit
        remaining = rate.remaining if rate is not None else MIN_RATE_REMAINING
        credit_balance = account.credits
        sys.stdout.write(
            f"sandbox account reachable; credits={credit_balance} rate_remaining={remaining}\n"
        )
    if credit_balance < MIN_CREDITS or remaining < MIN_RATE_REMAINING:
        skipped = _threshold_skip(args.release, credit_balance, remaining)
        return 0 if skipped is None else skipped

    counter = Counter()
    try:
        with _client(key, http_client=counter.http) as client:
            # [timeout] finishes 120 s after its POST, so it starts first and is waited for
            # last, with headroom for scheduling; the other checks run inside those 120 s.
            slow = client.start_search("[timeout]")
            _check_error_terms(key, client, counter)
            _check_replay(client)
            _check_free_402(client, counter)
            _check_terms_and_iterator(client, slow.id)
    finally:
        counter.close()
    sys.stdout.write("sandbox smoke suite passed\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
