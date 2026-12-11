"""Create the idempotency key once, keep it with the job, and pass it each time the job runs."""

# snippet:start idempotency_key helper.newIdempotencyKey
from alsoasked import AlsoAskedClient

terms = ["When to plant out broad beans?"]
with AlsoAskedClient.from_env() as client:
    # Once, when you create the job. Store it with the job.
    key = client.new_idempotency_key()

    # Each time the job runs. A repeat returns the search the key created and doesn't charge again.
    search = client.perform_search(terms, idempotency_key=key)
print(f"Search {search.id}: {search.status}")
# snippet:end
