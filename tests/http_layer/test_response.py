"""Response header parsing tests."""

from __future__ import annotations

import datetime as dt

from transport_support import response

from alsoasked._response import _header_datetime, parse_retry_after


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
