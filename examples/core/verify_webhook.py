# snippet:start verify_webhook helper.verifyWebhook
"""Verify a webhook event from raw bytes and headers, as a handler would."""

import os
import time

import alsoasked
from alsoasked.testing import SAMPLE_WEBHOOK_BODY, sign_webhook_for_testing

signing_key = os.environ["ALSOASKED_WEBHOOK_SIGNING_KEY"]


def handle(raw_body: bytes, headers: dict[str, str], app_environment: str) -> int:
    """Return the HTTP status to answer a delivery with."""
    try:
        event = alsoasked.verify_webhook(raw_body, headers, signing_key)
    except alsoasked.WebhookVerificationError as error:
        print(f"Rejected: {error.reason}")
        return 401
    except alsoasked.WebhookMalformedBodyError:
        print("Malformed body; log it and answer 2xx so it isn't redelivered")
        return 200
    if event.environment != app_environment:
        print(f"Ignored an event from {event.environment}")
        return 200
    print(f"Event {event.event_id} for search {event.search.id}")
    return 200


signed = sign_webhook_for_testing(SAMPLE_WEBHOOK_BODY, signing_key, int(time.time()))
# A delivery without the signature headers is rejected.
handle(SAMPLE_WEBHOOK_BODY, {"Content-Type": "application/json"}, "live")
# A signed delivery from another environment is acknowledged and ignored.
handle(SAMPLE_WEBHOOK_BODY, signed, "sandbox")
# A signed delivery from this app's environment is accepted.
handle(SAMPLE_WEBHOOK_BODY, signed, "live")
# snippet:end
