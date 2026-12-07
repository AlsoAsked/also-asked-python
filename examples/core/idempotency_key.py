# snippet:start idempotency_key helper.newIdempotencyKey
"""Create the idempotency key before the call and keep it for safe retries."""

from alsoasked import AlsoAskedClient

with AlsoAskedClient.from_env() as client:
    key = client.new_idempotency_key()
    print("Stored the key with the job")
    search = client.perform_search(["When to plant out broad beans?"], idempotency_key=key)
    print(f"Search {search.id}: {search.status}")
# snippet:end
