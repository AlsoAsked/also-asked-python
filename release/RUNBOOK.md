# Python release runbook

## Prerequisites

- The version constant is `src/alsoasked/_version.py`; `pyproject.toml` carries the same version, and
  `CHANGELOG.md` has an entry for it.
- The `conformance` submodule is on the latest contract tag. `mise run release` needs that.
- The PyPI and TestPyPI publishers name this repository, the workflow `release.yml` and the environments `pypi`
  and `testpypi`.
- Every registry action needs the owner's yes first.

## Verify locally

`mise run check` runs lint, both type checkers, the docstring and verifytypes gates, the test suite with
coverage floors, both conformance passes, the names check, the package build and allow-list, the installed-wheel
quickstart, the examples, the snippet check, the API-break report and the dependency audit.

`mise run health:memory` records the decode budget. `mise run lowest-direct` runs the suite against the lowest
direct dependencies.

## Rehearse on TestPyPI

1. Dispatch `.github/workflows/release.yml` from `main` with `rehearsal=true`.

2. The run builds `X.Y.Z.devN`, creates no tag and no GitHub release, runs the release's verify steps, signs the
   files and uploads only to TestPyPI. A last job installs the wheel from TestPyPI by hash.

3. Show the owner the verify results, then approve the `testpypi` environment.

4. Check the attestation against the branch:

   ```sh
   gh attestation verify alsoasked-X.Y.Z.devN-py3-none-any.whl \
     --repo AlsoAsked/also-asked-python \
     --signer-workflow AlsoAsked/also-asked-python/.github/workflows/release.yml \
     --source-ref refs/heads/main
   ```

## Release

1. Confirm CI on the head of `main` is green and the changelog is final.

2. Run `mise run release vX.Y.Z`. Show the owner the verify results, then approve the `pypi` environment.

3. Verify the published files:

   ```sh
   gh attestation verify alsoasked-X.Y.Z-py3-none-any.whl \
     --repo AlsoAsked/also-asked-python \
     --signer-workflow AlsoAsked/also-asked-python/.github/workflows/release.yml \
     --source-ref refs/tags/vX.Y.Z
   pypi-attestations verify pypi --repository https://github.com/AlsoAsked/also-asked-python <file>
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
- An injected sync `http_client` keeps httpx2's per-read `request_timeout`; `deadline` and `wait_timeout` act only
  between reads for it. The client the SDK creates holds all three in total.
