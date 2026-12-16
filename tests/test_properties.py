"""Deterministic property-style tests using only the standard library."""

from __future__ import annotations

import datetime as dt
import math
import random
import time

import pytest

import alsoasked
from alsoasked import ConfigurationError, verify_webhook
from alsoasked._codec import (
    INT32_MAX,
    INT32_MIN,
    INT64_MAX,
    INT64_MIN,
    decode_account,
    decode_page,
    decode_response_json,
    decode_result,
    decode_search,
    decode_search_summary,
)
from alsoasked._config import validate_base_url
from alsoasked._policy import backoff, bounded_delay
from alsoasked.testing import SAMPLE_WEBHOOK_BODY, sign_webhook_for_testing

SCALARS = [
    None,
    True,
    False,
    0,
    -1,
    52,
    2**31 - 1,
    2**31,
    -(2**31) - 1,
    2**63 - 1,
    2**63,
    3.9,
    52.0,
    1.1e2,
    float("inf"),
    float("nan"),
    "",
    "52",
    [],
    {},
    [1, 2],
    {"a": 1},
]


def _meta() -> alsoasked.ResponseMeta:
    return alsoasked.ResponseMeta(
        request_id=None,
        ray_id=None,
        credits=None,
        rate_limit=None,
        idempotency_key=None,
        replayed=False,
    )


@pytest.mark.parametrize("seed", range(5))
def test_decoding_random_wrong_typed_scalars_never_raises_and_stays_in_range(seed: int) -> None:
    rng = random.Random(seed)  # noqa: S311 - deterministic properties, not crypto
    for _ in range(100):
        values = {
            "depth": rng.choice(SCALARS),
            "latitude": rng.choice(SCALARS),
            "longitude": rng.choice(SCALARS),
            "credits": rng.choice(SCALARS),
            "web_credits": rng.choice(SCALARS),
            "api_credits": rng.choice(SCALARS),
            "total": rng.choice(SCALARS),
            "page": rng.choice(SCALARS),
            "position": rng.choice(SCALARS),
            "deleted": rng.choice(SCALARS),
            "status": rng.choice(SCALARS),
        }
        search = decode_search({"id": "abc", **values})
        summary = decode_search_summary({"id": "abc", **values})
        account = decode_account({"id": "abc", **values}, meta=_meta())
        page = decode_page(values, meta=_meta())
        result = decode_result(values)
        for depth in (search.depth, summary.depth):
            assert depth is None or INT32_MIN <= depth <= INT32_MAX
        for credit_value in (
            account.credits,
            account.plan_credits,
            account.pay_as_you_go_credits,
        ):
            assert isinstance(credit_value, int)
            assert INT64_MIN <= credit_value <= INT64_MAX
        for count in (page.total, page.page):
            assert isinstance(count, int)
            assert INT64_MIN <= count <= INT64_MAX
        assert all(INT32_MIN <= item <= INT32_MAX for item in result.position)
        assert isinstance(search.deleted, bool)
        assert isinstance(search.status, str | None)
        for coordinates in (search.coordinates, summary.coordinates):
            if coordinates is not None:
                assert coordinates.latitude == coordinates.latitude
                assert coordinates.longitude == coordinates.longitude
        assert isinstance(search.created_at, dt.datetime)
        assert isinstance(search.updated_at, dt.datetime)
        assert isinstance(search.queries, tuple)


@pytest.mark.parametrize("seed", range(3))
def test_base_url_acceptance_and_refusal_properties(seed: int) -> None:
    rng = random.Random(seed)  # noqa: S311 - deterministic properties, not crypto
    safe_segments = ["v1.1", "api", "v2", "a.b", "C0", "x-y"]
    for _ in range(30):
        segments = [rng.choice(safe_segments) for _ in range(rng.randint(1, 4))]
        url = "https://example.com/" + "/".join(segments)
        assert validate_base_url(url) == url
        unsafe = rng.choice([".", "..", "%2e", "%2E%2E", ".%2e", "%2e."])
        position = rng.randint(0, len(segments))
        bad_segments = [*segments[:position], unsafe, *segments[position:]]
        bad = "https://example.com/" + "/".join(bad_segments)
        with pytest.raises(ConfigurationError):
            _ = validate_base_url(bad)
        for character in ("\\", "\t", "\n", " ", "\x00", "\x7f"):
            position = rng.randint(0, len(url))
            with pytest.raises(ConfigurationError):
                _ = validate_base_url(url[:position] + character + url[position:])


class _Bound:
    _remaining: float

    def __init__(self, remaining: float) -> None:
        self._remaining = remaining

    def remaining(self) -> float:
        return self._remaining


@pytest.mark.parametrize("seed", range(3))
def test_backoff_and_bounded_delay_properties(seed: int) -> None:
    rng = random.Random(seed)  # noqa: S311 - deterministic properties, not crypto
    for retry_number in range(1, 20):
        cap = min(8.0, 2.0 ** (retry_number - 1))
        for _ in range(20):
            delay = backoff(retry_number, rng.random())
            assert cap * 0.5 <= delay <= cap
            assert 0.5 <= delay <= 8.0
    for _ in range(100):
        delay = rng.uniform(0.0, 100.0)
        bounds: list[_Bound | None] = [
            None if rng.random() < 0.3 else _Bound(rng.uniform(0.0, 100.0))
            for _ in range(rng.randint(0, 4))
        ]
        remaining = [bound.remaining() for bound in bounds if bound is not None]
        sleep, cut = bounded_delay(delay, bounds)
        assert 0.0 <= sleep <= delay
        if not remaining:
            assert sleep == delay
            assert cut is False
        else:
            earliest = min(remaining)
            assert sleep == (max(0.0, earliest) if delay >= earliest else delay)
            assert cut is (delay >= earliest)


@pytest.mark.parametrize("seed", range(3))
def test_huge_json_numbers_are_ignored_or_default(seed: int) -> None:
    rng = random.Random(seed)  # noqa: S311 - deterministic properties, not crypto
    for _ in range(10):
        digits = "".join(rng.choice("0123456789") for _ in range(rng.randint(20, 5000)))
        if digits[0] == "0":
            digits = "1" + digits[1:]
        body = (
            f'{{"id":"abc","depth":{digits},"credits":-{digits},'
            f'"latitude":{digits},"longitude":0,"unknown":{digits}}}'
        ).encode()
        wire = decode_response_json(body)
        search = decode_search(wire)
        assert search.id == "abc"
        assert search.depth is None
        if search.coordinates is not None:
            assert math.isfinite(search.coordinates.latitude)
            assert math.isfinite(search.coordinates.longitude)
        assert decode_account(wire, meta=_meta()).credits == 0


@pytest.mark.parametrize("seed", range(2))
def test_webhook_signing_roundtrip_and_tamper_rejection(seed: int) -> None:
    rng = random.Random(seed)  # noqa: S311 - deterministic properties, not crypto
    for _ in range(10):
        key = "".join(rng.choice("0123456789abcdef") for _ in range(96))
        timestamp = int(time.time())
        headers = sign_webhook_for_testing(SAMPLE_WEBHOOK_BODY, key, timestamp)
        event = verify_webhook(SAMPLE_WEBHOOK_BODY, headers, key)
        assert event.search.id == "k3N8y7xBDvJMlXgY6JpzKr14jGZamoQg"
        tampered = SAMPLE_WEBHOOK_BODY[:-1] + b" " + SAMPLE_WEBHOOK_BODY[-1:]
        with pytest.raises(alsoasked.WebhookVerificationError):
            _ = verify_webhook(tampered, headers, key)
