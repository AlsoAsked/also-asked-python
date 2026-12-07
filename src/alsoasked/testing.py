"""Test helpers: sign a webhook body so your handler's tests can deliver it (plan section 2.11).

This is the only test helper in v1. Fake HTTP in your own tests with an httpx2 client on an
``httpx2.MockTransport``, passed as ``http_client``.
"""

import hashlib
import hmac
from typing import Final

__all__ = ["SAMPLE_WEBHOOK_BODY", "sign_webhook_for_testing"]

SAMPLE_WEBHOOK_BODY: Final[bytes] = (
    b'{"event_id":"SampleEventId0000000000000000000000","event_type":"search_succeeded",'
    b'"environment":"sandbox","id":"SampleSearchId000000000000000000","language":"en",'
    b'"region":"us","latitude":null,"longitude":null,"status":"success","deleted":false,'
    b'"depth":1,"cached":false,"created_at":"2026-12-01T12:00:00+00:00",'
    b'"updated_at":"2026-12-01T12:00:20+00:00","cached_at":null,"queries":[{"term":"coffee",'
    b'"status":"success","language_fallback":false,"region_fallback":false,"results":['
    b'{"question":"Is coffee good for you?","position":[0],"answer_excerpt":null,'
    b'"answer_href":null,"answer_page_title":null,"ai_overview":false,"ai_overview_hrefs":[],'
    b'"ai_overview_page_titles":[],"results":[]}]}]}'
)
"""A sample v1.1 webhook body from the sandbox, for tests of a webhook handler."""


def sign_webhook_for_testing(raw_body: bytes, signing_key: str, timestamp: int) -> dict[str, str]:
    """Return the headers AlsoAsked would send with a body, signed with a key at a time.

    Deliver the body with these headers to test a handler: a valid event, a tampered body, a
    stale timestamp and an event from the other environment.

    Args:
        raw_body: The body to sign, for example ``SAMPLE_WEBHOOK_BODY``.
        signing_key: The signing key your handler is set up with.
        timestamp: The Unix time in seconds to sign at. ``int(time.time())`` gives a current
            event; 301 seconds earlier gives a stale one.

    Returns:
        The ``x-alsoasked-signature`` and ``x-alsoasked-timestamp`` headers, with lowercase names.

    Examples:
        >>> import time
        >>> headers = sign_webhook_for_testing(SAMPLE_WEBHOOK_BODY, signing_key, int(time.time()))
        >>> sorted(headers)
        ['x-alsoasked-signature', 'x-alsoasked-timestamp']
    """
    message = raw_body + b"." + str(timestamp).encode("ascii")
    signature = hmac.new(signing_key.encode("utf-8"), message, hashlib.sha384).hexdigest()
    return {
        "x-alsoasked-signature": signature,
        "x-alsoasked-timestamp": str(timestamp),
    }
