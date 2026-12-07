# snippet:start perform_search op.performSearch
"""Perform a search with every search input set."""

from alsoasked import AlsoAskedClient, Coordinates, Language, Region

with AlsoAskedClient.from_env() as client:
    search = client.perform_search(
        [
            "When to plant out broad beans?",
            "How to grow broad beans?",
            "When to harvest broad beans?",
        ],
        language=Language.EN,
        region=Region.GB,
        depth=3,
        fresh=False,
        notify_webhooks=True,
        coordinates=Coordinates(latitude=51.5072, longitude=-0.1276),
        idempotency_key=client.new_idempotency_key(),
    )
for query in search.queries:
    print(f"{query.term}: {query.status}")
    if query.is_success:
        for result in query.results_depth_first():
            print(f"  {result.question}")
# snippet:end
