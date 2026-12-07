# snippet:start timeouts_and_cancellation op.performSearch
"""Bound a call with a request timeout, and keep the generated key after a cancel."""

import alsoasked
from alsoasked import AlsoAskedClient

# request_timeout 1 s against headers at 2 s would time out (production: the default).
with AlsoAskedClient.from_env(request_timeout=1, max_retries=0) as client:
    key = client.new_idempotency_key()
    print("Created the key before the call")
    search = client.perform_search(["When to plant out broad beans?"], idempotency_key=key)
    print(f"Search {search.id}: {search.status}")
    try:
        client.perform_search(["When to plant out broad beans?"], idempotency_key=key, deadline=30)
    except alsoasked.AlsoAskedError as error:
        print(f"{type(error).__name__}")
# snippet:end
