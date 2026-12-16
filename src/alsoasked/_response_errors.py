"""Turn a received response into the contract's error."""

import dataclasses
import math
from http import HTTPStatus
from typing import NoReturn, cast, final

from alsoasked._call import (
    SearchState,
)
from alsoasked._codec import DecodeError, decode_field_errors, decode_response_json
from alsoasked._errors import (
    APIError,
    AuthenticationError,
    BadRequestError,
    IdempotencyKeyMismatchError,
    InsufficientCreditsError,
    InsufficientPlanError,
    MethodNotAllowedError,
    NotFoundError,
    RateLimitError,
    ServerError,
    UnexpectedResponseError,
    UnknownEndpointError,
    ValidationError,
)
from alsoasked._failures import outcome_unknown_error, unexpected_response_error
from alsoasked._messages import (
    RequestIdentity,
    body_excerpt,
    redact_identity,
    redact_json,
    redact_meta,
    redact_text,
)
from alsoasked._models import FieldError, ResponseMeta
from alsoasked._policy import is_server_error
from alsoasked._response import Response, parse_retry_after, response_meta

_TYPED_ERRORS: dict[str, type[APIError]] = {
    "missing_api_key": AuthenticationError,
    "api_access_disabled": AuthenticationError,
    "invalid_api_key": AuthenticationError,
    "insufficient_plan": InsufficientPlanError,
    "insufficient_credits": InsufficientCreditsError,
    "invalid_body": BadRequestError,
    "not_found": NotFoundError,
    "unknown_endpoint": UnknownEndpointError,
    "method_not_allowed": MethodNotAllowedError,
    "validation": ValidationError,
    "idempotency_key_mismatch": IdempotencyKeyMismatchError,
    "rate_limit_exceeded": RateLimitError,
    "internal_server": ServerError,
}
# Cloudflare's 525 and 526 are origin TLS failures: a retry can't help.
_CLOUDFLARE_TLS = frozenset({525, 526})
_PROVES_NO_SEARCH = frozenset(
    {
        (HTTPStatus.BAD_REQUEST, "invalid_body"),
        (HTTPStatus.PAYMENT_REQUIRED, "insufficient_credits"),
        (HTTPStatus.UNPROCESSABLE_ENTITY, "validation"),
        (HTTPStatus.UNPROCESSABLE_ENTITY, "idempotency_key_mismatch"),
    }
)


@dataclasses.dataclass(frozen=True, slots=True)
class _Classified:
    cls: type[APIError]
    retryable: bool
    allow: str | None
    field_errors: tuple[FieldError, ...]
    typed_message: str | None


def classify_response(
    response: Response, body_type: str | None, body: dict[str, object] | None
) -> _Classified:
    retryable = is_server_error(response.status) and response.status not in _CLOUDFLARE_TLS
    if body_type is None:
        if response.status == HTTPStatus.TOO_MANY_REQUESTS:
            return _Classified(
                cls=RateLimitError,
                retryable=True,
                allow=None,
                field_errors=(),
                typed_message=None,
            )
        return _Classified(
            cls=APIError,
            retryable=retryable,
            allow=None,
            field_errors=(),
            typed_message=None,
        )
    raw_message = body.get("message") if body is not None else None
    # Every 429 is a RateLimitError, whatever its type; `type` keeps the body's own.
    rate_limited = response.status == HTTPStatus.TOO_MANY_REQUESTS
    cls = RateLimitError if rate_limited else _TYPED_ERRORS.get(body_type, APIError)
    if rate_limited or body_type in {"rate_limit_exceeded", "internal_server"}:
        retryable = True
    elif cls is not APIError:
        retryable = False
    return _Classified(
        cls=cls,
        retryable=retryable,
        allow=response.header("Allow") if cls is MethodNotAllowedError else None,
        field_errors=decode_field_errors(body.get("errors") if body else None)
        if cls in {ValidationError, IdempotencyKeyMismatchError}
        else (),
        typed_message=raw_message if isinstance(raw_message, str) else None,
    )


def _body_ray_id(body: dict[str, object] | None) -> str | None:
    if body is None:
        return None
    ray_id = body.get("ray_id")
    if not isinstance(ray_id, str) or not ray_id or "," in ray_id:
        return None
    return ray_id


