# snippet:start serverless op.startSearch
"""A Lambda-style handler: no retry wait, a deadline per call, and results by webhook."""

import json

import alsoasked
from alsoasked import AlsoAskedClient


def handler(event: dict[str, object], context: object) -> dict[str, object]:
    """Start a search and let the webhook carry the result."""
    _ = context
    body = json.loads(str(event.get("body", "{}")))
    terms_value: object = body.get("terms", ["When to plant out broad beans?"])
    terms: list[str] = (
        [str(item) for item in terms_value]  # pyright: ignore[reportUnknownVariableType, reportUnknownArgumentType]
        if isinstance(terms_value, list)
        else [str(terms_value)]
    )
    # A function shouldn't sleep through a rate-limit wait: raise at once and answer 429.
    with AlsoAskedClient.from_env(max_retry_wait=0) as client:
        try:
            search = client.start_search(terms, notify_webhooks=True, deadline=10)
        except alsoasked.RateLimitError as error:
            return {"statusCode": 429, "body": str(error.retry_after)}
        except alsoasked.AlsoAskedError as error:
            return {"statusCode": 500, "body": error.message}
    return {"statusCode": 202, "body": search.id}


if __name__ == "__main__":
    print(handler({}, None))
# snippet:end
