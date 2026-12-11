"""Perform a search with a language, a region and a depth."""

# snippet:start search_options op.performSearch
from alsoasked import AlsoAskedClient, Language, Region

with AlsoAskedClient.from_env() as client:
    search = client.perform_search(
        ["When to plant out broad beans?", "How to grow broad beans?"],
        language=Language.EN,
        region=Region.GB,
        depth=3,
    )
print(f"Search {search.id}: {search.status}")
# snippet:end
