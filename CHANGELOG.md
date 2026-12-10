# Changelog

All notable changes to this project that its users need to know about are documented in this file. The format is based
on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and this project follows
[Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Added

- Initial release.

### Fixed

- A 409 on `POST /search` that isn't the API's `idempotency_key_in_progress` response (a proxy's HTML, JSON without
  that `status`) is no longer retried as an idempotency conflict. It raises `APIError`, or
  `SearchOutcomeUnknownError` with the generic message after a lost response.
- A retried `delete_search` whose DELETE got a typed `not_found` after a lost response and then a 429 now confirms
  the deletion instead of raising `NotFoundError`.

## [1.0.0-beta.1] - 2026-12-08

The first beta of the Python SDK, built against the AlsoAsked API v1.1 and `contract-v1.1.1`. It claims the
`alsoasked` name on PyPI; until 1.0.0 it is the default install.
