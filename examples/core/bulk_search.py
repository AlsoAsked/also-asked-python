# snippet:start bulk_search op.performSearch helper.waitForSearch
"""Perform about 1,000 terms in batches, and stop at a rate limit longer than the SDK waits out."""

import alsoasked
from alsoasked import AlsoAskedClient

terms = [f"how to grow broad beans {number}" for number in range(1000)]
batch_size = 100
with AlsoAskedClient.from_env() as client:
    for start in range(0, len(terms), batch_size):
        batch = terms[start : start + batch_size]
        try:
            search = client.start_search(batch, notify_webhooks=False)
            completed = client.wait_for_search(search.id, wait_timeout=300)
        except alsoasked.RateLimitError as error:
            print(f"Rate limited at batch {start // batch_size}; retry after {error.retry_after}")
            break
        print(f"Batch {start // batch_size}: {completed.id} {completed.status}")
        if completed.meta is not None and completed.meta.rate_limit is not None:
            print(f"  {completed.meta.rate_limit.remaining} requests left")
# snippet:end
