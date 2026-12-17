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
- If you relied on the old 30-second default, pass `request_timeout=30` for a 30-second total attempt limit. If you
  download large searches, raise `request_timeout` or pass `deadline=` where you need a longer bound.
- `request_timeout=0` is now refused with `ConfigurationError`; pass a positive timeout instead.
- Both clients accept `deadline=` on every API method. The sync client already did; the async client now matches it.
- The sync client can exceed a total timeout (`request_timeout`, `deadline` or `wait_timeout`) while response headers
  or body bytes trickle in, with an injected `http_client` as well as the client the SDK creates. The async client
  bounds the call with `asyncio.timeout()` and does not overrun.

## Logging

- `logger` is new in 2.0; 1.0.1 had no logger option.
- `logger` accepts a `logging.Logger` or `logging.LoggerAdapter` as well as a callable. A logger object logs at debug
  level. A logging error is ignored and never fails a call or loses a created search.
- An `async def` logger is refused with `ConfigurationError` at construction, because logger calls are synchronous.
- Log messages never include API keys, webhook signing keys, bodies or full header maps.

## Base URL

- A `base_url` whose last path segment is `v1` now raises `ConfigurationError`; use `/v1.1`.

## Models and client lifetime

- `Search.is_deleted` and `SearchSummary.is_deleted` are removed; read `deleted` instead.
- The `Search` constructor no longer accepts the internal `_queries_present` keyword.
- After `close()`, every call raises `ConfigurationError` instead of `RuntimeError`, including a client built around an
  injected `http_client`, which 1.0.1 kept working after `close()`. Calls already in progress finish first, and
  `new_idempotency_key` still works.
- Error fields are now plain attributes instead of read-only properties.
- Response integers outside the declared range and timestamps without a time zone read as missing; aware timestamps
  are returned in UTC.

## Headers and bodies

- Server-supplied response text and headers are returned as received. The SDK's own messages, logs, `repr` forms and
  transport causes still never contain the API key.
- `Retry-After` seconds are parsed as an integer and clamped to one year (365 days); malformed values read as missing.
- Out-of-range rate-limit and credits headers, repeated headers, and empty or comma-joined request and Ray IDs read
  as missing.
- Compressed bodies are decoded only by httpx2. A body cut off inside a compressed stream is no longer given special
  handling; an unknown `Content-Encoding` still raises `UnexpectedResponseError` naming the encoding.
