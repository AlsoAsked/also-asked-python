# AlsoAsked Python SDK

Package `alsoasked`, import `alsoasked`. The Python client for the [AlsoAsked API](https://developers.alsoasked.com) v1.1.

Status: pre-release; names may change before 1.0.0. `1.0.0b1` is the pilot beta. Install it with
`pip install alsoasked`; until 1.0.0 it is the default version pip picks, so pin `alsoasked==1.0.0b1` if you
need a reproducible environment.

## Install

```sh
pip install alsoasked
```

Needs Python 3.11 or later. It depends on httpx2 2.x and, on Python 3.11, typing-extensions
4.4 or later; httpx2 3.x means a new SDK major.

Create a sandbox key at <https://alsoasked.com/developer/keys> (any plan) and set `ALSOASKED_API_KEY`.

```python
from alsoasked import AlsoAskedClient

client = AlsoAskedClient.from_env()
```

Use `AsyncAlsoAskedClient` from asyncio code; it has the same calls, awaited, and no `deadline` input.

## Quick start

<!-- snippet: quickstart -->
```python
from alsoasked import AlsoAskedClient

with AlsoAskedClient.from_env() as client:
    search = client.perform_search(["how to grow broad beans"])
for query in search.queries:
    print(query.term)
    if query.is_success:
        for result in query.results_depth_first():
            print(f"  {result.question}")
    else:
        print(f"  {query.status}")
if search.meta is not None:
    print(f"Credits left: {search.meta.credits}")
```

`perform_search` waits until the search is complete, typically 15 to 30 seconds. A complete search can still
hold queries with the status `error`, so check each query. Match queries to your terms by `query.term`: the
server trims each term and merges terms that are equal after trimming.

## Configuration

Every option is a keyword argument of `AlsoAskedClient(api_key, ...)` and `AlsoAskedClient.from_env(...)`.
Durations are seconds, as `float`.

| Option | Default | Meaning |
|---|---|---|
| `environment` | from the key's prefix | `Environment.LIVE` or `Environment.SANDBOX`, checked against the key. Pass `Environment.SANDBOX` in tests. |
| `base_url` | from the key's prefix | The origin plus `/v1.1`. `https` only, except to a loopback host. |
| `request_timeout` | 130 for a synchronous `perform_search`, 30 otherwise | Seconds per attempt, in total, to the response headers. |
| `max_retries` | 2 | Retries after no response, a 5xx or a 429. |
| `max_retry_wait` | 60 | The longest 429 `Retry-After` the client sleeps for. |
| `http_client` | none | An `httpx2.Client` (`httpx2.AsyncClient` for the async client) for the transport. An injected sync client limits each socket read, not the total time; see "Blocking times". |
| `user_agent_suffix` | none | Text added to the User-Agent. |

`from_env()` reads `ALSOASKED_API_KEY` and, if set, `ALSOASKED_BASE_URL`; a `base_url` you pass wins. The key is
never read anywhere else. The client is immutable and safe to share across threads and tasks; create it in each
worker process after a fork. Language and region codes are case-sensitive and are the API's codes (`iw`, not
`he`, for Hebrew), so use the `Language` and `Region` constants.

## Errors

Catch errors through the package namespace, because other libraries use some of the same names (pydantic and
Django both have a `ValidationError`).

