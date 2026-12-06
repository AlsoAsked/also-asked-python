# Agent notes

- Run `mise install`, then `mise run check` (lint, type checks, tests and the names check). CI runs the same tasks.
- The contract is `conformance/CONTRACT.md` (the submodule; never edit it). Public names must match
  `conformance/contract/names.json`; `mise run names` checks them.
- Generated file, don't edit: `src/alsoasked/_locales.py` (`uv run --locked python tools/generate_locales.py`).
- Run Python tools with `uv run --locked`, never `uvx` or a bare `python3`.
