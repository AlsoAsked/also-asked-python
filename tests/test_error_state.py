"""Every error keeps its public fields through pickle and deepcopy."""

import copy
import datetime as dt
import pickle

import pytest

import alsoasked
from alsoasked import _errors
from alsoasked._models import FieldError, SearchInputs

_SEARCH_INPUTS = SearchInputs(
    terms=("shoes",),
    language=None,
    region=None,
    depth=None,
    fresh=None,
    notify_webhooks=None,
    coordinates=None,
)
_NOW = dt.datetime(2026, 12, 7, tzinfo=dt.UTC)


def _method_error() -> alsoasked.MethodNotAllowedError:
    error = alsoasked.MethodNotAllowedError("m", status_code=405)
    error._allow = "POST"  # pyright: ignore[reportPrivateUsage]
    return error


def _validation_error() -> alsoasked.ValidationError:
    error = alsoasked.ValidationError("m", status_code=422)
    error._field_errors = (FieldError(field="terms", message="bad"),)  # pyright: ignore[reportPrivateUsage]
    return error


def _rate_limit_error() -> alsoasked.RateLimitError:
    error = alsoasked.RateLimitError("m", status_code=429)
    error._set_resume_page(3)  # pyright: ignore[reportPrivateUsage]
    return error


def _instances() -> list[alsoasked.AlsoAskedError]:
    return [
        alsoasked.AlsoAskedError("m", request_id="r", ray_id="y", credits=1, retry_after=1.0),
        alsoasked.ConfigurationError("m"),
        alsoasked.InvalidArgumentError("terms"),
        alsoasked.APIError("m", status_code=500),
        alsoasked.AuthenticationError("m", status_code=401),
        _method_error(),
        _validation_error(),
        _rate_limit_error(),
        alsoasked.UnexpectedResponseError("m", status_code=302, location="/elsewhere"),
        alsoasked.APIConnectionError("m", attempts=2),
        alsoasked.APITimeoutError("m", attempts=2),
        alsoasked.SearchOutcomeUnknownError(
            "m",
            idempotency_key="key",
            search_inputs=_SEARCH_INPUTS,
            first_sent_at=_NOW,
            retry_before=_NOW,
            attempts=2,
        ),
        alsoasked.SearchWaitTimeoutError(
            "m", search_id="s", last_search=None, idempotency_key="key"
        ),
        alsoasked.SearchDeletedError("m", search_id="s", idempotency_key="key"),
        alsoasked.InsufficientPlanError("m", status_code=402),
        alsoasked.InsufficientCreditsError("m", status_code=402),
        alsoasked.BadRequestError("m", status_code=400),
        alsoasked.IdempotencyKeyMismatchError("m", status_code=422),
        alsoasked.NotFoundError("m", status_code=404),
        alsoasked.UnknownEndpointError("m", status_code=404),
        alsoasked.ServerError("m", status_code=500),
        alsoasked.WebhookVerificationError("signature_mismatch", "m"),
        alsoasked.WebhookMalformedBodyError("m"),
        alsoasked.WebhookBodyTooLargeError(10),
    ]


def _public_properties(error: alsoasked.AlsoAskedError) -> list[str]:
    names = [
        "message",
        "retryable",
        "request_id",
        "ray_id",
        "credits",
        "rate_limit",
        "retry_after",
        "search_id",
    ]
    if isinstance(error, (_errors.APIError, _errors.UnexpectedResponseError)):
        names += ["status_code", "request_ids", "ray_ids", "attempts", "idempotency_key"]
    if isinstance(error, _errors.APIError):
        names += ["type", "content_type", "body_excerpt"]
    if isinstance(error, _errors.UnexpectedResponseError):
        names += ["content_type", "body_excerpt", "location"]
    if isinstance(error, _errors.APIConnectionError):
        names += ["request_ids", "ray_ids", "attempts", "idempotency_key"]
    if isinstance(error, _errors.SearchOutcomeUnknownError):
        names += [
            "search_inputs",
            "first_sent_at",
            "retry_before",
            "request_ids",
            "ray_ids",
            "attempts",
            "idempotency_key",
        ]
    if isinstance(error, _errors.SearchWaitTimeoutError):
        names += ["last_search", "idempotency_key"]
    if isinstance(error, _errors.SearchDeletedError):
        names.append("idempotency_key")
    if isinstance(error, _errors.WebhookVerificationError):
        names.append("reason")
    if isinstance(error, _errors.WebhookBodyTooLargeError):
        names.append("max_body_bytes")
    if isinstance(error, _errors.InvalidArgumentError):
        names.append("argument")
    if isinstance(error, _errors.MethodNotAllowedError):
        names.append("allow")
    if isinstance(error, _errors.ValidationError):
        names.append("field_errors")
    if isinstance(error, _errors.RateLimitError):
        names.append("page")
    return names


@pytest.mark.parametrize("error", _instances(), ids=lambda error: type(error).__name__)  # pyright: ignore[reportAny]
def test_pickle_and_deepcopy_keep_every_field(error: alsoasked.AlsoAskedError) -> None:
    for clone in (pickle.loads(pickle.dumps(error)), copy.deepcopy(error)):  # noqa: S301
        assert vars(clone) == vars(error)
        for name in _public_properties(error):
            assert getattr(clone, name) == getattr(error, name)
        assert clone.__cause__ is None
        assert repr(clone) == repr(error)
