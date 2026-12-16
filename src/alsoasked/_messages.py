"""Error-message fragments shared by the transport and both clients."""

import datetime as dt
from collections.abc import Sequence
from dataclasses import dataclass, replace
from typing import cast

from alsoasked._defaults import BODY_EXCERPT_LIMIT, IDEMPOTENCY_KEY_RETENTION
from alsoasked._models import ResponseMeta

REDACTED = "[redacted]"


def redact_text(text: str, secret: str | None) -> str:
    """Replace a secret in text that came from outside the SDK.

    Args:
        text: The text from the server, or a transport exception.
        secret: The client's API key, or ``None``/empty for no redaction.

    Returns:
        The text with every occurrence of ``secret`` replaced by ``[redacted]``.
    """
    if not secret:
        return text
    # Existing placeholders are left alone so applying redaction to text that already passed
    # through an error path cannot replace part of a placeholder when the key is short.
    if REDACTED not in text:
        return text.replace(secret, REDACTED)
    return REDACTED.join(part.replace(secret, REDACTED) for part in text.split(REDACTED))


def redact_json(value: object, secret: str | None) -> object:
    """Return a JSON value with every string redacted of the client's API key.

    Args:
        value: A decoded JSON value.
        secret: The client's API key, or ``None``/empty for no redaction.

    Returns:
        The value with string contents redacted; keys and non-strings are unchanged.
    """
    if not secret:
        return value
    if isinstance(value, str):
        return redact_text(value, secret)
    if isinstance(value, list):
        items = cast("list[object]", value)
        return [redact_json(item, secret) for item in items]
    if isinstance(value, dict):
        mapping = cast("dict[object, object]", value)
        return {key: redact_json(item, secret) for key, item in mapping.items()}
    return value


