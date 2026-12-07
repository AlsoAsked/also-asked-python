# Changelog

All notable changes to this project are documented in this file. The format is based on
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and this project follows
[Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Added

- The conformance contract, pinned as the `conformance` submodule, and its shared checks: typos, rumdl, Vale,
  Biome, tombi and the shared-block drift check.
- The signature-only stub of the v1 public API: `AlsoAskedClient`, `AsyncAlsoAskedClient`, the models, the error
  classes, the enums and the generated `Language` and `Region` constants, `verify_webhook` and the
  `alsoasked.testing` module. Every call raises `NotImplementedError`; nothing is published.
- The lint, type and docstring gates of the plan (ruff, mypy, basedpyright, pydoclint and the `--verifytypes`
  gate), the tests, and the names check against the contract.
- The README draft, and the quick start, error and Django webhook examples it copies, which type-check against
  the stub in their own uv project.
- CI for lint, type checks, tests on Python 3.11 and 3.15, and the names check.
- `alsoasked.SearchInputs`, a frozen dataclass of the terms and the six search inputs as sent (`None` when the
  call didn't set one), which `SearchOutcomeUnknownError.search_inputs` now returns instead of a `Mapping`. Its
  docstring shows the safe resend with the error's idempotency key.

### Changed

- The conformance submodule moves to 234d219, the commit the contract-v1.0.0 tag will name.
- The `conformance` submodule moves to b29858b, whose names table lists the stub's names, and Biome now checks
  `biome.json`, which the shared sync writes in Biome's own format.
- The `conformance` submodule moves to fc35551, whose names table holds the owner's triage answers and lists
  `type.SearchInputs`.
