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
except alsoasked.AuthenticationError as error:
    print(f"Check ALSOASKED_API_KEY: {ids(error)}")
except alsoasked.InsufficientPlanError as error:
    print(f"The plan has no API access: {ids(error)}")
except alsoasked.InsufficientCreditsError as error:
    print(f"Not enough credits ({error.credits} left): {ids(error)}")
except alsoasked.BadRequestError as error:
    print(f"The server couldn't read the request: {ids(error)}")
except alsoasked.NotFoundError as error:
    print(f"The search isn't in the search history: {ids(error)}")
except alsoasked.UnknownEndpointError as error:
    print(f"Include /v1.1 in the base URL: {ids(error)}")
except alsoasked.MethodNotAllowedError as error:
    print(f"The endpoint allows {error.allow}: {ids(error)}")
except alsoasked.ValidationError as error:
    for field_error in error.field_errors:
        print(f"{field_error.field}: {field_error.message}")
except alsoasked.IdempotencyKeyMismatchError as error:
    print(f"The key {error.idempotency_key} was used for another search: {ids(error)}")
except alsoasked.RateLimitError as error:
    print(f"Rate limited; retry after {error.retry_after} seconds: {ids(error)}")
except alsoasked.ServerError as error:
    print(f"The API failed; no search was charged: {ids(error)}")
except alsoasked.APIError as error:
    print(f"HTTP {error.status_code} ({error.type}): {error.body_excerpt} {ids(error)}")
except alsoasked.UnexpectedResponseError as error:
    print(f"Unexpected HTTP {error.status_code} to {error.location}: {ids(error)}")
except alsoasked.APITimeoutError as error:
    print(f"Timed out after {error.attempts} attempts: {ids(error)}")
except alsoasked.APIConnectionError as error:
    print(f"No response after {error.attempts} attempts: {error.__cause__!r} {ids(error)}")
except alsoasked.SearchOutcomeUnknownError as error:
    print(f"Resend with the same terms and key {error.idempotency_key} by {error.retry_before}")
except alsoasked.SearchWaitTimeoutError as error:
    print(f"Search {error.search_id} is still running; call wait_for_search again")
except alsoasked.SearchDeletedError as error:
    print(f"Search {error.search_id} was deleted: {ids(error)}")
except alsoasked.AlsoAskedError as error:  # The default arm: a class added in a later version.
    print(f"{type(error).__name__}: {error.message} {ids(error)}")
# snippet:end
