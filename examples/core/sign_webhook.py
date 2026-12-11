"""Sign the sample webhook body for a test of your handler."""

# snippet:start sign_webhook helper.signWebhookForTesting helper.sampleWebhookBody helper.verifyWebhook
import time

import alsoasked
from alsoasked.testing import SAMPLE_WEBHOOK_BODY, sign_webhook_for_testing

headers = sign_webhook_for_testing(SAMPLE_WEBHOOK_BODY, "a-test-signing-key", int(time.time()))

event = alsoasked.verify_webhook(SAMPLE_WEBHOOK_BODY, headers, "a-test-signing-key")
print(f"Event {event.event_id} for search {event.search.id}")
# snippet:end
