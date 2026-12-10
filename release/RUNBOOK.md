# Python release runbook

## Version and prerequisites

- Version constant: `src/alsoasked/_version.py`; `pyproject.toml` carries the same version.
- Contract pin: `conformance` at `contract-v1.1.15` (an untyped 409 isn't the idempotency conflict, a retried
  DELETE's `not_found` after a lost response and a 429 still confirms, a 300.4 s webhook vector and the
  fractional-clock vectors, on top of `contract-v1.1.2`'s wording and mock fixes,
  `contract-v1.1.1`'s cut-off redirect scenario, keyword-argument names check and runner rules, and v1.1.0's
  header trickle and short compressed streams;
  `contract-v1.0.1` added the 409 retry-budget scenario and `contract-v1.0.0` was the freeze).
  `mise run release` needs the submodule on the latest tag.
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
   runs the same verify steps as a release, signs the distributions, and uploads only to TestPyPI.
   A last job without `id-token`
   installs the rehearsal wheel from TestPyPI by hash, with its dependencies from PyPI by hash.
4. Show the owner the rehearsal verify results; with their yes, approve the `testpypi` environment.
5. Check the run's attestation verification against `refs/heads/main`, the TestPyPI files, and
   the install check. Re-run the same dispatch once and confirm it is harmless.

Status: run on 2026-12-08, run 48124850549 on `d995fc6`, owner's yes for the dispatch, the approval and the
rerun.

- Build, verify (packaging test, audit, sandbox smoke and memory budget from the installed wheel),
  attest, publish and the install check all passed. `alsoasked` 1.0.0.dev1 is on TestPyPI (wheel and
  sdist).
- `actions/attest` works on RunsOn: `gh attestation verify alsoasked-1.0.0.dev1-py3-none-any.whl
  --repo AlsoAsked/also-asked-python --signer-workflow
  AlsoAsked/also-asked-python/.github/workflows/release.yml --source-ref refs/heads/main` exits 0,
  and the certificate shows `refs/heads/main`, commit `d995fc6` and a self-hosted runner. No job moved to
  a GitHub-hosted runner. TestPyPI's `/integrity/.../provenance` returns a PEP 740 publish attestation for
  the wheel from environment `testpypi` of `release.yml`.
- The sandbox environment has no reviewer (plan sections 4.6 and 5), so the verify job started at once; only
  `testpypi` paused.
- Rerun: `gh run rerun` of the whole run rebuilt dev1 with a newer `uv_build` (0.13.11 against 0.13.10 the
  first time: only `WHEEL` and `RECORD` differ). The range's rolling 7-day `exclude-newer` window had passed
  0.13.11's upload time (2026-12-01 18:42Z) between the two builds, though 0.13.13 was the newest in range.
  `uv publish --check-url` refused with "Local file and index file do not match". Nothing was
  overwritten and nothing new uploaded, so a rerun is harmless but it fails closed. Re-run only the failed
  jobs after a partial publish: they reuse the build's files. After a whole-run rerun, or any change of the
  build, cut a new version. The owner decided on 2026-12-08 to pin `uv_build` to the exact version, a departure
  from plan section 3's range (plan amended); a local build of the released commit reproduces the PyPI hashes.
- Rerun of the publish job alone, shown on 2026-12-08 with the owner's yes: run 48157648297 (`1.0.0.dev3`, on
  `b1e83a2`, `uv_build` pinned) published once; rerunning only `rehearse-publish` over the same artefacts printed
  "already exists, skipping" for the wheel and the sdist, the job succeeded and the install check followed. So both
  halves of "a re-run of the release is harmless" are shown: the publish-only rerun skips and continues, and a
  whole-run rerun that changes the bytes fails closed. (A whole-run rerun with the pinned backend wasn't run
  again; a local rebuild of the released commit reproduces the PyPI hashes.)

## PyPI 1.0.0b1

1. Confirm the PyPI pending publisher exists and CI on the head of `main` is green.
2. Run `mise run release v1.0.0-beta.1`; approve the `pypi` environment after showing the owner
   the verify results and getting their yes.
3. Verify the published files with `gh attestation verify`, `pypi-attestations verify pypi`, and
   the release's same-bytes job. Check that `pip install alsoasked==1.0.0b1` works in a clean venv.
4. Add the second owner on PyPI (a `duties.yaml` duty).

Status: published on 2026-12-08, tag `v1.0.0-beta.1` at `5a1a2bc`, run 48143990589, with the owner's yes for
the eval waiver, `mise run release`, and the `pypi` approval. The reduced eval did not run: the harness
(prompt 12 part A) doesn't exist, and the owner waived it for the beta.

- PyPI has `alsoasked` 1.0.0b1 (wheel `9ca78db5…`, sdist `f3f8c63d…`). The wheel is byte-identical to a local
  build, since `uv_build` is now pinned exactly.
- `gh attestation verify` passes on both files with `--source-ref refs/tags/v1.0.0-beta.1`, and
  `pypi-attestations verify pypi --repository https://github.com/AlsoAsked/also-asked-python` says OK for both.
- The `finish` job's same-bytes check passed; the GitHub release is a pre-release, immutable, with the two
  files and `SHA256SUMS`.
- A clean venv installs it with `pip install alsoasked` (no pin, no `--pre`) and with `alsoasked==1.0.0b1`.
- `post-publish` failed once: the quickstart tool's own `pip install` of the new release failed right after
  upload and hid pip's stderr, so the cause isn't confirmed (the first install in the step had worked, which
  points to a registry edge that was late). Re-running
  only the failed job passed, and publish was not re-run. The tool now retries five times and prints pip's
  stderr.