def _is_json_integer(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _cloudflare_code(value: object) -> str:
    if isinstance(value, str) and value:
        return value
    if isinstance(value, int) and not isinstance(value, bool):
        return str(value)
    return "unknown"


def with_body_ray_id(
    meta: ResponseMeta,
    body: dict[str, object] | None,
    status: int,
) -> ResponseMeta:
    ray_id = _body_ray_id(body) if status >= HTTPStatus.MULTIPLE_CHOICES else None
    if meta.ray_id is not None or ray_id is None:
        return meta
    return dataclasses.replace(meta, ray_id=ray_id)


@final
class ResponseErrors:
    def __init__(self, api_key: str = "") -> None:
        self._api_key: str = api_key

    def typed_body(self, response: Response) -> tuple[str | None, dict[str, object] | None]:
        try:
            body = self.body_json(response)
        except DecodeError:
            return None, None
        if not isinstance(body, dict):
            return None, None
        typed = cast("dict[str, object]", body)
        status = typed.get("status")
        return (status if isinstance(status, str) else None), typed

    def raise_response_error(
        self,
        response: Response,
        *,
        attempts: int,
        idempotency_key: str | None,
        search_state: SearchState | None = None,
        search_id: str | None = None,
        identity: RequestIdentity,
        is_post: bool = False,
    ) -> NoReturn:
        body_type, body = self.typed_body(response)
        status = response.status
        if HTTPStatus.MULTIPLE_CHOICES <= status < HTTPStatus.BAD_REQUEST:
            self.raise_unexpected(
                response,
                attempts=attempts,
                idempotency_key=idempotency_key,
                search_state=search_state,
                identity=identity,
                is_post=is_post,
            )
        retry_after = parse_retry_after(response, now=response.arrived_at)
        meta = self.decode_response(
            response,
            idempotency_key=idempotency_key,
            replayed=response.replayed if is_post else False,
        )
        meta = with_body_ray_id(meta, body, response.status)
        identity = redact_identity(identity, self._api_key)
        meta = redact_meta(meta, self._api_key)
        classified = classify_response(response, body_type, body)
        cls = classified.cls
        if cls is NotFoundError:
            # The search is gone, so the sentence that says to keep waiting for it would 404 again.
            identity = dataclasses.replace(identity, known_search_id=None)
        message = (
            redact_text(classified.typed_message, self._api_key)
            if classified.typed_message is not None
            else self.untyped_message(response, body, retry_after)
        )
        message += self._wait_sentence(cls, classified.typed_message, response, body, retry_after)
        message += identity.suffix
        allow = None if classified.allow is None else redact_text(classified.allow, self._api_key)
        field_errors = tuple(
            FieldError(
                field=None if error.field is None else redact_text(error.field, self._api_key),
                message=redact_text(error.message, self._api_key),
            )
            for error in classified.field_errors
        )
        if search_state is not None:
            search_state.last_meta = meta
            search_state.last_retry_after = retry_after
            search_state.last_identity = identity
        error = cls(
            message,
            status_code=status,
            type=None if body_type is None else redact_text(body_type, self._api_key),
            request_ids=identity.request_ids,
            ray_ids=identity.ray_ids,
            attempts=attempts,
            idempotency_key=idempotency_key,
            content_type=None if body_type is not None else self.content_type(response),
            body_excerpt=None if body_type is not None else self.body_excerpt(response.body),
            retryable=classified.retryable,
            retry_after=retry_after,
            request_id=meta.request_id,
            ray_id=meta.ray_id,
            credits=meta.credits,
            rate_limit=meta.rate_limit,
            search_id=search_id or (search_state.search_id if search_state else None),
            cause=None,
            allow=allow,
            field_errors=field_errors,
        )
        # Only a typed 400 invalid_body, 402 insufficient_credits or 422 proves no search exists.
        if (
            search_state is not None
            and search_state.ambiguous
            and idempotency_key is not None
            and (status, body_type) not in _PROVES_NO_SEARCH
        ):
            self.raise_outcome_unknown(
                search_state,
                error,
                response=response,
                attempts=attempts,
                identity=identity,
                meta=meta,
                body=body,
            )
        raise error

    def _wait_sentence(
        self,
        cls: type[APIError],
        typed_message: str | None,
        response: Response,
        body: dict[str, object] | None,
        retry_after: float | None,
    ) -> str:
        if cls is not RateLimitError or (
            typed_message is None and self.states_wait(response, body, retry_after)
        ):
            return ""
        if retry_after is None:
            return " The response had no Retry-After; wait before retrying."
        return f" Retry after {math.ceil(retry_after)} seconds."

    @staticmethod
    def states_wait(
        response: Response, body: dict[str, object] | None, retry_after: float | None
    ) -> bool:
        return (
            response.status == HTTPStatus.TOO_MANY_REQUESTS
            and retry_after is not None
            and body is not None
            and _is_json_integer(body.get("status"))
        )

    def untyped_message(  # noqa: PLR0911 - one return per message shape
        self, response: Response, body: dict[str, object] | None, retry_after: float | None
    ) -> str:
        status = response.status
        if response.unsupported_encoding is not None:
            encoding = redact_text(response.unsupported_encoding, self._api_key)
            return (
                f"The response used the Content-Encoding {encoding!r}, which this SDK can't decode."
            )
        content_type = self.content_type(response)
        if body is not None:
            if _is_json_integer(body.get("status")):
                code = redact_text(_cloudflare_code(body.get("error_code")), self._api_key)
                ray = redact_text(
                    response.identifier("CF-Ray") or _body_ray_id(body) or "unknown",
                    self._api_key,
                )
                if status == HTTPStatus.TOO_MANY_REQUESTS and retry_after is not None:
                    return (
                        f"Cloudflare returned error {code} ({status}). Ray ID {ray}. "
                        f"Retry after {math.ceil(retry_after)} seconds."
                    )
                return f"Cloudflare returned error {code} ({status}). Ray ID {ray}."
            message = body.get("message")
            if isinstance(message, str):
                return redact_text(message, self._api_key)
        if status in {404, 405}:
            return (
                f"The AlsoAsked API didn't send this {status} response. "
                "Check the base URL and the HTTP method."
            )
        if status == HTTPStatus.FORBIDDEN:
            return (
                "The request was blocked before it reached the AlsoAsked API "
                f"({status}, {content_type or 'no content type'})."
            )
        if content_type is None:
            return f"The AlsoAsked API returned {status} with an empty body."
        return f"The AlsoAsked API returned {status} with a {content_type} body."

    def unexpected_error(
        self,
        response: Response,
        *,
        attempts: int,
        idempotency_key: str | None,
        search_state: SearchState | None = None,
        identity: RequestIdentity,
        is_post: bool = False,
    ) -> UnexpectedResponseError:
        meta = self.decode_response(
            response,
            idempotency_key=idempotency_key,
            replayed=response.replayed if is_post else False,
        )
        _, raw_body = self.typed_body(response)
        body = (
            None
            if raw_body is None
            else cast("dict[str, object]", redact_json(raw_body, self._api_key))
        )
        meta = with_body_ray_id(meta, body, response.status)
        identity = redact_identity(identity, self._api_key)
        meta = redact_meta(meta, self._api_key)
        raw_location = response.header("Location")
        location = None if raw_location is None else redact_text(raw_location, self._api_key)
        message = (
            f"The API redirected to {location}; redirects are never followed."
            if location is not None
            else "The API redirected without a Location header; redirects are never followed."
        )
        message += identity.suffix
        return unexpected_response_error(
            message,
            status=response.status,
            identity=identity,
            meta=meta,
            attempts=attempts,
            key=idempotency_key,
            content_type=self.content_type(response),
            excerpt=self.body_excerpt(response.body),
            location=location,
            retry_after=parse_retry_after(response, now=response.arrived_at),
            search_id=search_state.search_id if search_state else None,
            cause=None,
        )

    def raise_unexpected(
        self,
        response: Response,
        *,
        attempts: int,
        idempotency_key: str | None,
        search_state: SearchState | None = None,
        identity: RequestIdentity,
        is_post: bool = False,
    ) -> NoReturn:
        error = self.unexpected_error(
            response,
            attempts=attempts,
            idempotency_key=idempotency_key,
            search_state=search_state,
            identity=identity,
            is_post=is_post,
        )
        if (
            HTTPStatus.MULTIPLE_CHOICES <= response.status < HTTPStatus.BAD_REQUEST
            and search_state is not None
            and search_state.ambiguous
            and idempotency_key is not None
        ):
            self.raise_outcome_unknown(
                search_state,
                error,
                response=response,
                attempts=attempts,
                identity=identity,
            )
        raise error

    def raise_outcome_unknown(
        self,
        state: SearchState,
        last_error: BaseException,
        *,
        response: Response,
        attempts: int,
        identity: RequestIdentity,
        meta: ResponseMeta | None = None,
        body: dict[str, object] | None = None,
    ) -> NoReturn:
        if meta is None:
            meta = self.decode_response(response, idempotency_key=state.idempotency_key)
        if body is None and meta.ray_id is None:
            _, raw_body = self.typed_body(response)
            body = (
                None
                if raw_body is None
                else cast("dict[str, object]", redact_json(raw_body, self._api_key))
            )
        elif body is not None:
            body = cast("dict[str, object]", redact_json(body, self._api_key))
        meta = with_body_ray_id(meta, body, response.status)
        identity = redact_identity(identity, self._api_key)
        meta = redact_meta(meta, self._api_key)
        raise outcome_unknown_error(
            state,
            attempts=attempts,
            identity=identity,
            meta=meta,
            retry_after=parse_retry_after(response, now=response.arrived_at),
            cause=last_error,
        )

    def decode_response(
        self,
        response: Response,
        *,
        idempotency_key: str | None,
        replayed: bool = False,
        include_body_ray: bool = False,
    ) -> ResponseMeta:
        meta = response_meta(
            response,
            idempotency_key=idempotency_key,
            replayed=replayed,
        )
        if include_body_ray and meta.ray_id is None:
            _, body = self.typed_body(response)
            ray_id = _body_ray_id(body)
            if ray_id is not None:
                meta = dataclasses.replace(meta, ray_id=ray_id)
        return meta

    def body_json(self, response: Response) -> object:
        return decode_response_json(response.body, response.unsupported_encoding)

    def body_excerpt(self, body: bytes) -> str:
        return body_excerpt(body, self._api_key)

    def content_type(self, response: Response) -> str | None:
        value = response.header("Content-Type")
        return None if value is None else redact_text(value, self._api_key)
