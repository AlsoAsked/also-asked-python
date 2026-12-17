# Python release runbook

## Prerequisites

- The version constant is `src/alsoasked/_version.py`; `pyproject.toml` carries the same version, and
  `CHANGELOG.md` has an entry for it.
- The `conformance` submodule is on the latest contract tag. `mise run release` needs that.
- The PyPI publisher names this repository, the workflow `release.yml` and the `pypi` environment.
- Every registry action needs the owner's yes first.

## Verify locally

`mise run check` runs lint, the type check and docstring gates, the test suite with coverage floors, both
conformance passes, the names check, the package build and allow-list, the installed-wheel quickstart, the examples,
the snippet check, the API-break report and the dependency audit.

`mise run health:memory` records the decode budget. `mise run lowest-direct` runs the suite against the lowest
direct dependencies.

## Release

1. Confirm CI on the head of `main` is green and the changelog is final.

2. Run `mise run release vX.Y.Z`. Show the owner the verify results, then approve the `pypi` environment.

3. Verify the published files:

   ```sh
   gh attestation verify alsoasked-X.Y.Z-py3-none-any.whl \
     --repo AlsoAsked/also-asked-python \
     --signer-workflow AlsoAsked/also-asked-python/.github/workflows/release.yml \
     --source-ref refs/tags/vX.Y.Z
   ```

   The release's same-bytes job compares the files on PyPI with the attested build.

4. Install it in a clean virtual environment and run the quickstart.

5. Sync the developer docs: in the spec repo, with this repo checked out at `vX.Y.Z`, run the `snippets.py docs`
   command that `mise run release` prints. The CI docs check on `main` lists the blocks it changes. An example-only
   fix later can be synced from a later commit on `main`, without a release.

## Notes

- Use the pinned uv (`mise exec -- uv`); an older standalone uv can't build the sdist.
- Build the wheel and the sdist with separate `uv build --wheel` and `uv build --sdist` commands.
- `uv_build` is pinned exactly, so a local build of a released commit reproduces the published hashes.
- Re-run only the failed jobs after a partial publish; they reuse the build's files and skip files already
  uploaded. After a whole-run rerun or any change to the build, cut a new version: the publish fails closed when
  the bytes differ.
- A blocking connect, write or header read in an injected sync `http_client` is still bounded by httpx2's own
  per-operation timeout. The SDK enforces the attempt's `request_timeout`, `deadline` and `wait_timeout` over the
  body read and between reads for both clients. The sync client can still overrun while response headers or body
  bytes trickle in; the async client bounds the whole call with `asyncio.timeout()`.
