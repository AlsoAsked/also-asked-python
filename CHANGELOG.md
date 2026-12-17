# Changelog

All notable changes to this project that its users need to know about are documented in this file. The format is based
on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and this project follows
[Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

## [2.0.0] - 2026-12-17

### Added

- The async client accepts a `deadline=` bound on every API method, as the sync client already did.
- Every API method accepts `request_timeout`, `max_retries` and `max_retry_wait` overrides for that call.
- `logger`, a client option accepting a `logging.Logger`, a `logging.LoggerAdapter` (logs at debug
  level) or a callable that receives one diagnostic string per request attempt, retry or response.
  Logger errors are ignored, messages never include API keys, signing keys, bodies or headers, and an
  `async def` logger is refused with `ConfigurationError` at construction. Any awaitable a logger
  returns is closed and dropped.

### Changed

- **Breaking:** `request_timeout` is now a total per-attempt limit, including the response body, and defaults to 130
  seconds for every operation. Once response headers arrive, a body read also has a 30-second inactivity limit. The
  synchronous client can still overrun while headers or body bytes trickle in; the async client does not.
- **Breaking:** `verify_webhook` rejects API v1 webhook bodies with `WebhookMalformedBodyError`, and
  `WebhookFormat.V1` is removed.
- **Breaking:** `Search.is_deleted` and `SearchSummary.is_deleted` are removed; use `deleted`.
- **Breaking:** The `Search` constructor no longer accepts the internal `_queries_present` keyword.
- **Breaking:** After `close()`, every call raises `ConfigurationError` instead of `RuntimeError`, including when an
  `http_client` was injected (1.0.1 kept working after `close()`). Calls already in progress finish first, and
  `new_idempotency_key` keeps working.
- **Breaking:** A `base_url` whose last path segment is `v1` is refused with `ConfigurationError`; use `/v1.1`.
- Server-supplied response text and headers are returned as received.
- Response integers outside the declared range read as missing, and timestamps without a time zone read as missing
  instead of being treated as UTC; aware timestamps are returned in UTC.
- Compressed responses are decoded by httpx2; an unknown `Content-Encoding` still raises `UnexpectedResponseError`.
- The package metadata no longer marks the release as beta.
- An error from `perform_search` after the search was created is no longer retryable. Its message says to call
  `wait_for_search` instead, so you don't pay for a second search.
- **Breaking:** `request_timeout` must be positive and finite (`0` was accepted), and `wait_timeout` and `deadline`
  must be finite.
- `start_search` is no longer cut off by the 20-minute default `wait_timeout`.
- Error fields are now plain attributes instead of read-only properties.
- The examples now handle unknown outcomes and long waits the way a real program needs to.
- The SDK no longer declares `httpcore2` as a direct dependency.

### Fixed

- `verify_webhook` checks the timestamp tolerance before the signature, so an expired delivery reports
  `timestamp_outside_tolerance`, and its message and enum docs don't call the request authentic.
- A poll that keeps getting `429` now backs off up to 8 seconds instead of retrying about every second.
- Unusable JSON (huge numbers and deep nesting) raises an SDK error instead of `ValueError` or `RecursionError`.
- Every `429` is a `RateLimitError`, and a status of 600 or above is no longer retried as a server error.
- After a lost response, `perform_search` and `start_search` no longer read an unrelated error as proof that no search
  exists.
- `wait_for_search` with `wait_timeout=0` now checks the search once instead of failing without a request.
- A call whose `deadline` has already passed now says no request was sent.
- Errors after a lost response keep the Ray ID, credits, rate limit and `Retry-After` of the last response.
- A sleep that returns late past the deadline or the `409` conflict budget raises that bound's error and sends no
  extra `POST`.
- `verify_webhook` is stricter about signing keys, headers and malformed bodies.
- `Retry-After` seconds are parsed as an integer and clamped to one year (365 days); malformed values read as missing.
- Out-of-range rate-limit and credits headers, repeated headers, and empty or comma-joined request and Ray IDs read
  as missing.
- `meta.replayed` is set only by the `POST /search` response.
- Wrong-typed `coordinates` or webhook keys raise SDK errors instead of `AttributeError` or `TypeError`.

### Security

- The SDK's own messages, logs, `repr` forms and transport causes never contain the API key.

## [1.0.1] - 2026-12-12

### Fixed

- zstd responses decode on Python 3.11 to 3.13 when `backports.zstd` is installed, for example through `httpx2[zstd]`.

## [1.0.0] - 2026-12-11

### Changed

- Only the API's typed `idempotency_key_in_progress` `409` is retried as an idempotency conflict.
- Call arguments and constructor options are type-checked before anything is sent.
- `httpcore2` is now a declared dependency.

### Security

- A non-ASCII API key can no longer appear in a later error's `__cause__`.

### Fixed

- Failures before anything is sent, such as a closed HTTP client, are raised at once instead of being retried.
- Errors from polls, timeouts and retries carry the right cause and response metadata.
- Unusable `Retry-After`, rate-limit and credits headers read as absent instead of raising.
- A response with a `Content-Encoding` no decoder handles raises an error that names the encoding.

## [1.0.0-beta.1] - 2026-12-08

The first beta of the Python SDK, built against the AlsoAsked API v1.1 and `contract-v1.1.1`. It claims the
`alsoasked` name on PyPI; until 1.0.0 it is the default install.

### Added

- Initial release.
