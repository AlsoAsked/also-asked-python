# AlsoAsked Python SDK

[![PyPI version](https://img.shields.io/pypi/v/alsoasked)](https://pypi.org/project/alsoasked/)
[![Licence](https://img.shields.io/pypi/l/alsoasked)](https://github.com/AlsoAsked/also-asked-python/blob/main/LICENSE)

The official Python client for the [AlsoAsked API](https://developers.alsoasked.com). Give it a list of terms and get
back the People Also Ask questions for each one, as a tree of typed objects.

## Install

```sh
pip install alsoasked
```

Requires Python 3.11 or later. The SDK sends requests through httpx2, which is installed with it.

## Quick start

Create an API key at <https://alsoasked.com/developer/keys> and set it as `ALSOASKED_API_KEY`. Start with a sandbox
key (`aa-sandbox-...`): any account can create one, and the sandbox API returns test results and uses separate sandbox
credits. A live key (`aa-live-...`) calls the live API, which needs a Pro plan.

<!-- snippet: quickstart -->
```python
from alsoasked import AlsoAskedClient

with AlsoAskedClient.from_env() as client:
    search = client.perform_search(["how to brew coffee"], language="en", region="gb")
for query in search.queries:
    print(query.term)
    if not query.is_success:
        print(f"  status: {query.status}")
    for result in query.results_depth_first():
        print(f"  {result.question}")
if search.meta is not None:
    print(f"Credits left: {search.meta.credits}")
```

Three things to know before you build on this:

- **`perform_search()` waits for the results**, typically 15 to 30 seconds. In a web request, use `start_search()` and
  a [webhook](#webhooks) instead.
- **Every term has its own status.** A search with the status `success` can still hold a term with `no_results` or
  `error`, so check `query.is_success`.
- **Results are a tree.** Each question has the questions that appeared under it:

```text
Search          id, status, depth, language, region, created_at
├─ meta         request_id, credits, rate_limit
└─ queries[]    one Query per term: term, status
   └─ results[]     Result: question, answer_excerpt, answer_href, answer_page_title, ai_overview, position
      └─ results[]  the child questions, down to the search's depth
```

`results_depth_first()` on a search, query or result walks the whole tree in one loop.

## What the client does

| Call | What it does |
|---|---|
| `perform_search(terms, ...)` | Perform a search and wait until it is complete. Costs credits. |
| `start_search(terms, ...)` | Start a search and return at once. Costs credits. |
| `wait_for_search(search_id)` | Wait for a search you started, polling until it is complete. |
| `get_search(search_id)` | Get a search and its results, in whatever state it is. |
| `list_searches(page=, count=)` | Get one page of the search history, newest first. |
| `iterate_searches()` | Loop over the whole search history. |
| `delete_search(search_id)` | Delete a search from the search history. |
| `get_account()` | Get the account, its plan and the credits left. |
| `alsoasked.verify_webhook(raw_body, headers, signing_key)` | Check a webhook request is from AlsoAsked and read its event. |

Every method and field has a docstring, so your editor shows the details where you need them. From asyncio code, use
`AsyncAlsoAskedClient`: it has the same methods, awaited.

## Search options

<!-- snippet: search_options -->
```python
from alsoasked import AlsoAskedClient, Language, Region

with AlsoAskedClient.from_env() as client:
    search = client.perform_search(
        ["When to plant out broad beans?", "How to grow broad beans?"],
        language=Language.EN,
        region=Region.GB,
        depth=3,
    )
print(f"Search {search.id}: {search.status}")
```

| Option | API default | What it does |
|---|---|---|
| `language`, `region` | `en`, `us` | Use the `Language` and `Region` constants: the codes are the API's own and case-sensitive. |
| `depth` | 2 | Levels of child questions, 1 to 3. |
| `fresh` | `False` | Fetch new results even when the API has stored results for a term. |
| `coordinates` | none | A `Coordinates(latitude=, longitude=)` to search from. |
| `notify_webhooks` | `True` | Send webhook events for this search. |
| `idempotency_key` | generated | See [Retrying without paying twice](#retrying-without-paying-twice). |

A term costs one credit at depth 1 or 2 and four at depth 3. Terms the API already has stored results for are free,
unless you pass `fresh=True`.

## Start now, collect later

`start_search()` returns as soon as the search exists. Collect the results from a webhook, or wait for them yourself:

<!-- snippet: start_and_wait -->
```python
from alsoasked import AlsoAskedClient

with AlsoAskedClient.from_env() as client:
    pending = client.start_search(["When to plant out broad beans?"])
    print(f"Started {pending.id}")
    search = client.wait_for_search(pending.id, wait_timeout=120)
    print(f"{search.id}: {search.status}")
```

## Webhooks

`alsoasked.verify_webhook()` verifies the headers, timestamp and signature, then returns the event with its search. An
API v1 body (without an `event_id`) raises `WebhookMalformedBodyError`; answer it with a 2xx and log it. In Django:

<!-- snippet: webhook_django -->
```python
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


def queue_search(search_id: str) -> None:
    """Queue the search ID for a background job (for example a Celery task's delay())."""
    logger.info("Queued search %s", search_id)


@csrf_exempt  # Without it, Django answers the POST with 403.
@require_POST
def alsoasked_webhook(request: HttpRequest) -> HttpResponse:
    try:
        event = alsoasked.verify_webhook(request.body, request.headers, signing_key)
    except RequestDataTooBig:
        logger.warning("Webhook body over DATA_UPLOAD_MAX_MEMORY_SIZE")
        return HttpResponse(status=413)
    except alsoasked.WebhookVerificationError as error:
        logger.warning("Webhook failed verification: %s", error.reason)
        return HttpResponse(status=401)
    except alsoasked.WebhookMalformedBodyError:
        logger.warning("Webhook has an unusable body")
        return HttpResponse(status=204)
    if event.environment != client.environment:  # One key signs live and sandbox.
        return HttpResponse(status=204)
    queue_search(event.search.id)  # Dedupe on event.event_id in the job.
    return HttpResponse(status=204)
```

- The signing key is `ALSOASKED_WEBHOOK_SIGNING_KEY`, read here from the environment.
- Pass the raw body, verify inside the request handler, answer with a 2xx within 30 seconds, and do the work in a
  queued job.
- Deduplicate on `event.event_id`, and let the job check `is_complete` on the search it fetches.
- One signing key signs live and sandbox events, so the handler ignores the events of the other environment.
- An event carries the whole search, so a large search is a large request: about 250 MB for 1,000 terms at depth 3.
  Raise Django's `DATA_UPLOAD_MAX_MEMORY_SIZE`, or pass `notify_webhooks=False` and collect large searches with
  `get_search()`.
- Keep `@csrf_exempt` on the Django view, or CSRF protection rejects the POST with a 403.

Complete handlers for [Django](https://github.com/AlsoAsked/also-asked-python/tree/main/examples/webhooks/django),
[Flask](https://github.com/AlsoAsked/also-asked-python/tree/main/examples/webhooks/flask) and
[FastAPI](https://github.com/AlsoAsked/also-asked-python/tree/main/examples/webhooks/fastapi) are in the examples.

## Errors

Everything the SDK raises extends `AlsoAskedError`. Catch the cases you handle differently, then the base class:

<!-- snippet: catch_errors -->
```python
import alsoasked
from alsoasked import AlsoAskedClient

try:
    with AlsoAskedClient.from_env() as client:
        search = client.perform_search(["how to make cold brew"])
    print(f"Search {search.id} is complete")
except alsoasked.InsufficientCreditsError:
    print("Out of credits")
except alsoasked.RateLimitError as error:
    print(f"Rate limited; retry after {error.retry_after} seconds")
except alsoasked.ValidationError as error:
    for field_error in error.field_errors:
        print(f"{field_error.field}: {field_error.message}")
except alsoasked.AlsoAskedError as error:
    print(f"{error} (request ID {error.request_id})")
```

Catch through the `alsoasked` namespace, as above: names such as `ValidationError` also exist in Django and pydantic.

| Exception | When |
|---|---|
| `APIError` | The API answered with an error; `status_code` has the HTTP status. Its subclasses include `AuthenticationError`, `InsufficientPlanError`, `InsufficientCreditsError`, `ValidationError`, `NotFoundError`, `RateLimitError` and `ServerError`. |
| `APIConnectionError`, `APITimeoutError` | No response arrived. |
| `SearchOutcomeUnknownError` | A search was sent but no answer came back, so it may exist. See the next section. |
| `SearchWaitTimeoutError` | The search is still running. Carry on with `wait_for_search(error.search_id)`. |
| `ConfigurationError`, `InvalidArgumentError` | The key, an option or an argument is wrong; nothing was sent. |

The SDK retries connection failures, 5xx responses and short rate-limit waits, twice by default. Every exception has
`retryable` and, for support, `request_id`. An error `perform_search` raises after its search exists is never retryable:
its message says to call `wait_for_search(error.search_id)`.

## Retrying without paying twice

A search costs credits, so never send one twice by accident. Create an idempotency key, keep it with the work (the
queue job, the database row), and pass it every time that work runs:

<!-- snippet: idempotency_key -->
```python
from alsoasked import AlsoAskedClient

terms = ["When to plant out broad beans?"]
with AlsoAskedClient.from_env() as client:
    # Once, when you create the job. Store it with the job.
    key = client.new_idempotency_key()

    # Each time the job runs. A repeat returns the search the key created and doesn't charge again.
    search = client.perform_search(terms, idempotency_key=key)
print(f"Search {search.id}: {search.status}")
```

A key works for 24 hours, and the terms (in the same order) and the options must be the same each time. If you didn't
pass a key and get a `SearchOutcomeUnknownError`, send the same search again with `error.idempotency_key`.

The examples have a [safe resend](https://github.com/AlsoAsked/also-asked-python/blob/main/examples/core/safe_resend.py)
and a [Celery task](https://github.com/AlsoAsked/also-asked-python/blob/main/examples/jobs/celery_job.py).

## Configuration

`from_env()` takes these as keyword arguments, and so does `AlsoAskedClient(api_key, ...)`. Durations are in seconds.

<!-- snippet: configuration -->
```python
from alsoasked import AlsoAskedClient, Environment

# max_retries=0 turns the automatic retries off, for example in a test; the default is 2.
with AlsoAskedClient.from_env(environment=Environment.SANDBOX, max_retries=0) as client:
    print(f"Credits: {client.get_account().credits}")
```

| Option | Default | What it does |
|---|---|---|
| `environment` | from the key | Insist on `Environment.SANDBOX` or `Environment.LIVE`; a key for the other one raises. Use it in tests. |
| `request_timeout` | 130 | Total time allowed per attempt, including the response body. After response headers, a body read also has a 30-second inactivity limit. |
| `max_retries` | 2 | Automatic retries. 0 turns them off. |
| `max_retry_wait` | 60 | The longest rate-limit wait the SDK sleeps through before it raises instead. |
| `http_client` | created by the SDK | Your own `httpx2.Client` (`httpx2.AsyncClient` for the async client). The SDK turns redirects off on every request, so a redirect can't send your API key to another host. |
| `base_url` | from the key | Another server, such as a mock. `from_env()` also reads `ALSOASKED_BASE_URL`. A path whose last segment is `v1` is refused; use `/v1.1`. |
| `user_agent_suffix` | none | Text added to the `User-Agent` header. |
| `logger` | none | A `logging.Logger` or `logging.LoggerAdapter` (logs at debug level), or a callable that receives one human-readable diagnostic string per request attempt, retry or response. An `async def` logger is refused at construction, and any awaitable a logger returns is closed and dropped. A logger error is ignored, and messages never include your API keys, bodies or headers. |

Every method that calls the API also takes `request_timeout=`, `max_retries=` and `max_retry_wait=` overrides for that
call, including its retries and polls. Both clients also take `deadline=`, a number of seconds that bounds the whole
call, retries included; the async client can still be cancelled with `asyncio.timeout()`. `perform_search()` and
`wait_for_search()` take `wait_timeout=`, 20 minutes by default. `request_timeout` is a total per attempt, including
the response body; after response headers, each body read must also receive bytes within a 30-second inactivity limit.
`deadline` and `wait_timeout` lower each attempt's remaining time as they approach.

In the synchronous client, response headers or body bytes that trickle in can let a call overrun `request_timeout`,
`deadline` or `wait_timeout`, including with an injected `http_client`; the async client bounds the call with
`asyncio.timeout()`.

### Network

Proxy settings and CA trust come from httpx2's defaults: it reads `HTTPS_PROXY`, `HTTP_PROXY` and `NO_PROXY`, and
verifies TLS certificates against the platform's trust store, including a CA file named by `SSL_CERT_FILE`. Pass your
own `httpx2.Client` to change them.

## Testing

Use a sandbox key and `environment=Environment.SANDBOX`, so a test can never spend live credits. To test without the
network, pass an `httpx2.Client` built on an `httpx2.MockTransport` as `http_client`. To test your webhook handler,
`alsoasked.testing.sign_webhook_for_testing()` signs a sample body the way AlsoAsked does:

<!-- snippet: sign_webhook -->
```python
import time

import alsoasked
from alsoasked.testing import SAMPLE_WEBHOOK_BODY, sign_webhook_for_testing

headers = sign_webhook_for_testing(SAMPLE_WEBHOOK_BODY, "a-test-signing-key", int(time.time()))

event = alsoasked.verify_webhook(SAMPLE_WEBHOOK_BODY, headers, "a-test-signing-key")
print(f"Event {event.event_id} for search {event.search.id}")
```

[`examples/testing_example.py`](https://github.com/AlsoAsked/also-asked-python/blob/main/examples/testing_example.py)
shows both.

## More

- [API documentation](https://developers.alsoasked.com): the endpoints, webhooks, rate limits and credits in full
- [Examples](https://github.com/AlsoAsked/also-asked-python/tree/main/examples): every call, plus Django, Flask,
  FastAPI, a Celery task, serverless and bulk searches
- [CHANGELOG.md](https://github.com/AlsoAsked/also-asked-python/blob/main/CHANGELOG.md)
- Bugs and feature requests: [open an issue](https://github.com/AlsoAsked/also-asked-python/issues). Help with your
  account: [alsoasked.com/contact](https://alsoasked.com/contact)
- [SECURITY.md](https://github.com/AlsoAsked/also-asked-python/blob/main/SECURITY.md): reporting a security problem,
  the supported versions and verifying a release

This package follows semantic versioning and targets API v1.1. Only the latest major version gets fixes. MIT licence.
