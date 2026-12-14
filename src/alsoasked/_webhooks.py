"""Webhook verification."""

import datetime as dt
import hashlib
import hmac
import re
from collections.abc import Mapping, Sequence
from typing import Final, cast

from alsoasked._codec import DecodeError, decode_webhook
from alsoasked._enums import WebhookVerificationReason
from alsoasked._errors import (
    ConfigurationError,
    WebhookMalformedBodyError,
    WebhookVerificationError,
)
from alsoasked._models import WebhookEvent

__all__ = ["verify_webhook"]

TOLERANCE_SECONDS: Final = 300
TIMESTAMP_PATTERN: Final = re.compile(r"^[0-9]{1,12}$")
SIGNATURE_PATTERN: Final = re.compile(r"^[0-9a-fA-F]{96}$")


def _normalise_headers(headers: Mapping[object, object]) -> dict[str, object]:
    """Decode byte header names and values into text for ``_header``.

    Args:
        headers: The request headers, as a framework or test provides them.

    Returns:
        Header names as text, values unchanged.
    """
    normalised: dict[str, object] = {}
    for key, value in headers.items():
        name = key.decode("latin-1") if isinstance(key, bytes) else key
        if isinstance(name, str):
            normalised[name] = value
    return normalised


def _first_element(text: str) -> str:
    return text.partition(",")[0].strip(" \t")


def _header_text(value: object) -> str | None:
    """Return a header's first value, trimmed; one that is empty after trimming is missing.

    Args:
        value: The header's value: text, bytes, or a list of either.

    Returns:
        The first value, or ``None`` when there is none or it is empty.
    """
    raw = value
    if not isinstance(raw, bytes | str):
        if not isinstance(raw, Sequence):
            return None
        raw = raw[0] if raw else None
    if isinstance(raw, bytes):
        raw = raw.decode("latin-1")
    if not isinstance(raw, str):
        return None
    return _first_element(raw) or None


def _header(headers: Mapping[str, object], name: str) -> str | None:
    lower = name.lower()
    for key, value in headers.items():
        if key.lower() == lower:
            return _header_text(value)
    return None


def _is_printable_ascii(character: str) -> bool:
    """Return whether a character is printable ASCII other than the space.

    Args:
        character: One character.

    Returns:
        True for ``!`` to ``~``.
    """
    return "!" <= character <= "~"


def _verify_signing_key(signing_key: str) -> None:
    raw_key = cast("object", signing_key)
    if not isinstance(raw_key, str):
        msg = "The webhook signing key must be a string."
        raise ConfigurationError(msg)
    if not raw_key or not _is_printable_ascii(raw_key[0]) or not _is_printable_ascii(raw_key[-1]):
        msg = (
            "The webhook signing key is empty, or its first or last character is a space, a "
            "control character or outside printable ASCII."
        )
        raise ConfigurationError(msg)