<!-- snippet: handle_errors -->
```python
import alsoasked
from alsoasked import AlsoAskedClient


def ids(error: alsoasked.AlsoAskedError) -> str:
    return f"request ID {error.request_id}, Ray ID {error.ray_id}, retryable {error.retryable}"


terms = ["how to grow broad beans"]
try:
    with AlsoAskedClient.from_env() as client:
        search = client.perform_search(terms)
        print(f"Search {search.id} is {search.status}")
except alsoasked.ConfigurationError as error:
    print(f"Fix the configuration: {error.message}")
except alsoasked.InvalidArgumentError as error:
    print(f"Fix the argument {error.argument}: {error.message}")
except alsoasked.AuthenticationError as error:
    print(f"Check ALSOASKED_API_KEY: {ids(error)}")
except alsoasked.InsufficientPlanError as error:
    print(f"The plan has no API access: {ids(error)}")
except alsoasked.InsufficientCreditsError as error:
    print(f"Not enough credits ({error.credits} left): {ids(error)}")
except alsoasked.BadRequestError as error:
    print(f"The server couldn't read the request: {ids(error)}")
except alsoasked.NotFoundError as error:
    print(f"The search isn't in the search history: {ids(error)}")
except alsoasked.UnknownEndpointError as error:
    print(f"Include /v1.1 in the base URL: {ids(error)}")
except alsoasked.MethodNotAllowedError as error:
    print(f"The endpoint allows {error.allow}: {ids(error)}")
except alsoasked.ValidationError as error:
    for field_error in error.field_errors:
        print(f"{field_error.field}: {field_error.message}")
except alsoasked.IdempotencyKeyMismatchError as error:
    print(f"The key {error.idempotency_key} was used for another search: {ids(error)}")
except alsoasked.RateLimitError as error:
    print(f"Rate limited; retry after {error.retry_after} seconds: {ids(error)}")
except alsoasked.ServerError as error:
    print(f"The API failed; no search was charged: {ids(error)}")
except alsoasked.APIError as error:
    print(f"HTTP {error.status_code} ({error.type}): {error.body_excerpt} {ids(error)}")
except alsoasked.UnexpectedResponseError as error:
    print(f"Unexpected HTTP {error.status_code} to {error.location}: {ids(error)}")
except alsoasked.APITimeoutError as error:
    print(f"Timed out after {error.attempts} attempts: {ids(error)}")
except alsoasked.APIConnectionError as error:
    print(f"No response after {error.attempts} attempts: {error.__cause__!r} {ids(error)}")
except alsoasked.SearchOutcomeUnknownError as error:
    print(f"Resend with the same terms and key {error.idempotency_key} by {error.retry_before}")
except alsoasked.SearchWaitTimeoutError as error:
    print(f"Search {error.search_id} is still running; call wait_for_search again")
except alsoasked.SearchDeletedError as error:
    print(f"Search {error.search_id} was deleted: {ids(error)}")
except alsoasked.AlsoAskedError as error:  # The default arm: a class added in a later version.
    print(f"{type(error).__name__}: {error.message} {ids(error)}")
```

`retryable` means sending the exact call again is safe. It is false on `SearchOutcomeUnknownError`, because
calling `perform_search` again without the stored key generates a new one and can create and charge a second
search. To get the search without paying twice, call `perform_search` again with the same terms in the same
order, the same options and `idempotency_key=error.idempotency_key` before `error.retry_before`. A request body
over 8 MB gets an HTML 413, raised as `APIError`. Sending on a closed client raises a plain `RuntimeError`, a
programming error that the `AlsoAskedError` arm doesn't catch.

## Retrying yourself

<!-- snippet: safe_resend -->
```python
"""Resend an ambiguous POST with the same key and inputs after SearchOutcomeUnknownError."""

import alsoasked
from alsoasked import AlsoAskedClient

terms = ["When to plant out broad beans?"]
with AlsoAskedClient.from_env(max_retries=0) as client:
    try:
        search = client.perform_search(terms)
    except alsoasked.SearchOutcomeUnknownError as error:
        print("Outcome unknown; resending with the same key")
        search = client.perform_search(
            error.search_inputs.terms,
            language=error.search_inputs.language,
            region=error.search_inputs.region,
            depth=error.search_inputs.depth,
            fresh=error.search_inputs.fresh,
            notify_webhooks=error.search_inputs.notify_webhooks,
            coordinates=error.search_inputs.coordinates,
            idempotency_key=error.idempotency_key,
        )
    print(f"Search {search.id}: {search.status}")
```

For your own retry loop, create the key once, outside the loop, with `client.new_idempotency_key()`, and pass
`idempotency_key=` on every attempt with the same terms in the same order. A search exists under its key for
24 hours, counted from the first request; the 24 hours restart when a request takes over a claim that was
abandoned. Keys are per team member and per API (live or sandbox), and are shared across that member's API keys.
The `retry_loop` and `queue_job` examples show the shape:

<!-- snippet: retry_loop -->
```python
"""A caller's own retry loop, with the key created once outside it."""

import time

import alsoasked
from alsoasked import AlsoAskedClient

terms = ["When to plant out broad beans?"]
with AlsoAskedClient.from_env(max_retries=0) as client:
    key = client.new_idempotency_key()
    search = None
    for attempt in range(3):
        try:
            search = client.perform_search(terms, idempotency_key=key)
            break
        except alsoasked.SearchOutcomeUnknownError:
            if attempt == 2:
                raise
            print(f"Attempt {attempt + 1} had an unknown outcome; resending with the same key")
            time.sleep(2**attempt)
        except alsoasked.APIError as error:
            if not error.retryable or attempt == 2:
                raise
            print(f"Attempt {attempt + 1} failed; retryable={error.retryable}")
            time.sleep(2**attempt)
    if search is not None:
        print(f"Search {search.id}: {search.status}")
```

