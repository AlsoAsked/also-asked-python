# snippet:start iterate_searches helper.iterateSearches
"""Iterate the whole history, sleeping for Retry-After and resuming after a rate-limit error."""

import time

import alsoasked
from alsoasked import AlsoAskedClient

# Production: leave max_retry_wait at its default; 0 raises at the first rate limit to show
# the resume below.
with AlsoAskedClient.from_env(max_retry_wait=0) as client:
    page = 1
    seen: set[str] = set()
    while True:
        try:
            for summary in client.iterate_searches(page=page, count=2):
                if summary.id not in seen:
                    seen.add(summary.id)
                    print(f"{summary.id}: {'deleted' if summary.is_deleted else summary.status}")
            break
        except alsoasked.RateLimitError as error:
            print(f"Rate limited; retry after {error.retry_after} seconds")
            if error.page is None:
                raise
            time.sleep(error.retry_after or 1)
            page = error.page
# snippet:end
