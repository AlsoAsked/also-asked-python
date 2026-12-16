"""The catches worth handling separately, with a fallback for every other error."""

# snippet:start handle_errors op.performSearch
import alsoasked
from alsoasked import AlsoAskedClient


def ids(error: alsoasked.AlsoAskedError) -> str:
    return f"request ID {error.request_id}, Ray ID {error.ray_id}, retryable {error.retryable}"


terms = ["how to grow broad beans"]
try:
    with AlsoAskedClient.from_env() as client:
        search = client.perform_search(terms)
        print(f"Search {search.id} is {search.status}")
except alsoasked.ConfigurationError as error:
    print(f"Fix the configuration: {error.message}")
except alsoasked.InvalidArgumentError as error:
    print(f"Fix the argument {error.argument}: {error.message}")
except alsoasked.ValidationError as error:
    for field_error in error.field_errors:
        print(f"{field_error.field}: {field_error.message}")
except alsoasked.RateLimitError as error:
    print(f"Rate limited; retry after {error.retry_after} seconds: {ids(error)}")
except alsoasked.APIError as error:
    print(f"HTTP {error.status_code} ({error.type}): {error.body_excerpt} {ids(error)}")
except alsoasked.SearchOutcomeUnknownError as error:
    print(f"Resend with the same terms and key {error.idempotency_key} by {error.retry_before}")
except alsoasked.AlsoAskedError as error:  # The default arm: a class added in a later version.
    print(f"{type(error).__name__}: {error.message} {ids(error)}")
# snippet:end