<!-- snippet: queue_job -->
```python
"""A Celery task that keeps the idempotency key with the job, so a redelivery is safe."""

from alsoasked import AlsoAskedClient
from celery import Celery  # pyright: ignore[reportMissingTypeStubs]

app = Celery("searches", broker="redis://localhost:6379/0")


def run_search(terms: list[str], idempotency_key: str) -> str:
    """Run a stored search; a redelivered task passes the same key, so it can't charge twice."""
    with AlsoAskedClient.from_env(max_retries=0) as client:
        search = client.perform_search(terms, idempotency_key=idempotency_key)
        return f"{search.id}: {search.status}"


# Celery's decorator and Task attributes are untyped (CONTRACT.md, job libraries).
run_search_task = app.task(name="run_search")(run_search)  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType]


def enqueue(terms: list[str]) -> None:
    """Create the key before queueing, then store it with the job."""
    with AlsoAskedClient.from_env() as client:
        key = client.new_idempotency_key()
    run_search_task.apply_async(args=[terms, key])  # pyright: ignore[reportUnknownMemberType, reportCallIssue]


if __name__ == "__main__":
    # The example scenario answers this one direct call.
    with AlsoAskedClient.from_env() as client:
        key = client.new_idempotency_key()
    print(run_search(["When to plant out broad beans?"], key))  # pyright: ignore[reportCallIssue]
```

## Queue jobs

Store the idempotency key with the job when you queue it, and pass it on every run, so a redelivered job gets
the same search rather than a second one. The Celery example `jobs/celery_job.py` creates the key before
`apply_async()` and takes it as a task argument.

## Webhooks

Handlers read the webhook signing key from `ALSOASKED_WEBHOOK_SIGNING_KEY` and pass the raw request body as bytes.
This Django handler answers 401 to a failed verification, 2xx and a log line to an unusable body, 413 to a body
over Django's limit, and ignores an event from the other environment, because one signing key signs live and
sandbox webhook events.

A delivery can be hundreds of megabytes (a 1,000-term depth-3 search is about 250 MB). Django raises
`RequestDataTooBig`, a 413, when anything reads `request.body` of a request over `DATA_UPLOAD_MAX_MEMORY_SIZE`, which is
2,621,440 bytes by default, and that includes a middleware that parses every request's body before your view. Raise it
in `settings.py`:

```python
DATA_UPLOAD_MAX_MEMORY_SIZE = 1024**3  # bytes: a webhook body can be hundreds of megabytes
```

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


def is_our_search(search_id: str) -> bool:
    """Return whether the app made this search; replace this with your own lookup.

    The stub answers no, so a v1 body is ignored until the lookup exists.
    """
    _ = search_id
    return False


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
```

| Framework | Raw body | Default body limit and how to raise it |
|---|---|---|
| Django (above) | `request.body` | `DATA_UPLOAD_MAX_MEMORY_SIZE`, 2,621,440 bytes; raise it in settings. Needs `@csrf_exempt`. |
| Flask | `request.get_data()` | `MAX_CONTENT_LENGTH` is `None`, no limit. |
| FastAPI | `await request.body()` | None by default; `max_body_size` on the app or route sets one. |

The [Flask](https://github.com/AlsoAsked/also-asked-python/blob/main/examples/webhooks/flask/flask_app.py) and
[FastAPI](https://github.com/AlsoAsked/also-asked-python/blob/main/examples/webhooks/fastapi/fastapi_app.py) handlers are in `examples/webhooks/`. Delivery facts:

- AlsoAsked waits 30 seconds in total for each delivery, so receive, verify and answer within that time. For very
  large searches, pass `notify_webhooks=False` and poll instead.
- Answer with an empty or tiny body: a response body over 1 MiB fails the attempt. HTTPS endpoints need a valid
  certificate from a public CA, with its full chain. Redirects aren't followed.
- There are up to 10 attempts over about 45 minutes. Every retry has a new timestamp and signature and the same
  `event_id`. Dedupe on `event.event_id`, process idempotently on `event.search.id` and `event.search.status`, and
  branch on `event.search.status`, never on `event.type`.
- Call `verify_webhook` inside the request handler, then queue the event or its `search.id`. Never queue the raw
  request to verify later: the timestamp is only valid for 300 seconds.
- Regenerating the webhook signing key replaces it at once; the retries over about 45 minutes cover the change.

## Rate limits

The API allows 200 requests per rolling 5 minutes, per API key and per IP address, and every request counts,
including retries and polls. A 429 is retried when its `Retry-After` is within `max_retry_wait`; beyond it the call
raises `RateLimitError` with `retry_after`. Pace yourself with `meta.rate_limit`. Serverless handlers set
`max_retry_wait=0`, bound each call with `deadline`, and use `start_search` with a webhook rather than
`perform_search`.

<!-- snippet: rate_limits -->
```python
"""Let the client wait out a short 429, then read the budget from the response headers."""