def verify_webhook(
    raw_body: bytes,
    headers: Mapping[str, str | Sequence[str]],
    signing_key: str,
) -> WebhookEvent:
    """Verify a webhook event's signature, then parse it.

    Call it inside the request handler, then queue the event or its ``search.id``; never queue the
    raw request to verify later, because the timestamp is only valid for 300 seconds. Answer
    ``WebhookVerificationError`` with 401, ``WebhookMalformedBodyError`` with a 2xx and a log line,
    and ignore an event whose ``environment`` isn't the one your app is set up for.

    The checks run in a fixed order: both headers are present, the timestamp is well-formed, the
    signature is well-formed, the signature matches, the timestamp is within 300 seconds either
    way, the body is JSON (a body that starts with a byte order mark isn't), and its format is
    known. A signing key that is empty, or whose first or last character is a space, a control
    character or outside printable ASCII, raises ``ConfigurationError``. This form has no body
    cap: you already hold the body.

    Args:
        raw_body: The request body exactly as received, as bytes (Django ``request.body``, Flask
            ``request.get_data()``, Starlette ``await request.body()``). A parsed or re-encoded
            body fails with the reason ``signature_mismatch``.
        headers: The request headers. Names are matched case-insensitively, and a list-valued
            header uses its first value, as does a single value that joins several with a comma
            (``sig, other`` is ``sig``). A header that is empty after trimming spaces and tabs
            counts as missing.
        signing_key: The webhook signing key, usually from ``ALSOASKED_WEBHOOK_SIGNING_KEY``. It
            never appears in a message.

    Returns:
        The verified event.

    Examples:
        >>> event = verify_webhook(request.body, request.headers, signing_key)
        >>> if event.environment == client.environment:
        ...     queue(event.search.id)

    Raises:
        ConfigurationError: If the signing key isn't a string, is empty, or its first or last
            character is a space, a control character or outside printable ASCII.
        TypeError: If ``raw_body`` isn't ``bytes``, for example a parsed object.
        WebhookMalformedBodyError: If the signature is valid but the body isn't a v1 or v1.1 event.
        WebhookVerificationError: If a header is missing or malformed, the signature doesn't match
            or the timestamp is outside the tolerance.
    """  # noqa: DOC503 - the signing-key check is in a helper
    _verify_signing_key(signing_key)
    if not isinstance(raw_body, bytes):  # pyright: ignore[reportUnnecessaryIsInstance]
        msg = (  # type: ignore[unreachable]
            "raw_body must be bytes: pass the raw request body, not a parsed object (Django: "
            "request.body; Flask: request.get_data(); Starlette and FastAPI: await request.body())."
        )
        raise TypeError(msg)  # pyright: ignore[reportUnreachable]
    normalised = _normalise_headers(cast("Mapping[object, object]", headers))
    timestamp = _header(normalised, "X-AlsoAsked-Timestamp")
    signature = _header(normalised, "X-AlsoAsked-Signature")
    if timestamp is None or signature is None:
        raise WebhookVerificationError(
            WebhookVerificationReason.MISSING_HEADER,
            "The webhook signature or timestamp header is missing.",
        )
    if TIMESTAMP_PATTERN.fullmatch(timestamp) is None:
        raise WebhookVerificationError(
            WebhookVerificationReason.INVALID_TIMESTAMP,
            "The webhook timestamp header isn't 1 to 12 ASCII digits.",
        )
    if SIGNATURE_PATTERN.fullmatch(signature) is None:
        raise WebhookVerificationError(
            WebhookVerificationReason.INVALID_SIGNATURE_FORMAT,
            "The webhook signature header isn't 96 hexadecimal characters.",
        )
    mac = hmac.new(signing_key.encode("utf-8"), digestmod=hashlib.sha384)
    mac.update(raw_body)
    mac.update(b".")
    mac.update(timestamp.encode("ascii"))
    expected = mac.hexdigest()
    if not hmac.compare_digest(expected, signature.lower()):
        if re.fullmatch(r"[0-9a-fA-F]{96}", signing_key) is None:
            message = (
                "The webhook signature doesn't match the body, and the signing key doesn't look "
                "like a webhook signing key (96 hex characters); this looks like an API key."
            )
        else:
            message = (
                "The webhook signature doesn't match the body. The usual cause is a body that "
                "was parsed and serialised again: verify the raw request body."
            )
        raise WebhookVerificationError(WebhookVerificationReason.SIGNATURE_MISMATCH, message)
    now = _now()
    skew = abs(now - int(timestamp))
    if skew > TOLERANCE_SECONDS:
        raise WebhookVerificationError(
            WebhookVerificationReason.TIMESTAMP_OUTSIDE_TOLERANCE,
            "The webhook is authentic but its timestamp is more than 300 seconds old or ahead.",
        )
    try:
        return decode_webhook(raw_body)
    except DecodeError as exc:
        msg = "The webhook body is authentic but empty, not a JSON object or can't be decoded."
        raise WebhookMalformedBodyError(msg) from exc


# Replaced through the webhook clock seam by conformance tests.
def _now() -> float:  # pragma: no cover
    return dt.datetime.now(dt.UTC).timestamp()
