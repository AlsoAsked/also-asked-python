# Changelog

All notable changes to this project that its users need to know about are documented in this file. The format is based
on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and this project follows
[Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Added

- Both clients accept a `deadline=` bound on every API method, and error fields are plain attributes.
- Every API method accepts `request_timeout`, `max_retries` and `max_retry_wait` overrides for that call.

### Changed

- **Breaking:** `request_timeout` is now a total per-attempt limit, including the response body, and defaults to 130
  seconds for every operation. Once response headers arrive, a body read also has a 30-second inactivity limit.
- **Breaking:** `verify_webhook` rejects API v1 webhook bodies with `WebhookMalformedBodyError`, and
  `WebhookFormat.V1` is removed.
- **Breaking:** `logger` accepts a `logging.Logger` or `logging.LoggerAdapter` as well as a callable. A logger object
  logs at debug level; logger exceptions are ignored.
- **Breaking:** `Search.is_deleted` and `SearchSummary.is_deleted` are removed; use `deleted`.
- **Breaking:** The `Search` constructor no longer accepts the internal `_queries_present` keyword.
- **Breaking:** After `close()`, every call raises `ConfigurationError` instead of `RuntimeError`. Calls already in
  progress finish first, and `new_idempotency_key` keeps working.
- **Breaking:** The default webhook body cap is 32 MiB, down from 1 GiB.
- Server-supplied response text and headers are returned as received.
- Response JSON numbers and timestamps are decoded with Python's standard parsers; fractional or out-of-range integers
  and zone-less timestamps read as missing.
- Compressed responses are decoded by httpx2; an unknown `Content-Encoding` still raises `UnexpectedResponseError`.
- The package metadata no longer marks the release as beta.
- An error from `perform_search` after the search was created is no longer retryable. Its message says to call
  `wait_for_search` instead, so you don't pay for a second search.
- `request_timeout` must be positive and finite, and `wait_timeout` and `deadline` must be finite.
- `start_search` is no longer cut off by the 20-minute default `wait_timeout`.
- Successful responses decode faster.
- The examples now handle unknown outcomes and long waits the way a real program needs to.
- The SDK no longer declares `httpcore2` as a direct dependency.

### Fixed

- `verify_webhook` checks the timestamp tolerance before the signature, so an expired delivery reports
  `timestamp_outside_tolerance`, and its message and enum docs don't call the request authentic.
- A logger that raises no longer loses a created search or fails a call.
- A non-numeric or out-of-range port in `base_url` raises `ConfigurationError` at construction instead of an
  `InvalidURL` on the first call.
- A poll that keeps getting `429` now backs off up to 8 seconds instead of retrying about every second.
- A response field of the wrong type decodes as missing instead of failing the whole response.
- Unusable JSON (huge numbers and deep nesting) raises an SDK error instead of `ValueError` or `RecursionError`.
- Every `429` is a `RateLimitError`, and a status of 600 or above is no longer retried as a server error.
- After a lost response, `perform_search` and `start_search` no longer read an unrelated error as proof that no search
  exists.
- `wait_for_search` with `wait_timeout=0` now checks the search once instead of failing without a request.
- A call whose `deadline` has already passed sends nothing and says so in its error message.
- Errors after a lost response keep the Ray ID, credits, rate limit and `Retry-After` of the last response.
- Ray IDs from Cloudflare error bodies are recorded when the `CF-Ray` header is missing.
- Late sleeps during `409` conflicts and `429`s raise the right error and never send an extra `POST`.
- `verify_webhook` is stricter about signing keys, headers and malformed bodies.
- Unusable headers, timestamps and `Retry-After` values, including overflowing integers, are treated as missing
  instead of misread.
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