import alsoasked
from alsoasked import AlsoAskedClient

with AlsoAskedClient.from_env(max_retry_wait=60) as client:
    try:
        account = client.get_account()
    except alsoasked.RateLimitError as error:
        print(f"Rate limited; retry after {error.retry_after} seconds")
        raise
    if account.meta.rate_limit is not None:
        rate = account.meta.rate_limit
        print(f"{rate.remaining} of {rate.limit} requests left")
    print(f"Credits: {account.credits}")
```

The `iterate_searches` helper pages through the whole history and doesn't pace itself: after a
`RateLimitError`, sleep for `error.retry_after` and resume at `error.page`, as
[examples/core/iterate_searches.py](https://github.com/AlsoAsked/also-asked-python/blob/main/examples/core/iterate_searches.py) does; see
[examples/core/bulk_search.py](https://github.com/AlsoAsked/also-asked-python/blob/main/examples/core/bulk_search.py) for large bodies. `list_searches` returns
`meta.rate_limit` for one page.

## Large bodies

A 1,000-term search is about 67 MB at depth 2 and about 250 MB at depth 3. API responses have no body cap. This
SDK's measured budget on CPython 3.11 is **293 MiB of decode-only peak-RSS growth** (792 MiB peak in a
process that already holds the 244 MB body) to decode the generated 1,000-term depth-3 body (244,421,168 bytes
of JSON) into the model tree, taking about **1.5 to 2 seconds** (`mise run health:memory`). The Python process needs
no special setting beyond enough memory; the figure is the baseline the other SDKs compare with. For bodies that
large, pass `notify_webhooks=False` and poll, because a webhook handler must answer within 30 seconds.

## Blocking times

The worst-case time to the last response headers under the defaults:

| Call | Worst case |
|---|---|
| `get_account`, `get_search`, `delete_search`, `list_searches` | about 2.5 minutes |
| `start_search` | about 2.8 minutes |
| `perform_search` with one term, the POST | about 4.2 minutes |
| `perform_search`, `wait_for_search`, the whole call | 20 minutes (`wait_timeout`) |

Reading a large body adds time that `deadline` (sync) or `wait_timeout` (while waiting) bounds in total on the client
the SDK creates; an asyncio timeout does the same for the async client. Pass `deadline=` in seconds on the sync
client, or wrap an async call in `asyncio.timeout()`. Cancelling neither stops nor refunds a search.

The sync client the SDK creates holds `request_timeout`, `wait_timeout` and `deadline` in total, even against a
server that sends response headers a few bytes at a time. A sync client you inject as `http_client` is never
changed, so its `request_timeout` limits each socket read: headers that trickle in can take longer, and the SDK
raises the timeout once they arrive. That holds for `deadline` and `wait_timeout` too, which an injected sync
client checks between socket reads and not within one, while waiting for the headers and while reading the body:
a body that sends a piece every 1.9 s against `deadline=2` overshoots it by up to one read. Use the client the SDK
creates, or the async client, when you need the total bound.

<!-- snippet: timeouts_and_cancellation -->
```python
"""Bound a call with a request timeout, and resend with the key you generated before it."""

import alsoasked
from alsoasked import AlsoAskedClient

