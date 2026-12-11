# snippet:start quickstart ctor.fromEnv op.performSearch helper.Search.isComplete helper.Search.isDeleted helper.Query.isSuccess helper.Query.resultsDepthFirst
from alsoasked import AlsoAskedClient

with AlsoAskedClient.from_env() as client:
    search = client.perform_search(["how to brew coffee"], language="en", region="gb")
for query in search.queries:
    print(query.term)
    if not query.is_success:
        print(f"  status: {query.status}")
    for result in query.results_depth_first():
        print(f"  {result.question}")
if search.meta is not None:
    print(f"Credits left: {search.meta.credits}")
# snippet:end
