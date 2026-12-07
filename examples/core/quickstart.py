# snippet:start quickstart ctor.fromEnv op.performSearch helper.Search.isComplete helper.Search.isDeleted helper.Query.isSuccess helper.Query.resultsDepthFirst
from alsoasked import AlsoAskedClient

with AlsoAskedClient.from_env() as client:
    search = client.perform_search(["how to grow broad beans"])
for query in search.queries:
    print(query.term)
    if query.is_success:
        for result in query.results_depth_first():
            print(f"  {result.question}")
    else:
        print(f"  {query.status}")
if search.meta is not None:
    print(f"Credits left: {search.meta.credits}")
# snippet:end
