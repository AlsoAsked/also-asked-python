# Changelog

All notable changes to this project that its users need to know about are documented in this file. The format is based
on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and this project follows
[Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

## [2.0.2] - 2026-12-18

### Changed

- Built against contract-v7.0.7, whose only change is to the options tables of the developer docs. The SDK's
  behaviour is the same as in 2.0.1.

## [2.0.1] - 2026-12-18

### Fixed

- The Django webhook example allows 1 GiB request bodies, since a large search's webhook is about 250 MB.

## [2.0.0] - 2026-12-17

### Added

- A `logger` client option, taking a `logging.Logger`, a `logging.LoggerAdapter` or a callable. It logs one debug
  message per attempt, retry or response, never with keys, bodies or headers, and errors it raises are ignored.
- Per-call `request_timeout`, `max_retries` and `max_retry_wait` overrides on every API method.
- A `deadline=` bound on every async client method, as the sync client already had.

### Changed

- **Breaking:** `request_timeout` now defaults to 130 seconds for every operation (it was 30 seconds except for a
  synchronous one-term `perform_search`) and covers the whole attempt, body included. The sync client can still
  overrun it while headers or body bytes trickle in; the async client cannot.
- **Breaking:** `request_timeout=0` is refused, and `wait_timeout` and `deadline` must be finite.
- **Breaking:** When the deadline cuts short the wait after a `429`, the call raises `APITimeoutError` instead of
  `RateLimitError`.
- **Breaking:** `verify_webhook` rejects webhook bodies created through API v1 with `WebhookMalformedBodyError`, and
  `WebhookFormat.V1` is removed.
- **Breaking:** A `base_url` whose last path segment is `v1` is refused with `ConfigurationError`.
- **Breaking:** After `close()`, every call raises `ConfigurationError` instead of `RuntimeError`, even with an
  injected `http_client`. Calls already in progress finish first.
- Response integers outside their declared range, and timestamps without a time zone, read as missing. Timestamps are
  returned in UTC.
- An error from `perform_search` after the search was created is no longer retryable. Its message says to call
  `wait_for_search` instead, so you don't pay for a second search.
- A poll that keeps getting `429` without `Retry-After` now backs off up to 8 seconds instead of retrying about
  every second.
- `start_search` is no longer cut off by the 20-minute default `wait_timeout`.
- `httpcore2` is no longer a direct dependency.
- The package is no longer marked as beta.
- The examples handle unknown outcomes and long waits the way a real program needs to.

### Removed

- **Breaking:** `Search.is_deleted` and `SearchSummary.is_deleted`; use `deleted`.

### Fixed

- `verify_webhook` checks the timestamp before the signature, so an expired delivery reports
  `timestamp_outside_tolerance`, and its message no longer calls the request authentic.
- A webhook signing key that isn't a string, or starts or ends with a character that isn't printable ASCII, raises
  `ConfigurationError`.
- Unusable JSON, such as huge numbers or deep nesting, raises an SDK error instead of `ValueError` or
  `RecursionError`.
- Wrong-typed `coordinates` or webhook keys raise SDK errors instead of `AttributeError` or `TypeError`.
- A `429` response is always a `RateLimitError`, whatever error code its body carries.
- After a lost response, `perform_search` and `start_search` no longer take an unrelated error as proof that no search
  exists.
- `wait_for_search` with `wait_timeout=0` checks the search once instead of failing without a request.
- A call whose `deadline` has already passed says no request was sent.
- Errors after a lost response keep the Ray ID, credits, rate limit and `Retry-After` of the last response.
- Repeated headers, negative credits and empty or comma-joined request and Ray IDs read as missing, and a huge
  `Retry-After` is clamped to one year.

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
