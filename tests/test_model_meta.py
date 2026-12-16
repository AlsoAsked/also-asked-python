"""Models ignore ``meta`` in equality; Python has no model serialisation API."""

from __future__ import annotations

import dataclasses
import datetime as dt

import alsoasked

NOW = dt.datetime(2026, 12, 1, tzinfo=dt.UTC)


def meta(request_id: str) -> alsoasked.ResponseMeta:
    return alsoasked.ResponseMeta(
        request_id=request_id,
        ray_id=None,
        credits=1,
        rate_limit=None,
        idempotency_key=None,
        replayed=False,
    )


def test_models_equality_ignores_meta() -> None:
    account = alsoasked.Account(
        id="acct",
        name="name",
        email="email@example.test",
        plan_type="free",
        credits=1,
        plan_credits=1,
        pay_as_you_go_credits=0,
        credits_reset_at=NOW,
        registered_at=NOW,
        meta=meta("req_1"),
    )
    assert account == dataclasses.replace(account, meta=meta("req_2"))
    assert account != dataclasses.replace(account, credits=2)

    search = alsoasked.Search(
        id="abc123",
        language="en",
        region="gb",
        coordinates=None,
        status="success",
        deleted=False,
        depth=2,
        cached=False,
        created_at=NOW,
        updated_at=NOW,
        cached_at=None,
        queries=(),
        meta=meta("req_1"),
    )
    assert search == dataclasses.replace(search, meta=meta("req_2"))
    assert search != dataclasses.replace(search, status="running")

    page = alsoasked.SearchPage(results=(), total=0, page=1, meta=meta("req_1"))
    assert page == dataclasses.replace(page, meta=meta("req_2"))
    assert page != dataclasses.replace(page, page=2)
    # Python models have no JSON or other serialisation API: models are frozen dataclasses returned
    # to callers, and ``meta`` is excluded from equality via ``compare=False``. There is no SDK
    # serialisation form from which to omit it.
