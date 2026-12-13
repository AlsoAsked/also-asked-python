"""Response header parsing tests."""

from __future__ import annotations

import datetime as dt
from typing import TYPE_CHECKING

from transport_support import response

from alsoasked._response import _header_datetime, parse_retry_after, response_meta

if TYPE_CHECKING:
    from alsoasked._models import ResponseMeta


def test_response_header_helpers() -> None:
    value = response(headers={"X-Test": "first", "x-test": "second"})
    assert value.header("X-TEST") == "first"
    assert value.header("absent") is None


def test_retry_after_parsing_edges() -> None:
    now = dt.datetime(2026, 1, 1, tzinfo=dt.UTC).timestamp()
    assert _header_datetime(None) is None
    assert _header_datetime("not a date") is None
    naive = _header_datetime("Wed, 01 Jan 2026 00:00:00 GMT")
    assert naive is not None
    assert naive.tzinfo is dt.UTC
    assert parse_retry_after(response(headers={"Retry-After": "30"}), now=now) == 30
    assert parse_retry_after(response(headers={"Retry-After": "-1"}), now=now) is None
    assert (
        parse_retry_after(
            response(headers={"Retry-After": "not a date", "Date": "bad date"}), now=now
        )
        is None
    )
    assert (
        parse_retry_after(
            response(headers={"Retry-After": "Wed, 01 Jan 2026 00:00:30 GMT"}), now=now
        )
        == 30
    )
    assert (
        parse_retry_after(
            response(headers={"Retry-After": "Wed, 01 Jan 2026 00:00:30 GMT", "Date": "bad"}),
            now=now,
        )
        is None
    )


def test_header_datetime_naive_and_malformed_retry_date() -> None:
    now = dt.datetime(2026, 2, 1, tzinfo=dt.UTC).timestamp()
    assert (
        parse_retry_after(
            response(headers={"Retry-After": "Fri, 31 Feb 2026 00:00:00 GMT"}), now=now
        )
        is None
    )


def _meta(**headers: str) -> ResponseMeta:
    return response_meta(response(headers=headers))


def test_a_count_header_beyond_two_to_the_53_minus_1_counts_as_missing() -> None:
    rate = {
        "X-RateLimit-Limit": "10",
        "X-RateLimit-Remaining": "5",
        "X-RateLimit-Reset": "1796126400",
    }
    assert _meta(**rate).rate_limit is not None
    assert _meta(**{**rate, "X-RateLimit-Limit": "9007199254740991"}).rate_limit is not None
    for name in ("X-RateLimit-Limit", "X-RateLimit-Remaining"):
        assert _meta(**{**rate, name: "9007199254740992"}).rate_limit is None
    assert _meta(**{"X-AlsoAsked-Credits": "9007199254740991"}).credits == 9007199254740991
    assert _meta(**{"X-AlsoAsked-Credits": "9007199254740992"}).credits is None
    assert _meta(**{"X-AlsoAsked-Credits": "-5"}).credits is None


def test_a_reset_beyond_the_last_formattable_date_makes_the_rate_limit_missing() -> None:
    rate = {"X-RateLimit-Limit": "10", "X-RateLimit-Remaining": "5"}
    last = _meta(**rate, **{"X-RateLimit-Reset": "253402300799"}).rate_limit
    assert last is not None
    assert last.reset_at == dt.datetime(9999, 12, 31, 23, 59, 59, tzinfo=dt.UTC)
    assert _meta(**rate, **{"X-RateLimit-Reset": "253402300800"}).rate_limit is None
