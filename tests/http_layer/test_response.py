"""Response header parsing tests."""

from __future__ import annotations

import datetime as dt
from typing import TYPE_CHECKING

from transport_support import response

from alsoasked._response import imf_fixdate, parse_retry_after, response_meta

if TYPE_CHECKING:
    from alsoasked._models import ResponseMeta


def test_a_repeated_header_counts_as_missing() -> None:
    value = response(headers={"X-Test": "first", "x-test": "second", "X-Once": "one"})
    assert value.header("X-TEST") is None
    assert value.header("x-once") == "one"
    assert value.header("absent") is None


def test_a_request_or_ray_id_with_a_comma_counts_as_missing() -> None:
    joined = response(headers={"X-Request-Id": "req_1, req_2", "CF-Ray": "8f01-LHR, 8f02-LHR"})
    assert joined.identifier("X-Request-Id") is None
    assert response_meta(joined).request_id is None
    assert response_meta(joined).ray_id is None
    assert response(headers={"CF-Ray": "8f01-LHR"}).identifier("CF-Ray") == "8f01-LHR"


def test_an_empty_request_or_ray_id_counts_as_missing() -> None:
    empty = response(headers={"X-Request-Id": "", "CF-Ray": ""})
    assert empty.identifier("X-Request-Id") is None
    assert empty.identifier("CF-Ray") is None
    assert response_meta(empty).request_id is None
    assert response_meta(empty).ray_id is None


def test_replayed_is_true_only_for_true_in_any_case() -> None:
    for value in ("true", "True", "TRUE", " true\t"):
        assert response(headers={"Idempotent-Replayed": value}).replayed is True
    for value in ("1", "yes", "false", "", "no", "true\u00a0"):
        assert response(headers={"Idempotent-Replayed": value}).replayed is False
    assert response(headers={}).replayed is False


def test_imf_fixdate_is_strict() -> None:
    assert imf_fixdate(None) is None
    assert imf_fixdate("not a date") is None
    assert imf_fixdate("Thu, 01 Jan 2026 00:00:00 GMT") == 1767225600
    # The weekday must be the date's, and the date must exist.
    assert imf_fixdate("Wed, 01 Jan 2026 00:00:00 GMT") is None
    assert imf_fixdate("Sat, 31 Feb 2026 00:00:00 GMT") is None
    assert imf_fixdate("Thursday, 01-Jan-26 00:00:00 GMT") is None
    assert imf_fixdate("Thu Jan  1 00:00:00 2026") is None


def test_retry_after_parsing_edges() -> None:
    now = dt.datetime(2026, 1, 1, tzinfo=dt.UTC).timestamp()
    assert parse_retry_after(response(headers={"Retry-After": "30"}), now=now) == 30
    for value in ("-1", "+30", "0x1e", "1e1", "3_0", " 30"):
        assert parse_retry_after(response(headers={"Retry-After": value}), now=now) is None
    assert (
        parse_retry_after(
            response(headers={"Retry-After": "not a date", "Date": "bad date"}), now=now
        )
        is None
    )
    assert (
        parse_retry_after(
            response(headers={"Retry-After": "Thu, 01 Jan 2026 00:00:30 GMT"}), now=now
        )
        == 30
    )
    # A Date header that isn't a valid IMF-fixdate counts as absent: the local clock measures.
    for date in ("bad", "2026-01-01T00:00:05Z", "Wed, 01 Jan 2026 00:00:05 GMT"):
        retry = response(headers={"Retry-After": "Thu, 01 Jan 2026 00:00:30 GMT", "Date": date})
        assert parse_retry_after(retry, now=now) == 30
    dated = response(
        headers={
            "Retry-After": "Thu, 01 Jan 2026 00:00:30 GMT",
            "Date": "Thu, 01 Jan 2026 00:00:10 GMT",
        }
    )
    assert parse_retry_after(dated, now=now) == 20
    past = response(headers={"Retry-After": "Thu, 01 Jan 2026 00:00:00 GMT"})
    assert parse_retry_after(past, now=now + 60) == 0
    repeated = response(headers={"Retry-After": "5", "retry-after": "5"})
    assert parse_retry_after(repeated, now=now) is None


def test_retry_after_is_clamped_to_a_year_without_overflow() -> None:
    now = dt.datetime(2026, 1, 1, tzinfo=dt.UTC).timestamp()
    year = 31536000
    for value in ("31536000", "31536001", "9" * 400, "0" * 400 + "31536001"):
        assert parse_retry_after(response(headers={"Retry-After": value}), now=now) == year
    assert parse_retry_after(response(headers={"Retry-After": "0" * 400 + "7"}), now=now) == 7
    far = response(headers={"Retry-After": "Fri, 31 Dec 9999 23:59:59 GMT"})
    assert parse_retry_after(far, now=now) == year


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


def test_odd_header_values_decode_as_absent() -> None:
    reset_ms = response(
        headers={
            "X-RateLimit-Limit": "10",
            "X-RateLimit-Remaining": "5",
            "X-RateLimit-Reset": "1796126400000",
        }
    )
    assert response_meta(reset_ms).rate_limit is None
    reset_ok = response(
        headers={
            "X-RateLimit-Limit": "10",
            "X-RateLimit-Remaining": "5",
            "X-RateLimit-Reset": "1796126400",
        }
    )
    rate_limit = response_meta(reset_ok).rate_limit
    assert rate_limit is not None
    assert rate_limit.reset_at == dt.datetime.fromtimestamp(1796126400, tz=dt.UTC)
    # Any number of digits parses without overflow, clamped to a year.
    assert parse_retry_after(response(headers={"Retry-After": "9" * 5000}), now=0.0) == 31536000
    assert parse_retry_after(response(headers={"Retry-After": "9" * 400}), now=0.0) == 31536000
    assert response_meta(response(headers={"X-AlsoAsked-Credits": "9" * 5000})).credits is None
