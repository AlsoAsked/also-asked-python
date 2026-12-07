# snippet:start delete_search op.deleteSearch
"""Delete a search from the history."""

from alsoasked import AlsoAskedClient

SEARCH_ID = "9J1VrsN0ku2E6xW8M5Xh3zylpfZgIcba"

with AlsoAskedClient.from_env() as client:
    meta = client.delete_search(SEARCH_ID)
print(f"Deleted; request ID {meta.request_id}")
# snippet:end
