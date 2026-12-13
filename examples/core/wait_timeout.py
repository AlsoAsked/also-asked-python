# snippet:start wait_timeout helper.waitForSearch
"""A wait bound raises SearchWaitTimeoutError; resume waiting with the same search ID."""

import alsoasked
from alsoasked import AlsoAskedClient

with AlsoAskedClient.from_env() as client:
    search = client.start_search(["When to plant out broad beans?"])
    try:
        # Production: wait_timeout=1200; with 0 it reads the search once, then raises if running.
        search = client.wait_for_search(search.id, wait_timeout=0)
    except alsoasked.SearchWaitTimeoutError as error:
        print(f"Still running: {error.search_id}")
        if error.search_id is None:
            raise
        search = client.wait_for_search(error.search_id)
    print(f"Search {search.id}: {search.status}")
# snippet:end
