# Agent notes

- Run `mise install`, then `mise run check` (lint, type checks, tests, conformance results, coverage,
  packaging, examples and audits). CI runs the same tasks; the version matrix is in `.github/workflows`.
- The contract is `conformance/CONTRACT.md` (the submodule; never edit it). Public names must match
  `conformance/contract/names.json`; `mise run names` checks them.
- Generated files, don't edit: `src/alsoasked/_locales.py` (`uv run --locked python tools/generate_locales.py`) and `src/alsoasked/_client.py` (`uv run --locked python tools/generate_clients.py`, generated from `_async_client.py`).
- Run Python tools with `uv run --locked`, never `uvx` or a bare `python3`. Builds use the pinned
  `mise exec -- uv`; the machine's older standalone uv cannot complete the sdist build.
- The release runbook is `release/RUNBOOK.md`; the version constant is `src/alsoasked/_version.py`.
- `CHANGELOG.md` is for people skimming a release: one short line per change, saying what changed for the user,
  with no edge cases, mechanism or test detail.
