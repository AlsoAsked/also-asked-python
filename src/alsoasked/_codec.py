"""Wire decoding shared by the clients and webhook verification (plan sections 2.4 and 2.11).

Unknown fields are ignored. A missing or null non-nullable field takes the manifest's default;
``id`` is the one field whose absence makes decoding fail.
"""

import copy
import dataclasses
import datetime as dt
import json
from typing import cast

from alsoasked._enums import WebhookFormat
from alsoasked._models import (
    Account,
    Coordinates,
    FieldError,
    Query,
    ResponseMeta,
    Result,
    Search,
    SearchPage,
    SearchSummary,
    WebhookEvent,
)

EPOCH = dt.datetime(1970, 1, 1, tzinfo=dt.UTC)


class DecodeError(Exception):
    """A complete response body that doesn't decode to the model the call needs."""


def parse_datetime(value: object, *, default: dt.datetime | None = None) -> dt.datetime | None:
    """Parse an RFC 3339 timestamp, returning ``default`` for a missing or unusable value.

    Args:
        value: The wire value to parse.
        default: What to return for a missing or unusable value.

    Returns:
        The parsed time, or ``default`` for a missing or unusable value.
    """
    if not isinstance(value, str):
        return default
    try:
        parsed = dt.datetime.fromisoformat(value)
    except ValueError:
        return default
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=dt.UTC)
    return parsed


def _text(value: object, default: str = "") -> str:
    return value if isinstance(value, str) else default


def _optional_text(value: object) -> str | None:
    return value if isinstance(value, str) else None


def _integer(value: object, default: int = 0) -> int:
    # bool is an int, but a wire boolean in an integer field decodes to the default instead.
    return value if isinstance(value, int) and not isinstance(value, bool) else default


def _boolean(value: object, default: bool | None = False) -> bool | None:
    return value if isinstance(value, bool) else default


