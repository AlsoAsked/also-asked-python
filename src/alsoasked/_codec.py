"""Wire decoding shared by the clients and webhook verification.

Unknown fields are ignored. A missing or null non-nullable field takes the manifest's default.
Wrong-typed scalars, fractional numbers in integer fields and numbers outside the declared integer
range decode like a missing field; integral JSON numbers are accepted for integer fields.
``id`` is the one field whose absence makes decoding fail.
"""

import copy
import dataclasses
import datetime as dt
import json
import math
import re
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
MAX_OFFSET_HOURS = 23
MAX_OFFSET_MINUTES = 59
INT32_MIN = -(2**31)
INT32_MAX = 2**31 - 1
INT64_MIN = -(2**63)
INT64_MAX = 2**63 - 1
INT64_DIGITS = 19


@dataclasses.dataclass(frozen=True, slots=True)
class _JsonNumber:
    """A JSON number token kept exactly as the wire wrote it."""

    text: str


class DecodeError(Exception):
    """A complete response body that doesn't decode to the model the call needs."""


_RFC3339 = re.compile(
    r"(?P<year>[0-9]{4})-(?P<month>[0-9]{2})-(?P<day>[0-9]{2})[Tt]"
    r"(?P<hour>[0-9]{2}):(?P<minute>[0-9]{2}):(?P<second>[0-9]{2})(?:\.(?P<fraction>[0-9]+))?"  # pyright: ignore[reportImplicitStringConcatenation]
    r"(?:[Zz]|(?P<sign>[+-])(?P<offset_hour>[0-9]{2}):(?P<offset_minute>[0-9]{2}))"
)


def parse_datetime(value: object, *, default: dt.datetime | None = None) -> dt.datetime | None:
    """Parse an RFC 3339 date-time with ``Z`` or an offset, in UTC, its fraction truncated.

    A zone-less value, a date alone, another format, a date or time that doesn't exist, or a
    value that isn't a string is unusable, never read as local time.

    Args:
        value: The wire value to parse.
        default: What to return for a missing or unusable value.

    Returns:
        The parsed time in UTC, or ``default`` for a missing or unusable value.
    """
    match = _RFC3339.fullmatch(value) if isinstance(value, str) else None
    if match is None:
        return default
    offset = dt.timedelta(0)
    if match["sign"] is not None:
        offset_hours = int(match["offset_hour"])
        offset_minutes = int(match["offset_minute"])
        if offset_hours > MAX_OFFSET_HOURS or offset_minutes > MAX_OFFSET_MINUTES:
            return default
        offset = dt.timedelta(hours=offset_hours, minutes=offset_minutes)
        offset = -offset if match["sign"] == "-" else offset
    try:
        parsed = dt.datetime(
            int(match["year"]),
            int(match["month"]),
            int(match["day"]),
            int(match["hour"]),
            int(match["minute"]),
            int(match["second"]),
            int((match["fraction"] or "0")[:6].ljust(6, "0")),
            tzinfo=dt.timezone(offset),
        )
        return parsed.astimezone(dt.UTC)
    except (ValueError, OverflowError):
        return default


def _text(value: object, default: str = "") -> str:
    return value if isinstance(value, str) else default


def _optional_text(value: object) -> str | None:
    return value if isinstance(value, str) else None


def _optional_integer(value: object, *, bits: int = 64) -> int | None:
    # bool is an int, but a wire boolean in an integer field decodes to the default instead.
    minimum, maximum = (INT32_MIN, INT32_MAX) if bits == 32 else (INT64_MIN, INT64_MAX)  # noqa: PLR2004
    if isinstance(value, _JsonNumber):
        return _integer_from_token(value.text, bits)
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        number = value
    elif isinstance(value, float):
        if not math.isfinite(value) or not value.is_integer():
            return None
        number = int(value)
    else:
        return None
    return number if minimum <= number <= maximum else None


def _integer(value: object, default: int = 0, *, bits: int = 64) -> int:
    result = _optional_integer(value, bits=bits)
    return default if result is None else result