- Still for the owner: add the second PyPI owner (a `duties.yaml` duty).

## .NET exchange-only rehearsal (run in parallel, plan section 4.8)

Run on 2026-12-08, with the owner's yes for the admin batch, the temporary rule, the dispatch and the approval.

- `also-asked-dotnet` was made public after a full-history scan (the scan covered every ref, including local
  checkpoint refs, so the count of 30 includes commits that aren't on `main`; `main` had 14 commits at the flip;
  no keys; the committed `AlsoAsked.snk` is the planned strong-name key pair). Its log is
  `~/Documents/sdk-v2-backups/13/secret-scan-dotnet-final.log`, and the Python repo's re-scan after the flip is
  `~/Documents/sdk-v2-backups/5/secret-scan-rescan-final.log` (only synthetic fixture keys). `nuget` got the owner as required reviewer with no
  admin bypass; `sandbox` lost its admin bypass. Private vulnerability reporting and immutable releases
  are on, and a CodeQL workflow (`actions`, `csharp`, no build) ran green. Before and after JSON is in
  `~/Documents/sdk-v2-backups/13/`. The plan's checklist puts the CodeQL commit before vulnerability reporting
  and immutable releases; both repos did those two first, which had no security effect.
- The owner created the nuget.org policy (repository `AlsoAsked/also-asked-dotnet`, workflow `release.yml`,
  environment `nuget`, package pattern `AlsoAsked`, scope "push new packages and package versions"). The
  repo variable `NUGET_USER` is `AlsoAsked`.
- `release.yml` holds a dispatch-only `exchange` job. It requests a GitHub OIDC token for audience
  `https://www.nuget.org` (URL-encoded), POSTs it to `https://www.nuget.org/api/v2/token` with
  `{"username": …, "tokenType": "ApiKey"}`, fails on an empty or `null` `apiKey`, masks the key and
  pushes nothing. The template check needs the shared blocks, so a `pipeline` job (tag refs only, never
  run today) carries them until the .NET build adds the real release jobs.
- Run 48149870548, from `main` with a temporary `main` branch policy on `nuget` and the owner's approval:
  nuget.org answered HTTP 200 and issued a key. No key appears in the log. The `main` rule was then
  deleted, and `gh api` shows only `tag:v*` again, with the reviewer and no admin bypass.
- Still open for the .NET beta: the policy is "temporarily active for 7 days" until a publish gives
  nuget.org the repository and owner IDs; confirm it is active (restart the window if not) before the first
  push, and switch its scope to "push only new package versions" afterwards. The owner adds the second
  package owner, who creates the standby policy.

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
- The independent reviews. The first (plan section 6 step 5.2) ran on 2026-12-08 inside the prompt-5 Claude
  Code quality review, at the owner's direction: 2 blocking, 13 should-fix and 6 minor findings, all fixed
  except two contract items that shipped later in `contract-v1.1.0`. Its report and responses are in
  `~/Documents/sdk-v2-reviews/05/independent-review/`. The second (prompt 11's helper, on `63bf3a6`) found 19
  findings, F1 to F19; its report, the owner's triage, the responses and a fix check are in
  `~/Documents/sdk-v2-reviews/05-continuation/`. Both are separate from the prompt-5 Claude Code quality
  review of 2026-12-07/08 (`~/Documents/sdk-v2-reviews/05/`).
- The "too many keys" rule belongs to the runner's key seam, not the mock (the mock only sees the keys
  that are sent): the Python runner now reads each scenario's top-level `keys` and fails on any extra
  key, with a self-test. The other five SDKs' runners need the same; it is not a contract change.
- The conformance mock's generated depth-3 body was about 540 MB, not the plan's about 250 MB;
  contract-v1.1.0 makes it 244,421,168 bytes. The memory budget imports the generator rather than
  copying it, so the figure is comparable with the mock, and reports the decode-only RSS delta: on
  2026-12-08 CPython 3.11 held 498.8 MiB after generation, peaked at 791.7 MiB, and added 292.9 MiB
  for the decode (1.45 s).
- The sandbox's `[rate_limit]` term gave two requests, not the plan's three, because `start_search`'s
  15 s 409 budget cut the second 429 sleep; that was a Python bug, fixed on 2026-12-08, and the smoke
  suite asserts three.
- An injected sync `http_client` keeps httpx2's per-read `request_timeout`; only the sync client the SDK
  creates and the async client hold it, `wait_timeout` and `deadline` in total. For an injected sync client
  `deadline` and `wait_timeout` also act only between reads, in the headers and in a body read; the contract
  names this exception (`contract-v1.1.2`).
- uv 0.13.10 uploads `.publish.attestation` files with `uv publish` (a dry run checks them), and the
  PEP 740 signer runs on the runner's system `python3` in a venv. RunsOn accepted the attestations on
  2026-12-08 (see the rehearsal above). Plan section 4.3's open `--source-digest` question wasn't decided: the
  verification commands here use `--source-ref` only.
- Contract history: `contract-v1.0.1` was re-created on the rewritten commit `b21235d` on 2026-12-08, after the
  owner asked for the `Co-authored-by: Copilot` trailers to be removed from every commit. The old commits
  (Python `323830b`, conformance `fc40290`) still resolve by SHA on GitHub and carry the trailer, but no branch or
  tag reaches them. This was the one move of a published contract tag; plan section 4.4's rule that a tag is never
  moved is meant for releases and was broken here on the owner's instruction, before any other SDK pinned it.
