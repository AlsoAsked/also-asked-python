# snippet:start start_and_wait op.startSearch helper.waitForSearch
"""Start a search asynchronously, then wait for it with a bound."""

from alsoasked import AlsoAskedClient

with AlsoAskedClient.from_env() as client:
    pending = client.start_search(["When to plant out broad beans?"])
    print(f"Started {pending.id}")
    search = client.wait_for_search(pending.id, wait_timeout=120)
    print(f"{search.id}: {search.status}")
# snippet:end
