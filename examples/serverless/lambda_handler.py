# snippet:start serverless op.startSearch
"""A Lambda-style handler: no retry wait, a deadline per call, the caller's idempotency key, and results by webhook."""

import json
from typing import cast

import alsoasked
from alsoasked import AlsoAskedClient


def handler(event: dict[str, object], context: object) -> dict[str, object]:
    """Start a search with the caller's idempotency key, and let the webhook carry the result."""
    _ = context
    body = cast("dict[str, object]", json.loads(str(event.get("body") or "{}")))
    terms_value = body.get("terms", ["When to plant out broad beans?"])
    terms = (
        [str(term) for term in cast("list[object]", terms_value)]
        if isinstance(terms_value, list)
        else [str(terms_value)]
    )
    headers = cast("dict[str, str]", event.get("headers") or {})
    # A caller that sends the request again sends the same key, so a retry can't start a second search.
    key = next(
        (value for name, value in headers.items() if name.lower() == "idempotency-key"), None
    )
    # A function shouldn't sleep through a rate-limit wait: raise at once and answer 429.
    with AlsoAskedClient.from_env(max_retry_wait=0) as client:
        key = key or client.new_idempotency_key()
        try:
            search = client.start_search(
                terms, notify_webhooks=True, idempotency_key=key, deadline=10
            )
        except alsoasked.InvalidArgumentError as error:
            return {"statusCode": 400, "body": error.message}
        except alsoasked.RateLimitError as error:
            return {"statusCode": 429, "body": str(error.retry_after)}
        except alsoasked.SearchOutcomeUnknownError:
            # The search may exist: the caller sends the same request again with this key.
            return {
                "statusCode": 503,
                "headers": {"Idempotency-Key": key},
                "body": "Send the request again.",
            }
        except alsoasked.AlsoAskedError as error:
            return {"statusCode": 500, "body": error.message}
    return {"statusCode": 202, "headers": {"Idempotency-Key": key}, "body": search.id}


if __name__ == "__main__":
    print(handler({"headers": {"Idempotency-Key": "lambda-example-request-1"}}, None))
# snippet:end
