# snippet:start webhook_fastapi helper.verifyWebhook
"""FastAPI webhook handler: verify the raw body, queue the search ID."""

import logging
import os

import alsoasked
from alsoasked import AlsoAskedClient
from fastapi import FastAPI, Request, Response

logger = logging.getLogger(__name__)
app = FastAPI()
client = AlsoAskedClient.from_env()
signing_key = os.environ["ALSOASKED_WEBHOOK_SIGNING_KEY"]


def is_our_search(search_id: str) -> bool:
    """Return whether the app made this search; replace this with your own lookup."""
    _ = search_id
    return False


@app.post("/webhooks/alsoasked")
async def alsoasked_webhook(request: Request) -> Response:
    """Verify an event and queue its search."""
    try:
        event = alsoasked.verify_webhook(await request.body(), request.headers, signing_key)
    except alsoasked.WebhookVerificationError as error:
        logger.warning("Webhook failed verification: %s", error.reason)
        return Response(status_code=401)
    except alsoasked.WebhookMalformedBodyError:
        logger.warning("Authentic webhook with an unusable body")
        return Response(status_code=204)
    if event.environment is None:  # A v1 body: accept only searches this app made.
        if not is_our_search(event.search.id):
            return Response(status_code=204)
    elif event.environment != client.environment:
        return Response(status_code=204)
    logger.info("Queue search %s", event.search.id)
    return Response(status_code=204)


# snippet:end
