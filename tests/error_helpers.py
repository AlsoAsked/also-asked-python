"""Test-only serialisation of an error's public fields, without its cause."""

import json

from alsoasked import APIError, AlsoAskedError


def error_json(error: AlsoAskedError) -> str:
    fields: dict[str, object] = {
        "class": type(error).__name__,
        "message": error.message,
        "retryable": error.retryable,
        "requestId": error.request_id,
        "rayId": error.ray_id,
        "credits": error.credits,
        "rateLimit": None
        if error.rate_limit is None
        else {
            "limit": error.rate_limit.limit,
            "remaining": error.rate_limit.remaining,
            "resetAt": error.rate_limit.reset_at.isoformat(),
        },
        "retryAfter": error.retry_after,
        "searchId": error.search_id,
    }
    if isinstance(error, APIError):
        fields.update(
            type=error.type,
            statusCode=error.status_code,
            requestIds=error.request_ids,
            rayIds=error.ray_ids,
            attempts=error.attempts,
            idempotencyKey=error.idempotency_key,
            contentType=error.content_type,
            bodyExcerpt=error.body_excerpt,
        )
    return json.dumps(fields, sort_keys=True, default=str)