terms = ["When to plant out broad beans?"]
with AlsoAskedClient.from_env() as client:
    # Created before the call, so it survives a timeout or a cancel.
    key = client.new_idempotency_key()
    # Production: leave request_timeout at its default; 0.001 exercises the timeout path here.
    with AlsoAskedClient.from_env(request_timeout=0.001, max_retries=0) as impatient:
        try:
            impatient.perform_search(terms, idempotency_key=key)
        except alsoasked.SearchOutcomeUnknownError as error:
            print(f"Outcome unknown; the error carries the key: {error.idempotency_key == key}")
    search = client.perform_search(terms, idempotency_key=key)
    print(f"Search {search.id}: {search.status}")
```

<!-- snippet: serverless -->
```python
"""A Lambda-style handler: no retry wait, a deadline per call, and results by webhook."""

import json

import alsoasked
from alsoasked import AlsoAskedClient


def handler(event: dict[str, object], context: object) -> dict[str, object]:
    """Start a search and let the webhook carry the result."""
    _ = context
    body = json.loads(str(event.get("body", "{}")))
    terms_value: object = body.get("terms", ["When to plant out broad beans?"])
    terms: list[str] = (
        [str(item) for item in terms_value]  # pyright: ignore[reportUnknownVariableType, reportUnknownArgumentType]
        if isinstance(terms_value, list)
        else [str(terms_value)]
    )
    with AlsoAskedClient.from_env(max_retry_wait=0) as client:
        try:
            search = client.start_search(terms, notify_webhooks=True, deadline=10)
        except alsoasked.RateLimitError as error:
            return {"statusCode": 429, "body": str(error.retry_after)}
        except alsoasked.AlsoAskedError as error:
            return {"statusCode": 500, "body": error.message}
    return {"statusCode": 202, "body": search.id}


if __name__ == "__main__":
    print(handler({}, None))
```

## Network

With its default `trust_env`, httpx2 reads `HTTPS_PROXY`, `HTTP_PROXY` and `NO_PROXY`, and trusts the system's CA
store (`SSL_CERT_FILE` and `SSL_CERT_DIR` override it). To change either, pass your own `httpx2.Client` as
`http_client`, as `examples/core/custom_http_client.py` shows; the client still sets the URL, headers, timeouts
and `follow_redirects=False` on every request. An injected client's own 5 s default is replaced per request.
The proxy CONNECT wire case passes: a CONNECT tunnel to a loopback HTTPS mock returns the response, and a
proxy that refuses CONNECT raises `APIConnectionError`.

<!-- snippet: custom_http_client -->
```python
"""Inject an httpx2 client; the SDK still sets the URL, timeouts and no redirects."""

import httpx2
from alsoasked import AlsoAskedClient

with httpx2.Client() as http_client, AlsoAskedClient.from_env(http_client=http_client) as client:
    account = client.get_account()
    print(f"Credits: {account.credits}")
```

## Verifying a release

Releases carry PyPI attestations. Check a downloaded wheel with `gh attestation verify` (gh 2.102.0 or later):

```sh
gh attestation verify alsoasked-1.0.0-py3-none-any.whl \
  --repo AlsoAsked/also-asked-python \
  --signer-workflow AlsoAsked/also-asked-python/.github/workflows/release.yml \
  --source-ref refs/tags/v1.0.0
```

Use the file and tag of the release you downloaded; `--source-ref` makes a wheel built from a branch or a
rehearsal run fail the check.

Don't pass `--deny-self-hosted-runners`: the builds run on AlsoAsked's own self-hosted runners, which that flag
rejects. The same-bytes check in the release run compares the files on PyPI with the attested build.

## Support policy

The 1.x SDK targets the AlsoAsked API v1.1; this file was last checked against the changelog on 2026-12-07.
Dropping a Python version after its end of life is a minor release (Python 3.11 after 2027-10-31). httpx2 3.x
means a new SDK major. Only the latest major gets fixes. Semantic versioning applies from 1.0.0: a breaking change is a new major,
and a deprecated name keeps working for one minor before removal, marked with a `DeprecationWarning`. Report
security problems as [SECURITY.md](https://github.com/AlsoAsked/also-asked-python/blob/main/SECURITY.md) says.

## Links

- [API reference](https://developers.alsoasked.com) and its [llms.txt](https://developers.alsoasked.com/llms.txt)
- [Examples](https://github.com/AlsoAsked/also-asked-python/tree/main/examples/) and this repo's [llms.txt](https://github.com/AlsoAsked/also-asked-python/blob/main/llms.txt)
- [Changelog](https://github.com/AlsoAsked/also-asked-python/blob/main/CHANGELOG.md)
