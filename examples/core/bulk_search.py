# snippet:start bulk_search op.startSearch helper.waitForSearch
"""Perform about 1,000 terms in batches, and stop at a rate limit longer than the SDK waits out."""

import alsoasked
from alsoasked import AlsoAskedClient, Search


def start_batch(client: AlsoAskedClient, batch: list[str]) -> Search:
    """Start one batch; after an unknown outcome, send it once more with the same key, so it can't start twice."""
    try:
        return client.start_search(batch, notify_webhooks=False)
    except alsoasked.SearchOutcomeUnknownError as error:
        return client.start_search(
            batch, notify_webhooks=False, idempotency_key=error.idempotency_key
        )


terms = [f"how to grow broad beans {number}" for number in range(1000)]
batch_size = 100
still_running: list[str] = []
with AlsoAskedClient.from_env() as client:
    for start in range(0, len(terms), batch_size):
        number = start // batch_size
        try:
            started = start_batch(client, terms[start : start + batch_size])
        except alsoasked.RateLimitError as error:
            print(
                f"Rate limited at batch {number}; start again from it after {error.retry_after} seconds"
            )
            break
        try:
            search = client.wait_for_search(started.id)
        except alsoasked.SearchWaitTimeoutError:
            # The batch is still running: keep its ID, and get it later with get_search().
            still_running.append(started.id)
            continue
        print(f"Batch {number}: {search.id} {search.status}")
        if search.meta is not None and search.meta.rate_limit is not None:
            print(f"  {search.meta.rate_limit.remaining} requests left")
if still_running:
    print(f"Still running: {', '.join(still_running)}")
# snippet:end
