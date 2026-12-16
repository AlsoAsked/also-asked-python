"""Wire decoding shared by the clients and webhook verification.

Unknown fields are ignored. A missing or null non-nullable field takes the manifest's default.
Wrong-typed scalars, fractional numbers and numbers outside the declared integer range decode
like a missing field; integer fields take a standard JSON integer in range. ``id`` is the one
field whose absence makes decoding fail.
"""

import copy
import datetime as dt
import json
import math
from collections import Counter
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
INT32_MIN = -(2**31)
INT32_MAX = 2**31 - 1
INT64_MIN = -(2**63)
INT64_MAX = 2**63 - 1


class DecodeError(Exception):
    pass


def parse_datetime(value: object, *, default: dt.datetime | None = None) -> dt.datetime | None:
    if not isinstance(value, str):
        return default
    try:
        parsed = dt.datetime.fromisoformat(value)
    except ValueError:
        return default
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        return default
    try:
        return parsed.astimezone(dt.UTC)
    except (OverflowError, ValueError):
        return default


def _text(value: object, default: str = "") -> str:
    return value if isinstance(value, str) else default


def _optional_text(value: object) -> str | None:
    return value if isinstance(value, str) else None


def _optional_integer(value: object, *, bits: int = 64) -> int | None:
    # bool is an int, but a wire boolean in an integer field decodes to the default instead.
    minimum, maximum = (INT32_MIN, INT32_MAX) if bits == 32 else (INT64_MIN, INT64_MAX)  # noqa: PLR2004
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value if minimum <= value <= maximum else None


def _integer(value: object, default: int = 0, *, bits: int = 64) -> int:
    result = _optional_integer(value, bits=bits)
    return default if result is None else result


def _boolean(value: object, default: bool | None = False) -> bool | None:
    return value if isinstance(value, bool) else default


def _number(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    try:
        number = float(value)
    except (OverflowError, ValueError):
        return None
    return number if math.isfinite(number) else None


JsonObject = dict[str, object]


def _list(value: object) -> list[object]:
    return cast("list[object]", value) if isinstance(value, list) else []


def _object(value: object) -> JsonObject:
    return cast("JsonObject", value) if isinstance(value, dict) else {}


def decode_result(wire: object) -> Result:
    data = _object(wire)
    return Result(
        question=_text(data.get("question")),
        position=tuple(_integer(item, bits=32) for item in _list(data.get("position"))),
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
    data = _object(wire)
    status = _text(data.get("status"))
    return Query(
        term=_text(data.get("term")),
        status=status,
        language_fallback=_boolean(data.get("language_fallback"), None),
        region_fallback=_boolean(data.get("region_fallback"), None),
        results=tuple(decode_result(item) for item in _list(data.get("results"))),
    )


def decode_coordinates(wire: object) -> Coordinates | None:
    data = _object(wire)
    latitude = _number(data.get("latitude"))
    longitude = _number(data.get("longitude"))
    if latitude is None or longitude is None:
        return None
    return Coordinates(latitude=latitude, longitude=longitude)


def decode_search(wire: object, *, meta: ResponseMeta | None = None) -> Search:
    if not isinstance(wire, dict):
        msg = f"body is a JSON {type(wire).__name__}, not an object"
        raise DecodeError(msg)
    data = cast("JsonObject", wire)
    search_id = data.get("id")
    if not isinstance(search_id, str):
        msg = "response has no search id"
        raise DecodeError(msg)
    return Search(
        id=search_id,
        language=_optional_text(data.get("language")),
        region=_optional_text(data.get("region")),
        coordinates=decode_coordinates(data),
        status=_optional_text(data.get("status")),
        deleted=_boolean(data.get("deleted"), False) is True,
        depth=_optional_integer(data.get("depth"), bits=32),
        cached=_boolean(data.get("cached"), None),
        created_at=parse_datetime(data.get("created_at"), default=EPOCH) or EPOCH,
        updated_at=parse_datetime(data.get("updated_at"), default=EPOCH) or EPOCH,
        cached_at=parse_datetime(data.get("cached_at")),
        queries=tuple(decode_query(item) for item in _list(data.get("queries"))),
        meta=meta,
        _queries_present=data.get("queries") is not None,
    )


def decode_search_summary(wire: object) -> SearchSummary:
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
        depth=_optional_integer(data.get("depth"), bits=32),
        cached=_boolean(data.get("cached"), None),
        created_at=parse_datetime(data.get("created_at"), default=EPOCH) or EPOCH,
        updated_at=parse_datetime(data.get("updated_at"), default=EPOCH) or EPOCH,
        cached_at=parse_datetime(data.get("cached_at")),
        terms=tuple(_text(item) for item in _list(data.get("terms"))),
    )


def decode_account(wire: object, *, meta: ResponseMeta) -> Account:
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
    canonical = [_canonical(result) for result in results]
    descendants = [_descendants(result) for result in results]
    owed: Counter[str] = Counter()
    kept: set[int] = set()
    for index in sorted(range(len(results)), key=lambda i: (-len(descendants[i]), -i)):
        if owed[canonical[index]] > 0:
            owed[canonical[index]] -= 1
            continue
        kept.add(index)
        owed.update(_canonical(item) for item in descendants[index])
    roots = [result for index, result in enumerate(results) if index in kept]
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
        # v1 has no query status: a query with results succeeded. One without can be error or
        # no_results, which v1 can't tell apart, so its status is null.
        normalised.append(
            {**query_object, "status": "success" if roots else None, "results": roots}
        )
    out = copy.deepcopy(body)
    if queries is None:
        out["queries"] = None
    else:
        # The API lists v1 queries for a successful search only.
        out["queries"] = normalised if body.get("status") == "success" else []
    return out


def _parse_json(text: str) -> object:
    return cast("object", json.loads(text))


def decode_webhook(raw: bytes) -> WebhookEvent:
    try:
        body = _parse_json(raw.decode("utf-8"))
    except (ValueError, RecursionError) as exc:
        msg = f"body isn't JSON: {exc}"
        raise DecodeError(msg) from exc
    if not isinstance(body, dict):
        msg = f"body is a JSON {type(body).__name__}, not an object"
        raise DecodeError(msg)
    body_object = cast("JsonObject", body)
    is_v1 = "event_id" not in body_object
    if not is_v1 and not isinstance(body_object["event_id"], str):
        msg = "event_id isn't a JSON string"
        raise DecodeError(msg)
    try:
        if is_v1:
            body_object = normalise_v1(body_object)
        search = decode_search(body_object)
    except RecursionError as exc:
        msg = "body can't be decoded: body is nested too deeply"
        raise DecodeError(msg) from exc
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
    if unsupported_encoding is not None:
        msg = f"no decoder handles Content-Encoding {unsupported_encoding!r}"
        raise DecodeError(msg)
    if not body:
        msg = "empty body"
        raise DecodeError(msg)
    text = ""
    text_error: DecodeError | None = None
    try:
        text = body.decode("utf-8")
    except UnicodeDecodeError as exc:
        text_error = DecodeError(f"body isn't UTF-8: {exc}")
        text_error.__cause__ = ValueError(str(exc))
    if text_error is not None:
        raise text_error
    json_error: DecodeError | None = None
    try:
        return _parse_json(text)
    except (ValueError, RecursionError) as exc:
        json_error = DecodeError(f"body isn't valid JSON: {exc}")
        json_error.__cause__ = ValueError(str(exc))
    raise json_error
