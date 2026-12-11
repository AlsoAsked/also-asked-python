# snippet:start safe_resend op.performSearch
"""Resend an ambiguous POST with the same key and inputs after SearchOutcomeUnknownError."""

import alsoasked
from alsoasked import AlsoAskedClient

terms = ["When to plant out broad beans?"]
# Production: leave max_retries at its default; 0 shows the unknown outcome at once.
with AlsoAskedClient.from_env(max_retries=0) as client:
    try:
        search = client.perform_search(terms)
    except alsoasked.SearchOutcomeUnknownError as error:
        print("Outcome unknown; resending with the same key")
        search = client.perform_search(
            error.search_inputs.terms,
            language=error.search_inputs.language,
            region=error.search_inputs.region,
            depth=error.search_inputs.depth,
            fresh=error.search_inputs.fresh,
            notify_webhooks=error.search_inputs.notify_webhooks,
            coordinates=error.search_inputs.coordinates,
            idempotency_key=error.idempotency_key,
        )
    print(f"Search {search.id}: {search.status}")
# snippet:end
