# Python release runbook

## Version and prerequisites

- Version constant: `src/alsoasked/_version.py`; `pyproject.toml` carries the same version.
- Contract pin: `conformance` at `contract-v1.0.1` (the 409 retry-budget scenario; `contract-v1.0.0` was the freeze).
- Every registry action needs the owner's yes in the session first. TestPyPI's pending publisher
  names `AlsoAsked/also-asked-python`, workflow `release.yml`, environment `testpypi`; PyPI's names
  the same workflow and environment `pypi`.

## Local verification before a release

`mise run check` runs lint, both blocking type checkers, docstring and verifytypes gates, the full
test suite with coverage floors, both conformance passes and the frozen results checker, the names
check, package build and allow-list, the installed-wheel quickstart, all examples and handler tests,
the snippet check, the API-break report and the dependency audit.

`mise run health:memory` records the decode budget. `mise run lowest-direct` records the lowest
runtime resolution and whether `uv pip install` honours `exclude-newer`.

## TestPyPI rehearsal

1. Confirm the repo is public, the go-public checklist is complete, and the TestPyPI pending
   publisher exists.
2. Dispatch `.github/workflows/release.yml` from `main` with `rehearsal=true`.
3. The rehearsal builds `1.0.0.devN` (N is the run number), creates no tag and no GitHub release,
   runs the same verify steps as a release (the `sandbox` environment's reviewer approves that
   job), signs the distributions, and uploads only to TestPyPI. A last job without `id-token`
   installs the rehearsal wheel from TestPyPI by hash, with its dependencies from PyPI by hash.
4. Show the owner the rehearsal verify results; with their yes, approve the `testpypi` environment.
5. Check the run's attestation verification against `refs/heads/main`, the TestPyPI files, and
   the install check. Re-run the same dispatch once and confirm it is harmless.

Status: not run yet. In particular, the first `actions/attest` run on RunsOn is still outstanding.
Record its result here. If RunsOn refuses `actions/attest`, move only the attest job (artifact only,
no checkout) to a GitHub-hosted runner; if PyPI rejects attestations from RunsOn, move only
sign-and-publish to a GitHub-hosted job. Every release keeps attestations.

## PyPI 1.0.0b1

1. Confirm the PyPI pending publisher exists and CI on the head of `main` is green.
2. Run `mise run release v1.0.0-beta.1`; approve the `pypi` environment after showing the owner
   the verify results and getting their yes.
3. Verify the published files with `gh attestation verify`, `pypi-attestations verify pypi`, and
   the release's same-bytes job. Check that `pip install alsoasked==1.0.0b1` works in a clean venv.
4. Add the second owner on PyPI (a `duties.yaml` duty).

Status: not run yet.

## Notes

- The local standalone uv 0.9.28 fails to build the sdist with a malformed-pax error; the pinned
  uv 0.13.10 (`mise exec -- uv`) builds both artifacts. CI uses the pinned uv.
- `uv build --wheel` and `uv build --sdist` are run separately; a combined `uv build` was observed
  to build the wheel without the package when run through uv 0.13.10 in this checkout. The package
  allow-list checker now fails a wheel that contains no `alsoasked/__init__.py`.
- Section 8b's open question is resolved: `uv pip install` honours `[tool.uv] exclude-newer` in the
  lowest-direct job. The probe resolves the newest httpx2 release inside the 7-day window at run
  time and fails if uv installs it. On 2026-12-08 it selected `httpx2==2.18.1`, which uv filtered,
  while the lowest-direct resolution selected httpx2 2.12.0. The standalone `uv` 0.9.28 also failed
  to build the sdist, so CI and local tasks use the pinned uv.
- Griffe confirmation (plan section 3, Python notes): griffe does not read field or enum-member
  docstrings from this SDK's source shape. pydoclint's DOC606 gate requires the class `Attributes:`
  section instead, and `tests/test_docstrings.py` reads those sections. This is a plan correction:
  the docstring gate validates the `Attributes:` text, not a separate griffe view. The owner
  accepted this on 2026-12-08.
- The independent review (plan section 6 step 5.2) ran on 2026-12-08 inside the prompt-5 Claude
  Code quality review, at the owner's direction: 2 blocking, 13 should-fix and 6 minor findings.
  All are fixed except the two contract items on the change list below. The report and the
  responses are in `~/Documents/sdk-v2-reviews/05/independent-review/`. The prompt-5 Claude Code
  quality review is separate and ran on 2026-12-07/08; its report is in `~/Documents/sdk-v2-reviews/05/`.
- The mock-server key-regeneration gap is a contract-repo issue: the SDK's own key seam now fails on
  over-use, but the socket mock must enforce the same rule for every SDK. It is on the contract
  change list.
- The conformance mock's generated depth-3 body is about 540 MB, not the plan's about 250 MB. The
  memory budget imports the generator rather than copying it, so the figure is comparable with the
  mock, and reports the decode-only RSS delta: on 2026-12-08 CPython 3.11 held 1,093.5 MiB after
  generation, peaked at 1,709.3 MiB, and added 615.8 MiB for the decode (3.52 s). The size difference
  is on the contract change list.
