"""Wrong-typed response scalars decode like missing fields; integral numbers decode as integers."""

from __future__ import annotations

import pytest

import alsoasked
from alsoasked._codec import (
    DecodeError,
    decode_account,
    decode_coordinates,
    decode_page,
    decode_response_json,
    decode_result,
    decode_search,
    decode_search_summary,
)


def meta() -> alsoasked.ResponseMeta:
    return alsoasked.ResponseMeta(
        request_id=None,
        ray_id=None,
        credits=None,
        rate_limit=None,
        idempotency_key=None,
        replayed=False,
    )


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (52, 52),
        (52.0, 52),
        (1.1e2, 110),
        (2147483647, 2147483647),
        (-2147483648, -2147483648),
        (2147483648, None),
        (-2147483649, None),
        (3.9, None),
        (True, None),
        (False, None),
        ("52", None),
        (None, None),
        (float("inf"), None),
        (float("nan"), None),
        (10**30, None),
    ],
)
def test_int32_fields_accept_integral_numbers_in_range(value: object, expected: int | None) -> None:
    search = decode_search({"id": "abc", "depth": value})
    summary = decode_search_summary({"id": "abc", "depth": value})
    assert search.depth == expected
    assert summary.depth == expected


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (52, 52),
        (52.0, 52),
        (1.1e2, 110),
        (9223372036854775807, 9223372036854775807),
        (-9223372036854775808, -9223372036854775808),
        (9223372036854775808, 0),
        (-9223372036854775809, 0),
        (3.9, 0),
        (True, 0),
        ("52", 0),
        (None, 0),
        (float("inf"), 0),
        (float("nan"), 0),
    ],
)
def test_int64_fields_accept_integral_numbers_in_range(value: object, expected: int) -> None:
    account = decode_account(
        {
            "id": "acct",
            "credits": value,
            "web_credits": value,
            "api_credits": value,
        },
        meta=meta(),
    )
    page = decode_page({"total": value, "page": value}, meta=meta())
    assert account.credits == expected
    assert account.plan_credits == expected
    assert account.pay_as_you_go_credits == expected
    assert page.total == expected
    assert page.page == expected


def test_position_items_accept_integral_numbers_in_int32_range() -> None:
    result = decode_result(
        {
            "position": [1, 2.0, 1.1e2, 3.9, 2147483647, 2147483648, "2", True, None],
        }
    )
    assert result.position == (1, 2, 110, 0, 2147483647, 0, 0, 0, 0)


@pytest.mark.parametrize(
    ("latitude", "longitude", "expected"),
    [
        (52, 0, (52.0, 0.0)),
        (52.0, 0.0, (52.0, 0.0)),
        (1.1e2, -1.25, (110.0, -1.25)),
        (10**19, 0.0, (1e19, 0.0)),
        (True, 0.0, None),
        ("52", 0.0, None),
        (float("nan"), 0.0, None),
        (float("inf"), 0.0, None),
    ],
)
def test_coordinates_accept_only_finite_json_numbers(
    latitude: object, longitude: object, expected: tuple[float, float] | None
) -> None:
    coordinates = decode_coordinates({"latitude": latitude, "longitude": longitude})
    if expected is None:
        assert coordinates is None
    else:
        assert coordinates is not None
        assert (coordinates.latitude, coordinates.longitude) == expected


@pytest.mark.parametrize(
    "body",
    [
        b"{}",
        b'{"id": null}',
        b'{"id": 52}',
        b'{"id": 52.0}',
        b'{"id": true}',
        b'{"id": ["abc"]}',
        b'{"id": ' + b"9" * 5000 + b"}",
    ],
)
def test_an_id_must_be_a_json_string(body: bytes) -> None:
    wire = decode_response_json(body)
    with pytest.raises(DecodeError):
        _ = decode_search(wire)


def test_json_integral_forms_decode_in_integer_fields() -> None:
    wire = decode_response_json(
        b'{"id":"abc","depth":52.0,"queries":[{"term":"x","results":[{"position":[1.1e2]}]}]}'
    )
    search = decode_search(wire)
    assert search.depth == 52
    assert search.queries[0].results[0].position == (110,)
    wire = decode_response_json(b'{"id":"abc","credits":1.1e2,"web_credits":52.0}')
    account = decode_account(wire, meta=meta())
    assert account.credits == 110
    assert account.plan_credits == 52


@pytest.mark.parametrize(
    ("token", "expected"),
    [
        ("52", 52),
        ("52.0", 52),
        ("1.1e2", 110),
        ("52.000", 52),
        ("52.0000000000000001", None),
        ("2147483647", 2147483647),
        ("-2147483648", -2147483648),
        ("2147483648", None),
        ("-2147483649", None),
        ("2147483647.0000000001", None),
        ("-2147483648.0000000001", None),
    ],
)
def test_int32_fields_judge_exact_json_number_tokens(token: str, expected: int | None) -> None:
    wire = decode_response_json(f'{{"id":"abc","depth":{token}}}'.encode())
    assert decode_search(wire).depth == expected


@pytest.mark.parametrize(
    ("token", "expected"),
    [
        ("52", 52),
        ("1.1e2", 110),
        ("9223372036854775807", 9223372036854775807),
        ("9223372036854775807.0", 9223372036854775807),
        ("-9223372036854775808", -9223372036854775808),
        ("-9223372036854775808.0", -9223372036854775808),
        ("9223372036854775808", 0),
        ("-9223372036854775809.0", 0),
        ("9223372036854775807.0000000001", 0),
        ("52.0000000000000001", 0),
    ],
)
def test_int64_fields_judge_exact_json_number_tokens(token: str, expected: int) -> None:
    wire = decode_response_json(
        f'{{"id":"abc","credits":{token},"web_credits":{token},"api_credits":{token}}}'.encode()
    )
    account = decode_account(wire, meta=meta())
    assert account.credits == expected
    assert account.plan_credits == expected
    assert account.pay_as_you_go_credits == expected
    page_wire = decode_response_json(f'{{"total":{token},"page":{token}}}'.encode())
    page = decode_page(page_wire, meta=meta())
    assert page.total == expected
    assert page.page == expected


@pytest.mark.parametrize(
    ("token", "expected"),
    [
        ("52", 52.0),
        ("52.0", 52.0),
        ("1.1e2", 110.0),
        ("1.7976931348623157e308", 1.7976931348623157e308),
        ("-1.7976931348623157e308", -1.7976931348623157e308),
        ("1e400", None),
        ("-1e400", None),
    ],
)
def test_coordinates_use_the_finite_double_value(token: str, expected: float | None) -> None:
    wire = decode_response_json(f'{{"latitude":{token},"longitude":0}}'.encode())
    coordinates = decode_coordinates(wire)
    if expected is None:
        assert coordinates is None
    else:
        assert coordinates is not None
        assert coordinates.latitude == expected


def test_huge_number_tokens_do_not_hit_the_int_digit_limit() -> None:
    huge = b"9" * 5000
    wire = decode_response_json(
        b'{"id":"abc","depth":1e' + huge + b',"credits":' + huge + b',"unknown":' + huge + b"}"
    )
    search = decode_search(wire)
    assert search.id == "abc"
    assert search.depth is None
    assert decode_account(wire, meta=meta()).credits == 0
