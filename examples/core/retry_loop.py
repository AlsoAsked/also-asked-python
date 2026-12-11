# snippet:start retry_loop op.performSearch
"""A caller's own retry loop, with the key created once outside it."""

import time

import alsoasked
from alsoasked import AlsoAskedClient

terms = ["When to plant out broad beans?"]
# The loop below does the retrying, so the client's own retries are off.
with AlsoAskedClient.from_env(max_retries=0) as client:
    key = client.new_idempotency_key()
    search = None
    for attempt in range(3):
        try:
            search = client.perform_search(terms, idempotency_key=key)
            break
        except alsoasked.SearchOutcomeUnknownError:
            if attempt == 2:
                raise
            print(f"Attempt {attempt + 1} had an unknown outcome; resending with the same key")
            time.sleep(2**attempt)
        except alsoasked.APIError as error:
            if not error.retryable or attempt == 2:
                raise
            print(f"Attempt {attempt + 1} failed; retryable={error.retryable}")
            time.sleep(2**attempt)
    if search is not None:
        print(f"Search {search.id}: {search.status}")
# snippet:end
