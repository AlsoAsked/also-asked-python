"""Turn what a call returned into the contract's normalised form, and compare it."""

from __future__ import annotations

import dataclasses
import datetime as dt
import enum
import re
from typing import Any, cast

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
            "createdAt": value.created_at,
            "updatedAt": value.updated_at,
            "cachedAt": value.cached_at,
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
            "createdAt": value.created_at,
            "updatedAt": value.updated_at,
            "cachedAt": value.cached_at,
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
            "creditsResetAt": value.credits_reset_at,
            "registeredAt": value.registered_at,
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
                "resetAt": value.rate_limit.reset_at,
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


def match(actual: Any, expected: Any) -> bool:
    if expected == "$any":
        return True
    if expected == "$absent":
        return actual is None
    if expected == "$uuid4":
        return (
            isinstance(actual, str)
            and re.fullmatch(
                r"[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}",
                actual,
            )
            is not None
        )
    if isinstance(expected, dict):
        if not isinstance(actual, dict):
            return False
        return all(
            match(actual.get(key), value) if key in actual else value == "$absent"
            for key, value in expected.items()
        )
    if isinstance(expected, list):
        return (
            isinstance(actual, list)
            and len(actual) == len(expected)
            and all(match(a, e) for a, e in zip(actual, expected, strict=True))
        )
    if isinstance(expected, bool):
        return type(actual) is bool and actual == expected
    if isinstance(expected, (int, float)):
        if isinstance(actual, bool) or not isinstance(actual, (int, float)):
            return False
        return float(actual) == float(expected)
    if isinstance(actual, dt.datetime):
        return rfc3339(actual) == cast("str", expected)
    return cast("bool", actual == expected)


def missing(actual: Any, expected: Any, path: str = "value") -> list[str]:
    out: list[str] = []
    if isinstance(expected, dict) and isinstance(actual, dict) and "meta" in actual:
        actual = {key: value for key, value in actual.items() if key != "meta"}
    if match(actual, expected):
        return out
    if isinstance(expected, dict) and isinstance(actual, dict):
        for key, value in expected.items():
            if key not in actual:
                if value != "$absent":
                    out.append(f"{path}.{key} missing")
            else:
                out.extend(missing(actual[key], value, f"{path}.{key}"))
    elif isinstance(expected, list) and isinstance(actual, list):
        if len(actual) != len(expected):
            out.append(f"{path} length {len(actual)} != {len(expected)}")
        for index, (a, e) in enumerate(zip(actual, expected, strict=False)):
            out.extend(missing(a, e, f"{path}[{index}]"))
    else:
        out.append(f"{path}: {actual!r} != {expected!r}")
    return out
