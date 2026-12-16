"""Table-driven tests for the pure retry policy."""

import pytest

from alsoasked._policy import Done, Raise, Retry, backoff, bounded_delay, classify, is_server_error


class _Bound:
    _remaining: float | None

    def __init__(self, remaining: float | None) -> None:
        self._remaining = remaining

    def remaining(self) -> float | None:
        return self._remaining


def action(
    status: int,
    *,
    typed_status: str | None = None,
    is_post: bool = False,
    poll: bool = False,
    retry_after: float | None = None,
    retry_number: int = 1,
    conflict_attempt: int = 1,
    max_retry_wait: float = 60.0,
    draw: float = 0.0,
) -> Done | Raise | Retry:
    return classify(
        status,
        typed_status=typed_status,
        is_post=is_post,
        poll=poll,
        retry_after=retry_after,
        retry_number=retry_number,
        conflict_attempt=conflict_attempt,
        max_retry_wait=max_retry_wait,
        draw=lambda: draw,
    )


@pytest.mark.parametrize(
    ("status", "expected"),
    [
        (200, Done),
        (204, Done),
        (302, Raise),
        (400, Raise),
        (401, Raise),
        (402, Raise),
        (403, Raise),
        (404, Raise),
        (422, Raise),
        (525, Raise),
        (526, Raise),
    ],
)
def test_classify_response_classes(status: int, expected: type[Done | Raise]) -> None:
    assert isinstance(action(status), expected)


@pytest.mark.parametrize("status", [500, 502, 503, 599])
@pytest.mark.parametrize(("typed_status", "ambiguous"), [(None, True), ("internal_server", False)])
def test_classify_untyped_and_typed_server_retries(
    status: int, typed_status: str | None, ambiguous: bool
) -> None:
    result = action(status, typed_status=typed_status, is_post=True)
    assert isinstance(result, Retry)
    assert result.ambiguous is ambiguous
    assert result.rate_limited is False


@pytest.mark.parametrize(
    ("retry_after", "poll", "max_retry_wait", "expected"),
    [
        (None, False, 60.0, Retry),
        (60.0, False, 60.0, Retry),
        (60.1, False, 60.0, Raise),
        (61.0, True, 60.0, Retry),
        (None, True, 60.0, Retry),
    ],
)
def test_classify_429_retry_table(
    retry_after: float | None, poll: bool, max_retry_wait: float, expected: type[Raise | Retry]
) -> None:
    result = action(
        429,
        poll=poll,
        retry_after=retry_after,
        max_retry_wait=max_retry_wait,
    )
    assert isinstance(result, expected)
    if isinstance(result, Retry):
        assert result.rate_limited is True


@pytest.mark.parametrize("is_post", [False, True])
@pytest.mark.parametrize("typed_status", [None, "conflict", "idempotency_key_in_progress"])
def test_classify_409_table(is_post: bool, typed_status: str | None) -> None:
    result = action(409, typed_status=typed_status, is_post=is_post, retry_after=1.0)
    conflict = is_post and typed_status == "idempotency_key_in_progress"
    if conflict:
        assert isinstance(result, Retry)
        assert result.conflict is True
    else:
        assert isinstance(result, Raise)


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
    assert bounded_delay(1.0, [_Bound(1.0)]) == (1.0, True)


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
