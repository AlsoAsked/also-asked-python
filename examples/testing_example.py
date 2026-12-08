# snippet:start testing helper.verifyWebhook helper.signWebhookForTesting helper.sampleWebhookBody
"""Test your own code with an injected transport and a signed webhook."""

import time

import alsoasked
import httpx2
from alsoasked import AlsoAskedClient
from alsoasked.testing import SAMPLE_WEBHOOK_BODY, sign_webhook_for_testing

SIGNING_KEY = "0" * 96


def account_handler(request: httpx2.Request) -> httpx2.Response:
    """Answer the account call without a network."""
    return httpx2.Response(
        200,
        json={
            "id": "6G8QgoK9ar0E1pB7Rl0LN5mxljdAvBWb",
            "name": "Example",
            "email": "example@example.com",
            "plan_type": "pro",
            "credits": 110,
            "web_credits": 100,
            "api_credits": 10,
            "credits_reset_at": "2023-02-01T00:00:00+00:00",
            "registered_at": "2023-01-01T00:00:00+00:00",
        },
        headers={"Content-Type": "application/json"},
    )


with (
    httpx2.Client(transport=httpx2.MockTransport(account_handler)) as http_client,
    AlsoAskedClient(
        "aa-sandbox-0000000000000000",
        environment=alsoasked.Environment.SANDBOX,
        http_client=http_client,
    ) as client,
):
    print(f"Credits: {client.get_account().credits}")

now = int(time.time())
for label, signed_body, sent_body, timestamp in [
    ("valid", SAMPLE_WEBHOOK_BODY, SAMPLE_WEBHOOK_BODY, now),
    ("tampered", SAMPLE_WEBHOOK_BODY, SAMPLE_WEBHOOK_BODY + b" ", now),
    ("stale", SAMPLE_WEBHOOK_BODY, SAMPLE_WEBHOOK_BODY, now - 301),
]:
    headers = sign_webhook_for_testing(signed_body, SIGNING_KEY, timestamp)
    try:
        event = alsoasked.verify_webhook(sent_body, headers, SIGNING_KEY)
    except alsoasked.AlsoAskedError as error:
        print(f"{label}: {type(error).__name__}")
    else:
        # A handler set up for the sandbox ignores this live event: compare event.environment.
        print(f"{label}: {event.event_id} from {event.environment}")
# snippet:end
