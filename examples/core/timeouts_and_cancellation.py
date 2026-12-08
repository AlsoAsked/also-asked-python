# snippet:start timeouts_and_cancellation op.performSearch
"""Bound a call with a request timeout, and resend with the key you generated before it."""

import alsoasked
from alsoasked import AlsoAskedClient

terms = ["When to plant out broad beans?"]
with AlsoAskedClient.from_env() as client:
    # Created before the call, so it survives a timeout or a cancel.
    key = client.new_idempotency_key()
    # Production: leave request_timeout at its default; 0.001 exercises the timeout path here.
    with AlsoAskedClient.from_env(request_timeout=0.001, max_retries=0) as impatient:
        try:
            impatient.perform_search(terms, idempotency_key=key)
        except alsoasked.SearchOutcomeUnknownError as error:
            print(f"Outcome unknown; the error carries the key: {error.idempotency_key == key}")
    search = client.perform_search(terms, idempotency_key=key)
    print(f"Search {search.id}: {search.status}")
# snippet:end
