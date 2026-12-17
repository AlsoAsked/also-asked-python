# Upgrading from 1.x to 2.0

Version 2.0 follows API v1.1 and the v1.1 webhook format. See [CHANGELOG.md](CHANGELOG.md) for the full list.

## Webhooks

- API v1 webhook bodies (without an `event_id`) are no longer decoded. `verify_webhook` raises
  `WebhookMalformedBodyError`, so answer the delivery with a 2xx and log it.
- `WebhookFormat.V1` is removed; only `WebhookFormat.V1_1` remains. Remove any test or handler branch that accepts
  API v1 bodies or reads `event.environment is None` as a v1 signal.

## Timeouts

- `request_timeout` is now a total limit for each attempt, including the response body, and defaults to 130 seconds for
  every operation. It was 30 seconds for requests other than a synchronous one-term `perform_search`.
- After response headers arrive, reading a body must still receive bytes within the 30-second inactivity limit.
- If you relied on the old 30-second default, pass `request_timeout=30` to keep it. If you download large searches,
  raise `request_timeout` or pass `deadline=` where you need a longer bound.
- A non-numeric or out-of-range port in `base_url` now raises `ConfigurationError` at construction.

## Logging

- `logger` accepts a `logging.Logger` or `logging.LoggerAdapter` as well as a callable. A logger object logs at debug
  level. A logging error is ignored and never fails a call or loses a created search.
- Log messages never include API keys, webhook signing keys, bodies or full header maps.

## Models and client lifetime

- `Search.is_deleted` and `SearchSummary.is_deleted` are removed; read `deleted` instead.
- The `Search` constructor no longer accepts the internal `_queries_present` keyword.
- After `close()`, every call raises `ConfigurationError` instead of `RuntimeError`. Calls already in progress finish
  first, and `new_idempotency_key` still works.

## Headers and bodies

- Server-supplied response text and headers are returned as received. The SDK's own messages, logs, `repr` forms and
  transport causes still never contain the API key.
- Compressed bodies are decoded only by httpx2. A body cut off inside a compressed stream is no longer given special
  handling; an unknown `Content-Encoding` still raises `UnexpectedResponseError` naming the encoding.
- The default webhook body cap is 32 MiB, down from 1 GiB.
