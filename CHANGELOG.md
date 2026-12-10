# Changelog

All notable changes to this project that its users need to know about are documented in this file. The format is based
on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and this project follows
[Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Fixed

- A 409 is retried only when it is the API's typed `idempotency_key_in_progress`; any other 409 (for example a
  proxy's) raises `APIError` at once.
- Call arguments are checked before anything is sent: `terms` with a lone surrogate, a `language`, `region`,
  `fresh` or `notify_webhooks` of the wrong type, a `wait_timeout` or `deadline` that isn't a number of seconds
  (or is NaN or negative), and a `search_id` or `idempotency_key` that isn't text raise `InvalidArgumentError`.
- Sending on a closed HTTP client raises `RuntimeError` at once.
- A poll failure after a `perform_search` whose first POST attempt was ambiguous and whose retry succeeded now raises
  the poll's own error, or `SearchWaitTimeoutError`, instead of `SearchOutcomeUnknownError`.
- `SearchWaitTimeoutError` raised in the first poll gap and `APITimeoutError` raised when the deadline cuts a 5xx
  backoff now carry the last response's `ray_id`, `credits` and `rate_limit`; the second no longer says no response
  arrived.
- `SearchOutcomeUnknownError.__cause__` of a timed-out POST is an `APITimeoutError`.
- Failures that happen before anything is sent (a closed HTTP client, coordinates that aren't plain numbers) are
  raised at once instead of being retried and reported as network failures.
- An API key or `user_agent_suffix` with non-ASCII characters is a `ConfigurationError` at construction, so the key
  can no longer appear in a later error's `__cause__`.
- Constructor options are type-checked (`max_retries=2.5`, a string `max_retries` or a bytes key raise
  `ConfigurationError`), and a `base_url` with a query, fragment, credentials, whitespace or empty path segments is
  rejected.
- An out-of-range `X-RateLimit-Reset` or a very long numeric `Retry-After` or `X-AlsoAsked-Credits` reads as absent
  instead of raising `ValueError` or `OverflowError`.
- The request-ID sentence of a `list_searches` error names `GET /search` without the query string.
- A wire `depth` of `false` decodes to `None`, not `0`.
- A response with a `Content-Encoding` no decoder handles is an `UnexpectedResponseError` naming the encoding, and
  an error status with one is an `APIError` that names it.
- A redirect without a `Location` header says so.
- `httpcore2`, which the SDK imports, is now a declared dependency.
- A 409 on `POST /search` that isn't the API's `idempotency_key_in_progress` response (a proxy's HTML, JSON without
  that `status`) is no longer retried as an idempotency conflict. It raises `APIError`, or
  `SearchOutcomeUnknownError` with the generic message after a lost response.
- A retried `delete_search` whose DELETE got a typed `not_found` after a lost response and then a 429 now confirms
  the deletion instead of raising `NotFoundError`.

## [1.0.0-beta.1] - 2026-12-08

The first beta of the Python SDK, built against the AlsoAsked API v1.1 and `contract-v1.1.1`. It claims the
`alsoasked` name on PyPI; until 1.0.0 it is the default install.