def _integer_from_token(text: str, bits: int) -> int | None:
    """Return the exact integer a JSON number token names, if it is one in range.

    The token is judged as written, never rounded through a float, so a fraction beyond a
    float's precision or an out-of-range decimal is not mistaken for an integer.

    Args:
        text: The raw JSON number token.
        bits: 32 or 64 for the target integer width.

    Returns:
        The integer, or ``None`` when the token is fractional or outside the range.
    """
    minimum, maximum = (INT32_MIN, INT32_MAX) if bits == 32 else (INT64_MIN, INT64_MAX)  # noqa: PLR2004
    negative = text.startswith("-")
    body = text[1:] if negative else text
    mantissa, marker, exponent_text = body.lower().partition("e")
    integer_part, _, fraction_part = mantissa.partition(".")
    digits = (integer_part + fraction_part).lstrip("0")
    if not digits:
        return 0
    exponent = _token_exponent(exponent_text) if marker else 0
    if exponent is None:
        return None
    value = _scaled_integer(digits, exponent - len(fraction_part))
    if value is None:
        return None
    if negative:
        value = -value
    return value if minimum <= value <= maximum else None


def _token_exponent(text: str) -> int | None:
    negative = text.startswith("-")
    digits = text.lstrip("+-").lstrip("0") or "0"
    if len(digits) > 18:  # noqa: PLR2004
        return None
    value = int(digits)
    return -value if negative else value


def _scaled_integer(digits: str, scale: int) -> int | None:
    if scale >= 0:
        if len(digits) + scale > INT64_DIGITS:
            return None
        return int(digits + "0" * scale)
    fractional = -scale
    if fractional >= len(digits):
        return None
    if any(character != "0" for character in digits[-fractional:]):
        return None
    integer_digits = digits[:-fractional]
    if len(integer_digits) > INT64_DIGITS:
        return None
    return int(integer_digits)


def _boolean(value: object, default: bool | None = False) -> bool | None:
    return value if isinstance(value, bool) else default


def _number(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, int | float | _JsonNumber):
        return None
    try:
        number = float(value.text) if isinstance(value, _JsonNumber) else float(value)
    except (OverflowError, ValueError):
        return None
    return number if math.isfinite(number) else None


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
        DecodeError: If the body isn't a search object, or it has no ID.
    """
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
    """Decode one history item.

    Args:
        wire: The decoded JSON object, as the API sent it.

    Returns:
        The search summary.

    Raises:
        DecodeError: If the item isn't an object, or it has no ID.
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
        depth=_optional_integer(data.get("depth"), bits=32),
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
        DecodeError: If the body isn't an account object.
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
        DecodeError: If the body isn't a page object.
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
    return json.dumps(
        value,
        sort_keys=True,
        ensure_ascii=False,
        separators=(",", ":"),
        default=_json_default,
    )


def _json_default(value: object) -> str:
    if isinstance(value, _JsonNumber):
        return value.text
    msg = f"Object of type {type(value).__name__} is not JSON serializable"
    raise TypeError(msg)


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
    """Return a v1 query's root results with positions, its top-level copies removed.

    Removal is a multiset subtraction. The top-level results are taken from the largest subtree
    down, and among equal sizes from the last listed back. One whose subtree a kept root still
    owes is a copy: it is removed and pays that debt once. Any other is a root: it is kept and
    owes each of its strict descendants once. The kept roots stay in v1's order.

    Args:
        results: The query's top-level results, as v1 sent them.

    Returns:
        The root results, with v1.1 positions.
    """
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
    """Normalise an API v1 body to the v1.1 shape before decoding.

    Args:
        body: The response body.

    Returns:
        The body in the v1.1 shape.

    Raises:
        DecodeError: If the body isn't an object.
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


def _reject_json_constant(constant: str) -> object:
    msg = f"invalid JSON constant {constant}"
    raise ValueError(msg)


def _parse_int(text: str) -> int | _JsonNumber:
    # A JSON integer token with more than 19 digits is outside the int64 range. Keeping its raw
    # token accepts the JSON without hitting Python's int digit limit; integer fields reject it
    # exactly, coordinates convert it to a finite double, and unknown fields ignore it.
    sign = -1 if text.startswith("-") else 1
    digits = text[1:] if sign < 0 else text
    if len(digits) > INT64_DIGITS:
        return _JsonNumber(text)
    return int(digits) * sign


def _parse_float(text: str) -> _JsonNumber:
    return _JsonNumber(text)


def _parse_json(text: str) -> object:
    return cast(
        "object",
        json.loads(
            text,
            parse_constant=_reject_json_constant,
            parse_int=_parse_int,
            parse_float=_parse_float,
        ),
    )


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