def _number(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    return float(value)


JsonObject = dict[str, object]


def _list(value: object) -> list[object]:
    return cast("list[object]", value) if isinstance(value, list) else []


def _object(value: object) -> JsonObject:
    return cast("JsonObject", value) if isinstance(value, dict) else {}


def decode_result(wire: object) -> Result:
    """Decode one result, ignoring unknown fields at every level.

    Args:
        wire: The decoded JSON object, as the API sent it.

    Returns:
        The result, with its nested results.
    """
    data = _object(wire)
    return Result(
        question=_text(data.get("question")),
        position=tuple(_integer(item) for item in _list(data.get("position"))),
        answer_excerpt=_optional_text(data.get("answer_excerpt")),
        answer_href=_optional_text(data.get("answer_href")),
        answer_page_title=_optional_text(data.get("answer_page_title")),
        ai_overview=_boolean(data.get("ai_overview"), False) is True,
        ai_overview_hrefs=tuple(_text(item) for item in _list(data.get("ai_overview_hrefs"))),
        ai_overview_page_titles=tuple(
            _text(item) for item in _list(data.get("ai_overview_page_titles"))
        ),
        results=tuple(decode_result(item) for item in _list(data.get("results"))),
    )


def decode_query(wire: object) -> Query:
    """Decode one query; status and results are independent.

    Args:
        wire: The decoded JSON object, as the API sent it.

    Returns:
        The query and its results.
    """
    data = _object(wire)
    status = _text(data.get("status"))
    return Query(
        term=_text(data.get("term")),
        status=status,
        language_fallback=_boolean(data.get("language_fallback"), None),
        region_fallback=_boolean(data.get("region_fallback"), None),
        results=tuple(decode_result(item) for item in _list(data.get("results"))),
        # ``queries`` was non-null; Query keeps no such marker, so the public helper is simply
        # status == "success".
    )


def decode_coordinates(wire: object) -> Coordinates | None:
    """Decode coordinates only when both wire values are non-null numbers.

    Args:
        wire: The decoded JSON object, as the API sent it.

    Returns:
        The coordinates, or ``None`` when the body has none.
    """
    data = _object(wire)
    latitude = _number(data.get("latitude"))
    longitude = _number(data.get("longitude"))
    if latitude is None or longitude is None:
        return None
    return Coordinates(latitude=latitude, longitude=longitude)


def decode_search(wire: object, *, meta: ResponseMeta | None = None) -> Search:
    """Decode a Search, retaining whether ``queries`` arrived null for ``is_complete``.

    Args:
        wire: The decoded JSON object, as the API sent it.
        meta: The response metadata to attach to the model.

    Returns:
        The search.

    Raises:
        DecodeError: When the operation raises ``DecodeError``.
    """
    if not isinstance(wire, dict):
        msg = f"body is a JSON {type(wire).__name__}, not an object"
        raise DecodeError(msg)
    data = cast("JsonObject", wire)
    search_id = data.get("id")
    if not isinstance(search_id, str):
        msg = "response has no search id"
        raise DecodeError(msg)
    queries_present = data.get("queries") is not None
    search = Search(
        id=search_id,
        language=_optional_text(data.get("language")),
        region=_optional_text(data.get("region")),
        coordinates=decode_coordinates(data),
        status=_optional_text(data.get("status")),
        deleted=_boolean(data.get("deleted"), False) is True,
        depth=_integer(data.get("depth"))
        if _integer(data.get("depth")) or data.get("depth") == 0
        else None,
        cached=_boolean(data.get("cached"), None),
        created_at=parse_datetime(data.get("created_at"), default=EPOCH) or EPOCH,
        updated_at=parse_datetime(data.get("updated_at"), default=EPOCH) or EPOCH,
        cached_at=parse_datetime(data.get("cached_at")),
        queries=tuple(decode_query(item) for item in _list(data.get("queries"))),
        meta=meta,
    )
    return dataclasses.replace(search, _queries_present=queries_present)


def decode_search_summary(wire: object) -> SearchSummary:
    """Decode one history item.

    Args:
        wire: The decoded JSON object, as the API sent it.

    Returns:
        The search summary.

    Raises:
        DecodeError: When the operation raises ``DecodeError``.
    """
    data = _object(wire)
    summary_id = data.get("id")
    if not isinstance(summary_id, str):
        msg = "response has no search id"
        raise DecodeError(msg)
    return SearchSummary(
        id=summary_id,
        language=_optional_text(data.get("language")),
        region=_optional_text(data.get("region")),
        coordinates=decode_coordinates(data),
        status=_optional_text(data.get("status")),
        deleted=_boolean(data.get("deleted"), False) is True,
        depth=_integer(data.get("depth"))
        if _integer(data.get("depth")) or data.get("depth") == 0
        else None,
        cached=_boolean(data.get("cached"), None),
        created_at=parse_datetime(data.get("created_at"), default=EPOCH) or EPOCH,
        updated_at=parse_datetime(data.get("updated_at"), default=EPOCH) or EPOCH,
        cached_at=parse_datetime(data.get("cached_at")),
        terms=tuple(_text(item) for item in _list(data.get("terms"))),
    )


def decode_account(wire: object, *, meta: ResponseMeta) -> Account:
    """Decode the account and keep PII out of its repr through the model's field metadata.

    Args:
        wire: The decoded JSON object, as the API sent it.
        meta: The response metadata to attach to the model.

    Returns:
        The account.

    Raises:
        DecodeError: When the operation raises ``DecodeError``.
    """
    if not isinstance(wire, dict):
        msg = f"body is a JSON {type(wire).__name__}, not an object"
        raise DecodeError(msg)
    data = cast("JsonObject", wire)
    account_id = data.get("id")
    if not isinstance(account_id, str):
        msg = "response has no account id"
        raise DecodeError(msg)
    return Account(
        id=account_id,
        name=_text(data.get("name")),
        email=_text(data.get("email")),
        plan_type=_text(data.get("plan_type")),
        credits=_integer(data.get("credits")),
        plan_credits=_integer(data.get("web_credits")),
        pay_as_you_go_credits=_integer(data.get("api_credits")),
        credits_reset_at=parse_datetime(data.get("credits_reset_at"), default=EPOCH) or EPOCH,
        registered_at=parse_datetime(data.get("registered_at"), default=EPOCH) or EPOCH,
        meta=meta,
    )


def decode_page(wire: object, *, meta: ResponseMeta) -> SearchPage:
    """Decode one page of search history.

    Args:
        wire: The decoded JSON object, as the API sent it.
        meta: The response metadata to attach to the model.

    Returns:
        The page of search summaries.

    Raises:
        DecodeError: When the operation raises ``DecodeError``.
    """
    if not isinstance(wire, dict):
        msg = f"body is a JSON {type(wire).__name__}, not an object"
        raise DecodeError(msg)
    data = cast("JsonObject", wire)
    return SearchPage(
        results=tuple(decode_search_summary(item) for item in _list(data.get("results"))),
        total=_integer(data.get("total")),
        page=_integer(data.get("page")),
        meta=meta,
    )


def decode_field_errors(wire: object) -> tuple[FieldError, ...]:
    """Decode the server's validation ``errors`` array.

    Args:
        wire: The decoded JSON object, as the API sent it.

    Returns:
        The field errors, empty when the body lists none.
    """
    out: list[FieldError] = []
    for item in _list(wire):
        data = _object(item)
        out.append(
            FieldError(field=_optional_text(data.get("field")), message=_text(data.get("message")))
        )
    return tuple(out)


def _canonical(value: object) -> str:
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def _descendants(result: JsonObject) -> list[JsonObject]:
    out: list[JsonObject] = []
    for child in _list(result.get("results")):
        if isinstance(child, dict):
            child_object = cast("JsonObject", child)
            out.append(child_object)
            out.extend(_descendants(child_object))
    return out


def _with_positions(results: list[JsonObject], parent: list[int]) -> list[JsonObject]:
    out: list[JsonObject] = []
    for index, result in enumerate(results, start=1):
        position = [*parent, index]
        children = _with_positions(
            [
                cast("JsonObject", item)
                for item in _list(result.get("results"))
                if isinstance(item, dict)
            ],
            position,
        )
        out.append({**result, "position": position, "results": children})
    return out


def _v1_roots(results: list[JsonObject]) -> list[JsonObject]:
    nested = {_canonical(item) for result in results for item in _descendants(result)}
    roots = [result for result in results if _canonical(result) not in nested]
    return _with_positions(roots, [])


def _checked_results(value: object, where: str) -> list[JsonObject]:
    if value is None:
        return []
    if not isinstance(value, list):
        msg = f"{where} is {type(value).__name__}, not a list"
        raise DecodeError(msg)
    items = cast("list[object]", value)
    checked: list[JsonObject] = []
    for index, item in enumerate(items):
        if not isinstance(item, dict):
            msg = f"{where}[{index}] is {type(item).__name__}, not an object"
            raise DecodeError(msg)
        child = cast("JsonObject", item)
        _ = _checked_results(child.get("results"), f"{where}[{index}].results")
        checked.append(child)
    return checked


def normalise_v1(body: JsonObject) -> JsonObject:
    """Normalise an API v1 body to the v1.1 shape before decoding (plan section 2.11).

    Args:
        body: The response body.

    Returns:
        The body in the v1.1 shape.

    Raises:
        DecodeError: When the operation raises ``DecodeError``.
    """
    queries = body.get("queries")
    if queries is not None and not isinstance(queries, list):
        msg = f"queries is {type(queries).__name__}, not a list"
        raise DecodeError(msg)
    normalised: list[JsonObject] = []
    query_list = cast("list[object]", queries or [])
    for index, query in enumerate(query_list):
        if not isinstance(query, dict):
            msg = f"queries[{index}] is {type(query).__name__}, not an object"
            raise DecodeError(msg)
        query_object = cast("JsonObject", query)
        roots = _v1_roots(
            _checked_results(query_object.get("results"), f"queries[{index}].results")
        )
        normalised.append(
            {**query_object, "status": "success" if roots else None, "results": roots}
        )
    whole_success = (
        body.get("status") == "success"
        and bool(normalised)
        and all(query["status"] == "success" for query in normalised)
    )
    out = copy.deepcopy(body)
    out["queries"] = normalised if whole_success else (None if queries is None else [])
    return out


def decode_webhook(raw: bytes) -> WebhookEvent:
    """Decode an authentic webhook body into its event envelope.

    Raises:
        DecodeError: when the body isn't a JSON object, lacks the search id, or a v1 body can't be
            normalised.

    Args:
        raw: The raw webhook request body.

    Returns:
        The webhook event.
    """
    try:
        body = cast("object", json.loads(raw.decode("utf-8")))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        msg = f"body isn't JSON: {exc}"
        raise DecodeError(msg) from exc
    if not isinstance(body, dict):
        msg = f"body is a JSON {type(body).__name__}, not an object"
        raise DecodeError(msg)
    body_object = cast("JsonObject", body)
    is_v1 = "event_id" not in body_object
    if is_v1:
        body_object = normalise_v1(body_object)
    try:
        search = decode_search(body_object)
    except DecodeError as exc:
        msg = f"body can't be decoded: {exc}"
        raise DecodeError(msg) from exc
    return WebhookEvent(
        event_id=None if is_v1 else _optional_text(body_object.get("event_id")),
        format=WebhookFormat.V1 if is_v1 else WebhookFormat.V1_1,
        type=None if is_v1 else _optional_text(body_object.get("event_type")),
        environment=None if is_v1 else _optional_text(body_object.get("environment")),
        search=search,
    )


def decode_response_json(body: bytes, unsupported_encoding: str | None = None) -> object:
    """Decode one response body's JSON, or raise ``DecodeError``.

    Args:
        body: The raw body.
        unsupported_encoding: The Content-Encoding no decoder handled, when the body is undecoded.

    Returns:
        The decoded JSON value.

    Raises:
        DecodeError: If no decoder handled the body's encoding (even when the raw bytes happen to
            be JSON), or the body is empty or is not valid JSON.
    """
    if unsupported_encoding is not None:
        msg = f"no decoder handles Content-Encoding {unsupported_encoding!r}"
        raise DecodeError(msg)
    if not body:
        msg = "empty body"
        raise DecodeError(msg)
    return cast("object", json.loads(body.decode("utf-8")))
