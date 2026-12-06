# The stub's bodies only raise NotImplementedError, so no parameter is read yet. Remove this
# line with the first real body (plan section 6 step 4).
# pyright: reportUnusedParameter=false
"""Webhook verification (plan sections 2.11 and 2.12)."""

from collections.abc import Mapping, Sequence

from alsoasked._models import WebhookEvent

__all__ = ["verify_webhook"]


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

    The checks run in a fixed order: the headers are present and well-formed, the signature
    matches, the timestamp is within 300 seconds either way, the body is JSON, and its format is
    known. A blank signing key, or one with whitespace at either end, raises
    ``ConfigurationError``. This form has no body cap: you already hold the body.

    Args:
        raw_body: The request body exactly as received, as bytes (Django ``request.body``, Flask
            ``request.get_data()``, Starlette ``await request.body()``). A parsed or re-encoded
            body fails with the reason ``signature_mismatch``.
        headers: The request headers. Names are matched case-insensitively, and a list-valued
            header uses its first value.
        signing_key: The webhook signing key, usually from ``ALSOASKED_WEBHOOK_SIGNING_KEY``. It
            never appears in a message.

    Returns:
        The verified event.

    Raises:
        NotImplementedError: Always; this is the signature-only stub.
    """
    raise NotImplementedError
