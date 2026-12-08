# snippet:start webhook_django helper.verifyWebhook
import logging
import os

import alsoasked
from alsoasked import AlsoAskedClient
from django.core.exceptions import RequestDataTooBig
from django.http import HttpRequest, HttpResponse
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST

logger = logging.getLogger(__name__)
client = AlsoAskedClient.from_env()
signing_key = os.environ["ALSOASKED_WEBHOOK_SIGNING_KEY"]


def is_our_search(search_id: str) -> bool:
    """Return whether the app made this search; replace this with your own lookup.

    The stub keeps only the format check, so it is safe to copy before the database exists.
    """
    return search_id.isalnum()


def queue_search(search_id: str) -> None:
    """Queue the search ID for a background job (for example a Celery task's delay())."""
    logger.info("Queued search %s", search_id)


@csrf_exempt  # Without it, Django answers the POST with 403.
@require_POST
def alsoasked_webhook(request: HttpRequest) -> HttpResponse:
    try:
        # DATA_UPLOAD_MAX_MEMORY_SIZE (2.5 MB by default) caps request.body; settings.py raises it.
        event = alsoasked.verify_webhook(request.body, request.headers, signing_key)
    except RequestDataTooBig:
        logger.warning("Webhook body over DATA_UPLOAD_MAX_MEMORY_SIZE")
        return HttpResponse(status=413)
    except alsoasked.WebhookVerificationError as error:
        logger.warning("Webhook failed verification: %s", error.reason)
        return HttpResponse(status=401)
    except alsoasked.WebhookMalformedBodyError:
        logger.warning("Authentic webhook with an unusable body")
        return HttpResponse(status=204)
    if event.environment is None:  # A v1 body: accept only searches this app made.
        if not is_our_search(event.search.id):
            return HttpResponse(status=204)
    elif event.environment != client.environment:  # One key signs live and sandbox.
        return HttpResponse(status=204)
    queue_search(event.search.id)  # Dedupe on event.event_id in the job.
    return HttpResponse(status=204)


# snippet:end