def rfc3339(moment: dt.datetime) -> str:
    """Format a UTC timestamp as RFC 3339.

    Args:
        moment: The time to format.

    Returns:
        The ``YYYY-MM-DDTHH:MM:SSZ`` text.
    """
    return moment.astimezone(dt.UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def call_perform_with_key(key: str) -> str:
    """Return the safe-resend instruction for a search whose outcome is unknown.

    Args:
        key: The idempotency key to resend with.

    Returns:
        The instruction.
    """
    return (
        f'perform_search(terms, idempotency_key="{key}") again within 24 hours of the first '
        "attempt, with the same terms in the same order and the same options."
    )


def body_excerpt(body: bytes, secret: str | None = None) -> str:
    """Return the UTF-8 replacement text of at most the excerpt limit, redacted of a secret.

    Args:
        body: The raw body.
        secret: The client's API key to replace with ``[redacted]``, if any.

    Returns:
        The excerpt, redacted before truncating so no part of a repeated key remains.
    """
    return redact_text(body.decode("utf-8", errors="replace"), secret)[:BODY_EXCERPT_LIMIT]


def _moment(timestamp: float | None) -> str:
    when = (
        dt.datetime.now(dt.UTC)
        if timestamp is None
        else dt.datetime.fromtimestamp(timestamp, tz=dt.UTC)
    )
    return rfc3339(when)


def request_suffix(
    request_ids: Sequence[str],
    ray_ids: Sequence[str],
    *,
    method: str,
    path: str,
    last_response_at: float | None,
    last_attempt_at: float | None,
) -> str:
    """Return the request-identifying sentence appended to an error message.

    Args:
        request_ids: Every request ID seen, in order.
        ray_ids: Every Ray ID seen, in order.
        method: The HTTP method.
        path: The request path.
        last_response_at: When the last response arrived, if any.
        last_attempt_at: When the last attempt was sent, if no response arrived.

    Returns:
        The suffix, beginning with a space.
    """
    if request_ids:
        return f" Request IDs: {', '.join(request_ids)}."
    if ray_ids:
        when = _moment(last_response_at if last_response_at is not None else last_attempt_at)
        return f" No request ID; Ray ID {ray_ids[-1]}, last response at {when}, {method} {path}."
    if last_response_at is not None:
        return f" No request ID; last response at {_moment(last_response_at)}, {method} {path}."
    return f" No response; last attempt sent at {_moment(last_attempt_at)}, {method} {path}."


@dataclass(frozen=True, slots=True)
class RequestIdentity:
    """The request an error belongs to: the facts its request-ID sentence reports.

    Attributes:
        request_ids: Every request ID the request's attempts saw, in order.
        ray_ids: Every Ray ID the request's attempts saw, in order.
        method: The HTTP method.
        path: The request path.
        last_response_at: When the last response arrived, if any.
        last_attempt_at: When the last attempt was sent, if any.
        not_sent: Whether the call's time limit had passed before its first attempt.
        known_search_id: The search ``perform_search`` created, for the error of a poll that
            failed after it; ``None`` for every other error.
    """

    request_ids: tuple[str, ...]
    ray_ids: tuple[str, ...]
    method: str
    path: str
    last_response_at: float | None = None
    last_attempt_at: float | None = None
    not_sent: bool = False
    known_search_id: str | None = None

    @property
    def request_sentence(self) -> str:
        """The request-ID sentence, beginning with a space."""
        if self.not_sent:
            where = f"{self.method} {self.path}"
            return f" No request was sent, {where}."
        return request_suffix(
            self.request_ids,
            self.ray_ids,
            method=self.method,
            path=self.path,
            last_response_at=self.last_response_at,
            last_attempt_at=self.last_attempt_at,
        )

    @property
    def suffix(self) -> str:
        """The sentences that end an error message, beginning with a space.

        The sentence that says the search exists, when the identity knows one, comes before the
        request-ID sentence.
        """
        if self.known_search_id is None:
            return self.request_sentence
        return f" {search_known_sentence(self.known_search_id)}{self.request_sentence}"


def redact_identity(identity: RequestIdentity, secret: str | None) -> RequestIdentity:
    """Return an identity with the client's API key scrubbed from its server IDs.

    Args:
        identity: The request identity.
        secret: The client's API key.

    Returns:
        The identity with request and Ray IDs redacted.
    """
    if not secret:
        return identity
    return replace(
        identity,
        request_ids=tuple(redact_text(item, secret) for item in identity.request_ids),
        ray_ids=tuple(redact_text(item, secret) for item in identity.ray_ids),
    )


def redact_meta(meta: ResponseMeta, secret: str | None) -> ResponseMeta:
    """Return metadata with the client's API key scrubbed from its server IDs.

    Args:
        meta: The response metadata.
        secret: The client's API key.

    Returns:
        The metadata with request and Ray IDs redacted.
    """
    if not secret:
        return meta
    return replace(
        meta,
        request_id=None if meta.request_id is None else redact_text(meta.request_id, secret),
        ray_id=None if meta.ray_id is None else redact_text(meta.ray_id, secret),
    )


def search_known_sentence(search_id: str) -> str:
    """Return the sentence an error of ``perform_search`` gets once the search exists.

    Args:
        search_id: The search the call created.

    Returns:
        The sentence.
    """
    return (
        f"Search {search_id} was created. To keep waiting for it, "
        f'call wait_for_search("{search_id}"); don\'t perform it again.'
    )


def attempts_phrase(attempts: int) -> str:
    """Return ``1 attempt`` or ``N attempts``.

    Args:
        attempts: The attempts sent.

    Returns:
        The phrase.
    """
    return f"{attempts} attempt" if attempts == 1 else f"{attempts} attempts"


def outcome_unknown_message(
    *,
    key: str | None,
    first_sent_at: dt.datetime,
    conflict: bool,
    attempts: int,
    identity: RequestIdentity,
) -> str:
    """Build the outcome-unknown message with the safe-resend instruction.

    Args:
        key: The idempotency key to resend with.
        first_sent_at: When the first attempt was sent.
        conflict: Whether the 409 budget ended the call.
        attempts: The attempts sent.
        identity: The request the error belongs to.

    Returns:
        The message, ending with the request-ID sentence.
    """
    retry_before = first_sent_at + dt.timedelta(seconds=IDEMPOTENCY_KEY_RETENTION)
    if conflict:
        detail = (
            ": another request is still using the idempotency key. The search may have been "
            "created and charged. The key becomes usable again within 6 minutes."
        )
        lead = "To get the search without paying twice, call"
    else:
        detail = ". The search may have been created and charged."
        lead = "To get it without paying twice, call"
    same_inputs = "with the same terms in the same order and the same options."
    resend = (
        f'perform_search(terms, idempotency_key="{key}") again before '
        f"{rfc3339(retry_before)}, {same_inputs}"
    )
    return (
        " ".join(
            [
                f"No usable response from POST /search after {attempts_phrase(attempts)}{detail}",
                lead,
                resend,
            ]
        )
        + identity.suffix
    )


def wait_timeout_message(search_id: str, identity: RequestIdentity | None) -> str:
    """Build the message of a wait that outlived its bound.

    Args:
        search_id: The search that is still running.
        identity: The request the error belongs to, or ``None`` when no request was sent.

    Returns:
        The message.
    """
    still_running = f'Search {search_id} is still running. Call wait_for_search("{search_id}")'
    return (
        still_running
        + " to keep waiting; don't perform it again."
        + ("" if identity is None else identity.request_sentence)
    )


def deleted_message(search_id: str, identity: RequestIdentity, *, while_waiting: bool) -> str:
    """Build the message of a search that is deleted.

    Args:
        search_id: The deleted search.
        identity: The request the error belongs to.
        while_waiting: Whether the search was deleted during a wait, not replayed deleted.

    Returns:
        The message.
    """
    if while_waiting:
        text = (
            f"Search {search_id} was deleted while waiting for it. "
            "Perform a new search to get results."
        )
    else:
        text = f"Search {search_id} was deleted. Perform a new search with a new idempotency_key."
    return text + identity.request_sentence


def decode_failure_message(
    status: int,
    identity: RequestIdentity,
    *,
    resend_key: str | None = None,
    encoding: str | None = None,
) -> str:
    """Build the message of a response whose body doesn't decode.

    Args:
        status: The HTTP status.
        identity: The request the error belongs to.
        resend_key: The idempotency key of a POST whose earlier attempt had an unknown outcome;
            ``None`` for any other response.
        encoding: The Content-Encoding this runtime can't decode, if that is why.

    Returns:
        The message.
    """
    reason = (
        "" if encoding is None else f" This runtime can't decode its content encoding {encoding!r}."
    )
    if resend_key is not None:
        lead = f"POST /search returned {status} with a body that doesn't decode,"
        return (
            " ".join(
                [
                    lead,
                    "after an attempt whose outcome was unknown.",
                    "The search may have been created and charged.",
                    "To get it without paying twice, call",
                    call_perform_with_key(resend_key),
                ]
            )
            + reason
            + identity.suffix
        )
    return (
        f"The AlsoAsked API returned HTTP {status} with a body that doesn't decode."
        + reason
        + identity.suffix
    )
