"""Table-driven tests for the pure retry policy."""

import pytest

from alsoasked._policy import Done, Raise, Retry, backoff, bounded_delay, classify, is_server_error


class _Bound:
    _remaining: float | None

    def __init__(self, remaining: float | None) -> None:
        self._remaining = remaining

    def remaining(self) -> float | None:
        return self._remaining


def test_classify_response_classes() -> None:
    draw = iter([0.0]).__next__
    assert isinstance(
        classify(
            200,
            typed_status=None,
            is_post=False,
            poll=False,
            retry_after=None,
            retry_number=1,
            conflict_attempt=1,
            max_retry_wait=60.0,
            draw=draw,
        ),
        Done,
    )
    assert isinstance(
        classify(
            302,
            typed_status=None,
            is_post=False,
            poll=False,
            retry_after=None,
            retry_number=1,
            conflict_attempt=1,
            max_retry_wait=60.0,
            draw=draw,
        ),
        Raise,
    )
    assert isinstance(
        classify(
            400,
            typed_status=None,
            is_post=False,
            poll=False,
            retry_after=None,
            retry_number=1,
            conflict_attempt=1,
            max_retry_wait=60.0,
            draw=draw,
        ),
        Raise,
    )
    assert isinstance(
        classify(
            409,
            typed_status=None,
            is_post=False,
            poll=False,
            retry_after=None,
            retry_number=1,
            conflict_attempt=1,
            max_retry_wait=60.0,
            draw=draw,
        ),
        Raise,
    )
    assert isinstance(
        classify(
            525,
            typed_status=None,
            is_post=False,
            poll=False,
            retry_after=None,
            retry_number=1,
            conflict_attempt=1,
            max_retry_wait=60.0,
            draw=draw,
        ),
        Raise,
    )
    assert isinstance(
        classify(
            526,
            typed_status=None,
            is_post=False,
            poll=False,
            retry_after=None,
            retry_number=1,
            conflict_attempt=1,
            max_retry_wait=60.0,
            draw=draw,
        ),
        Raise,
    )


def test_conflict_retry_uses_its_own_counter() -> None:
    action = classify(
        409,
        typed_status="idempotency_key_in_progress",
        is_post=True,
        poll=False,
        retry_after=1.0,
        retry_number=1,
        conflict_attempt=2,
        max_retry_wait=60.0,
        draw=lambda: 0.5,
    )
    assert isinstance(action, Retry)
    assert action.conflict is True
    assert action.delay == 2.5


@pytest.mark.parametrize("typed_status", [None, "conflict"])
def test_an_untyped_conflict_is_never_retried(typed_status: str | None) -> None:
    action = classify(
        409,
        typed_status=typed_status,
        is_post=True,
        poll=False,
        retry_after=1.0,
        retry_number=1,
        conflict_attempt=1,
        max_retry_wait=60.0,
        draw=lambda: 0.5,
    )
    assert isinstance(action, Raise)


def test_rate_limit_wait_budget_and_poll_rule() -> None:
    over = classify(
        429,
        typed_status=None,
        is_post=False,
        poll=False,
        retry_after=61.0,
        retry_number=1,
        conflict_attempt=1,
        max_retry_wait=60.0,
        draw=lambda: 0.0,
    )
    assert isinstance(over, Raise)
    poll = classify(
        429,
        typed_status=None,
        is_post=False,
        poll=True,
        retry_after=61.0,
        retry_number=1,
        conflict_attempt=1,
        max_retry_wait=60.0,
        draw=lambda: 0.0,
    )
    assert isinstance(poll, Retry)
    assert poll.rate_limited is True


def test_backoff_and_bounded_delay() -> None:
    assert backoff(1, 0.0) == 0.5
    assert backoff(2, 1.0) == 2.0
    assert bounded_delay(10.0, [_Bound(1.5), None]) == (1.5, True)
    assert bounded_delay(1.0, [_Bound(2.0)]) == (1.0, False)


@pytest.mark.parametrize("status", [500, 502, 503])
def test_server_errors_are_retryable(status: int) -> None:
    action = classify(
        status,
        typed_status="internal_server",
        is_post=True,
        poll=False,
        retry_after=None,
        retry_number=1,
        conflict_attempt=1,
        max_retry_wait=60.0,
        draw=lambda: 0.0,
    )
    assert isinstance(action, Retry)
    assert action.ambiguous is False


def test_only_statuses_500_through_599_are_server_errors() -> None:
    assert not is_server_error(499)
    assert is_server_error(500)
    assert is_server_error(599)
    assert not is_server_error(600)
    assert not is_server_error(699)
    for status, expected in ((599, Retry), (600, Raise)):
        action = classify(
            status,
            typed_status=None,
            is_post=False,
            poll=False,
            retry_after=None,
            retry_number=1,
            conflict_attempt=1,
            max_retry_wait=60.0,
            draw=lambda: 0.0,
        )
        assert isinstance(action, expected), status
