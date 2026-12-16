"""Turn what a call returned into the contract's normalised form, and compare it."""

from __future__ import annotations

import dataclasses
import datetime as dt
import enum
import re
from typing import Any

import alsoasked
from alsoasked._errors import AlsoAskedError


def normalise_value(value: Any) -> Any:
    """Dump an SDK value into the contract's camelCase normalised shape."""
    if isinstance(value, enum.Enum):
        return value.value
    if isinstance(value, alsoasked.Coordinates):
        return {"latitude": value.latitude, "longitude": value.longitude}
    if isinstance(value, alsoasked.Search):
        return {
            "id": value.id,
            "language": value.language,
            "region": value.region,
            "coordinates": None
            if value.coordinates is None
            else {"latitude": value.coordinates.latitude, "longitude": value.coordinates.longitude},
            "status": value.status,
            "deleted": value.deleted,
            "depth": value.depth,
            "cached": value.cached,
            "createdAt": _time(value.created_at),
            "updatedAt": _time(value.updated_at),
            "cachedAt": _time(value.cached_at),
            "queries": [normalise_value(query) for query in value.queries],
            "isComplete": value.is_complete,
            "isDeleted": value.is_deleted,
            "resultsDepthFirst": [
                list(position)
                for query in value.queries
                for position in result_positions(query.results)
            ],
        }
    if isinstance(value, alsoasked.SearchSummary):
        return {
            "id": value.id,
            "language": value.language,
            "region": value.region,
            "coordinates": None
            if value.coordinates is None
            else {"latitude": value.coordinates.latitude, "longitude": value.coordinates.longitude},
            "status": value.status,
            "deleted": value.deleted,
            "depth": value.depth,
            "cached": value.cached,
            "createdAt": _time(value.created_at),
            "updatedAt": _time(value.updated_at),
            "cachedAt": _time(value.cached_at),
            "terms": list(value.terms),
            "isDeleted": value.is_deleted,
        }
    if isinstance(value, alsoasked.SearchPage):
        return {
            "results": [normalise_value(item) for item in value.results],
            "total": value.total,
            "page": value.page,
        }
    if isinstance(value, alsoasked.Account):
        return {
            "id": value.id,
            "name": value.name,
            "email": value.email,
            "planType": value.plan_type,
            "credits": value.credits,
            "planCredits": value.plan_credits,
            "payAsYouGoCredits": value.pay_as_you_go_credits,
            "creditsResetAt": _time(value.credits_reset_at),
            "registeredAt": _time(value.registered_at),
        }
    if isinstance(value, alsoasked.Query):
        return {
            "term": value.term,
            "status": value.status,
            "languageFallback": value.language_fallback,
            "regionFallback": value.region_fallback,
            "results": [normalise_value(result) for result in value.results],
            "isSuccess": value.is_success,
            "resultsDepthFirst": [list(position) for position in result_positions(value.results)],
        }
    if isinstance(value, alsoasked.Result):
        return {
            "question": value.question,
            "position": list(value.position),
            "answerExcerpt": value.answer_excerpt,
            "answerHref": value.answer_href,
            "answerPageTitle": value.answer_page_title,
            "aiOverview": value.ai_overview,
            "aiOverviewHrefs": list(value.ai_overview_hrefs),
            "aiOverviewPageTitles": list(value.ai_overview_page_titles),
            "results": [normalise_value(child) for child in value.results],
            "resultsDepthFirst": [list(position) for position in result_positions(value.results)],
        }
    if isinstance(value, alsoasked.ResponseMeta):
        return {
            "requestId": value.request_id,
            "rayId": value.ray_id,
            "credits": value.credits,
            "rateLimit": None
            if value.rate_limit is None
            else {
                "limit": value.rate_limit.limit,
                "remaining": value.rate_limit.remaining,
                "resetAt": _time(value.rate_limit.reset_at),
            },
            "idempotencyKey": value.idempotency_key,
            "replayed": value.replayed,
        }
    if isinstance(value, alsoasked.WebhookEvent):
        return {
            "eventId": value.event_id,
            "format": value.format,
            "type": value.type,
            "environment": value.environment,
            "search": normalise_value(value.search),
        }
    if dataclasses.is_dataclass(value):
        return {
            camel(field.name): normalise_value(getattr(value, field.name))
            for field in dataclasses.fields(value)
        }
    if isinstance(value, dt.datetime):
        return rfc3339(value)
    if isinstance(value, (list, tuple)):
        return [normalise_value(item) for item in value]
    if isinstance(value, dict):
        return {key: normalise_value(item) for key, item in value.items()}
    return value


def result_positions(results: tuple[alsoasked.Result, ...]) -> list[list[int]]:
    out: list[list[int]] = []
    for result in results:
        out.append(list(result.position))
        out.extend(result_positions(result.results))
    return out


def camel(name: str) -> str:
    head, *tail = name.split("_")
    return head + "".join(part.title() for part in tail)


def camel_to_snake(name: str) -> str:
    return re.sub(r"(?<!^)(?=[A-Z])", "_", name).lower()


def rfc3339(value: dt.datetime) -> str:
    """Return a time in UTC with ``Z``, truncated to milliseconds, without trailing zeros."""
    moment = value.astimezone(dt.UTC)
    text = (
        f"{moment.year:04d}-{moment.month:02d}-{moment.day:02d}"
        f"T{moment.hour:02d}:{moment.minute:02d}:{moment.second:02d}"
    )
    millis = moment.microsecond // 1000
    if millis:
        text += f".{millis:03d}".rstrip("0")
    return text + "Z"


def _time(value: dt.datetime | None) -> str | None:
    return None if value is None else rfc3339(value)


def normalise_error(error: BaseException) -> dict[str, Any]:
    if not isinstance(error, AlsoAskedError):
        return {"class": type(error).__name__, "message": str(error)}
    class_name = type(error).__name__
    class_name = {
        "APIError": "ApiError",
        "APIConnectionError": "ApiConnectionError",
        "APITimeoutError": "ApiTimeoutError",
    }.get(class_name, class_name)
    out: dict[str, Any] = {
        "class": class_name,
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
            "resetAt": rfc3339(error.rate_limit.reset_at),
        },
        "retryAfter": error.retry_after,
        "searchId": error.search_id,
    }
    for name in (
        "type",
        "status_code",
        "request_ids",
        "ray_ids",
        "attempts",
        "idempotency_key",
        "content_type",
        "body_excerpt",
        "field_errors",
        "page",
        "search_inputs",
        "first_sent_at",
        "retry_before",
        "last_search",
        "reason",
        "allow",
        "location",
        "argument",
    ):
        if hasattr(error, name):
            value = getattr(error, name)
            if name == "field_errors":
                value = [{"field": item.field, "message": item.message} for item in value]
            elif name == "search_inputs":
                value = {
                    "terms": list(value.terms),
                    "language": value.language,
                    "region": value.region,
                    "depth": value.depth,
                    "fresh": value.fresh,
                    "notifyWebhooks": value.notify_webhooks,
                    "coordinates": normalise_value(value.coordinates),
                }
            elif name in {"first_sent_at", "retry_before"}:
                value = rfc3339(value)
            elif name == "last_search":
                value = normalise_value(value)
            elif name in {"request_ids", "ray_ids"}:
                value = list(value)
            out[camel(name)] = value
    if class_name == "IdempotencyKeyMismatchError":
        # The contract represents the absence of an `errors` member as an empty list.
        out.setdefault("fieldErrors", [])
    return out
