# snippet:start list_searches op.listSearches helper.SearchSummary.isDeleted
"""List one page of search history and read the rate limit from its response."""

from alsoasked import AlsoAskedClient

with AlsoAskedClient.from_env() as client:
    page = client.list_searches(page=1, count=4)
    for summary in page.results:
        if summary.is_deleted:
            print(f"{summary.id}: deleted")
        else:
            print(f"{summary.id}: {summary.status} {summary.terms}")
    print(f"Page {page.page} of {page.total} searches")
    if page.meta.rate_limit is not None:
        print(f"Rate limit remaining: {page.meta.rate_limit.remaining}")
# snippet:end
