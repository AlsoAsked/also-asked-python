# snippet:start verify_webhook helper.verifyWebhook
"""Verify a webhook event from raw bytes and headers."""

import os

import alsoasked

raw_body = b'{"event_id":"evt_123","event_type":"search_succeeded","environment":"sandbox"}'
headers = {"Content-Type": "application/json"}
signing_key = os.environ["ALSOASKED_WEBHOOK_SIGNING_KEY"]
try:
    event = alsoasked.verify_webhook(raw_body, headers, signing_key)
except alsoasked.WebhookVerificationError as error:
    print(f"Rejected: {error.reason}")
else:
    print(f"Event {event.event_id} for search {event.search.id}")
# snippet:end
