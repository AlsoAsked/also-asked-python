"""The few catches most code needs, ending with the base class."""

# snippet:start catch_errors op.performSearch
import alsoasked
from alsoasked import AlsoAskedClient

try:
    with AlsoAskedClient.from_env() as client:
        search = client.perform_search(["how to make cold brew"])
    print(f"Search {search.id} is complete")
except alsoasked.InsufficientCreditsError:
    print("Out of credits")
except alsoasked.RateLimitError as error:
    print(f"Rate limited; retry after {error.retry_after} seconds")
except alsoasked.ValidationError as error:
    for field_error in error.field_errors:
        print(f"{field_error.field}: {field_error.message}")
except alsoasked.AlsoAskedError as error:
    print(f"{error} (request ID {error.request_id})")
# snippet:end
