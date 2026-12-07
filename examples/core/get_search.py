# snippet:start get_search op.getSearch helper.Search.resultsDepthFirst helper.Result.resultsDepthFirst
"""Get one search and print every question depth-first."""

from alsoasked import AlsoAskedClient

SEARCH_ID = "9J1VrsN0ku2E6xW8M5Xh3zylpfZgIcba"

with AlsoAskedClient.from_env() as client:
    search = client.get_search(SEARCH_ID)
for query in search.queries:
    for result in query.results_depth_first():
        print(result.question)
# snippet:end
