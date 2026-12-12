# Internal changelog

The development history of this SDK: refactors, tests, tooling, CI and the other changes its users don't see. It
is written by hand, in the same commit as the change, in the format of [Keep a Changelog](https://keepachangelog.com/en/1.1.0/).
Anything a user of the SDK needs to know about goes in [CHANGELOG.md](CHANGELOG.md) instead.

## [Unreleased]

## [1.0.1] - 2026-12-12

### Changed

- Encoding tests gate on what httpx2 asks for, as the API answers, not on what the SDK can decode: a gate on the
  SDK's side can't fail, which is how 1.0.0 shipped a zstd decoder that missed `backports.zstd`. New tests check
  that each encoding in httpx2's `Accept-Encoding` header has a decoder and decodes over a real socket (sync and
  async); the conformance runner runs the `zstd` and `br` cases when httpx2 asks for them; the zstd body tests
  compress with `compression.zstd` or `backports.zstd`. The mock transport hands back bodies httpx2 already
  decoded, so only socket tests reach the SDK's decoder.
- `backports.zstd` is a default dependency group before Python 3.14 (and in the lowest-direct and newest runs), so
  the 3.11 and 3.13 CI cells ask for zstd; the 3.12 cell leaves it out, so a runtime that doesn't ask for zstd is
  tested too.
- The conformance submodule moves to contract-v1.1.21, whose snippet tooling also fills and records the tables of
  this SDK's page in the developer docs. Nothing in this SDK changes.
- The conformance submodule moves to contract-v1.1.20, whose snippet tooling also fills and records the developer
  docs' shared tables of SDKs and methods. Nothing in this SDK changes.
- The conformance submodule moves to contract-v1.1.19. The new `docs:check` task (in `mise run check`, and a CI
  step after the snippet check) clones the spec repo and lists the developer docs blocks the next docs sync changes;
  it fails only on a docs marker whose example region is gone. The release runbook's last step syncs the docs.
- Every example that turns retries off says why, because readers and the developer docs copy examples as the
  recommended setup: `safe_resend` and `iterate_searches` say to keep the default in production, `retry_loop` that
  its loop does the retrying, `serverless` that a function shouldn't sleep through a rate-limit wait, and
  `configuration` (and so the README) what `max_retries=0` does. `bulk_search` and the Celery `queue_job` no longer
  turn them off: their mock sessions never needed it, and a bulk or queued job should let the SDK retry.

## [1.0.0] - 2026-12-11

### Changed

- The README follows the new template of the conformance contract (v1.1.18): eleven short sections
  led by tasks, about 190 lines shorter. The network and timeout notes, the blocking times, the large-body figures, the
  webhook delivery facts, the framework table and the retry, serverless and queue-job recipes leave it for the SDK's
  docs page and `examples/`; the supported versions and the release verification move to SECURITY.md.
- Every runnable README block is still an example region. New: `core/search_options.py`, `core/catch_errors.py`,
  `core/configuration.py` and `core/sign_webhook.py`. `core/idempotency_key.py` reads as the README's recipe, and the
  Django webhook view keeps its deploy notes above the region, so the README shows the handler without them. The
  examples the README copies keep their module docstring above the region for the same reason.
- `llms.txt` is removed: nothing read it but the snippet sync.
- The quick start matches the TypeScript SDK's: the term "how to brew coffee" with the language `en` and the region
  `gb`, and the same printed lines (`status:` in lower case for a term that didn't succeed).
- `core/catch_errors.py` searches "how to make cold brew", the term of the other SDKs' example.
- SECURITY.md states the deprecation rule of plan section 4.9, as the PHP SDK's does: deprecated in a minor release,
  removed only in a later major and at least six months later. It said one minor release.
- The conformance submodule moves from contract-v1.1.17 to the contract-v1.1.18 tag, which holds this template, its
  README check and the mock sessions of the new examples.
- The blocking-time docs of `perform_search` and `start_search` (sync and async) and the README table give the
  contract's figures: about 2.8 minutes for `start_search`, and about 4.2 minutes for the POST of one term.
- The sdist no longer carries `examples/` or `conformance-skips.json` (plan section 5: examples and conformance data
  stay in the repo); `tools/check_package.py` allows what is left, and `pyproject.toml.orig`, which uv's build backend
  always writes.
- The README and `llms.txt` say a webhook body can be hundreds of megabytes and that Django's
  `DATA_UPLOAD_MAX_MEMORY_SIZE` must be raised, with the setting to write.
- The conformance contract is pinned at v1.1.17, which describes the conformance trace this SDK already writes.
- The conformance contract is pinned at v1.1.16, and the in-process conformance run writes the normalised `trace` of each
  passed result (elapsed virtual time, the requests in order with their virtual time, each step's outcome), which the
  cross-SDK review compares; `InProcessTransport` logs each request for it.
- `Engine._retry` hands counting a conflict wait to `_spend_conflict`, which keeps it under the lint complexity limit.
- The development history moved from `CHANGELOG.md` to this file. `CHANGELOG.md` now lists only the changes users of the SDK need to know about, starting with "Initial release".
- `_transport.py` (1,665 lines) is five modules: `_config.py` (the client's configuration and argument
  validation), `_response.py` (a received response and its header parsing), `_response_errors.py` (turning a
  response into the contract's error), `_body.py` (body reads inside the call's time bounds) and a 630-line
  `_transport.py` with the request and retry drivers. The files that hold the request, body and error code
  each keep the 100% coverage floor, and the transport's long ruff ignore list is down to the three codes the
  request methods need.
- The conformance runner (1,631 lines) is seven modules in `tests/conformance_support/`: scenarios and the
  manifest, the in-process transport and virtual clock, outcome normalising, the extra checks (repeated sentences,
  key fields, real time), client building with the key seam, the mock server and the driver. The transport tests
  (1,491 lines) are five files in `tests/http_layer/`, one each for configuration, responses, response errors, body
  reads and the request loops. The clients' and the errors' ruff ignores are down to what their signatures need.
- The conformance submodule is pinned to `contract-v1.1.2`: wording for an injected sync client's body reads and
  a cut-off redirect, the mock's port-file fix, and the contract's own version label. The expected results stay
  277.
- The conformance submodule is pinned to `contract-v1.1.15`, 282 expected results. The releases since v1.1.2 add
  fractional-clock webhook vectors, the untyped-409 scenario and the retried-DELETE 429 cases, and change the shared
  `.gitattributes` and `.vale.ini` blocks, which `mise run sync-shared` copied.

### Fixed

- Only a 409 whose JSON body has `status` `idempotency_key_in_progress` is waited out as the idempotency conflict;
  `classify` checks the typed status. Any other 409 (HTML, JSON without that status) is never retried: it is an
  `APIError`, or after a lost response a `SearchOutcomeUnknownError` with the generic message.
- A retried DELETE's typed `not_found` is confirmed after any earlier lost or 5xx attempt, in either order with a 429
  (`last_failure_retryable` is no longer reset by a 429).
- A response with a `Content-Encoding` no decoder handles is an `UnexpectedResponseError` naming the encoding even
  when its raw bytes happen to be JSON (it returned the model before).
- A redirect without a `Location` header says so instead of "redirected to None".
- An error status with an unknown `Content-Encoding` is an `APIError` that names the encoding (it told you to check
  the base URL); replacing the transport's clock reaches its error and body helpers again; the 100% coverage floor
  covers `_config.py` and `_response.py` too; and the module, ruff and docstring text the splits left behind is
  corrected, including 31 placeholder `Returns:` lines.
- Cleanups from the structural list: `Search.is_complete` uses `SearchStatus`, the body-JSON helper is one
  function (`decode_response_json`), `_async_sleep` imports nothing locally, and about 70 docstring lines that
  only repeated a parameter's name now say what it is.
- The post-publish quickstart retries its install of the new release and prints pip's stderr when it
  fails; it failed once on the 1.0.0b1 release run, probably because the registry's edge was late.

## [1.0.0-beta.1] - 2026-12-08

The first beta of the Python SDK, built against the AlsoAsked API v1.1 and `contract-v1.1.1`. It claims the
`alsoasked` name on PyPI; until 1.0.0 it is the default install.

### Added

- The full v1 SDK against the frozen `contract-v1.0.0`: sync and asyncio clients, models, errors,
  generated language and region constants, webhook verification and the `alsoasked.testing` helpers.
- Sync and async conformance runners, result merging and local edge tests. All 277 expected Python
  results pass through the frozen checker; the coverage floor is 90% overall and 100% on the
  webhook, retry and error files.
- The memory-budget probe for the 1,000-term depth-3 body, the package allow-list check, lowest-direct
  and newest-dependency jobs, the dependency audit, API-break report and sandbox smoke task.
- The full examples project: core operations, safe resend, retries, rate limits, timeouts, bulk search,
  Celery, Lambda-style serverless, Django, Flask, FastAPI and testing examples, each with its expected
  output or handler test.
- Release automation for a TestPyPI rehearsal, PyPI trusted publishing, PEP 740 attestations, GitHub
  artifact attestations, the draft GitHub release and same-bytes verification.
- CI on Python 3.11 to 3.15 plus the free-threaded 3.14t and 3.15t builds, with the shared lint,
  type, docstring, packaging, examples, snippet and dependency gates.
- `alsoasked.SearchInputs`, a frozen dataclass of the terms and the six search inputs as sent (`None`
  when the call did not set one), which `SearchOutcomeUnknownError.search_inputs` returns.
- The sans-IO retry engine: the retry budget, 409 conflict budget, deadline bounds, response-class
  policy and error construction are written once in `_engine.py` and `_policy.py`, and the sync and
  async transports are thin drivers that perform only I/O.

### Changed

- The `uv_build` backend is pinned to the exact version of the pinned uv (0.13.10), so rebuilding the
  same commit gives the same wheel; a TestPyPI rerun had picked up 0.13.11 and `uv publish` refused the
  changed file.
- The conformance submodule is pinned to the `contract-v1.1.1` tag, which adds the trickled-headers
  and short-compressed-stream wire scenarios, a real-time ceiling for wire-only scenarios, the
  redirect-after-ambiguous-POST rule, the singular "1 attempt" and a cut-off-redirect scenario; the
  409 retry-budget scenario came with `contract-v1.0.1`. The expected Python results are now 277.
- The README, `llms.txt`, examples and agent notes now describe the implemented SDK, including the
  measured memory budget and release verification.

### Fixed

- Async retry sleeps now use `asyncio.sleep`, and retry state is per call, so concurrent calls on one
  client don't interfere and an enclosing asyncio timeout can cancel a retry sleep.
- `start_search` uses the 30 s default, polls are bounded by the remaining `wait_timeout` and
  `deadline`, malformed 2xx bodies raise `UnexpectedResponseError`, and caller idempotency keys
  accept the contract's full 1–255 visible-ASCII form.
- The independent review's release fixes: publish jobs check out the repo, verify the built version,
  use only the permissions they need, and keep release requirements out of the distributions.
- Webhook handler tests now receive production-shaped mock deliveries on loopback ports, including
  tampered, stale, empty, other-environment and over-limit bodies.
- Ambiguous POST retries now set the outcome-unknown state before retry exhaustion, so
  `max_retries=0` raises `SearchOutcomeUnknownError` when a search may have been created.
- A truncated or corrupt gzip response now raises the SDK's decoding error path rather than leaking
  `zlib.error`.
- The retry loop is now one shared engine instead of two hand-maintained copies: response-class
  classification, 429 budgeting, poll behaviour, jitter draw order and idempotency-conflict handling
  cannot drift between sync and async.
- A call that sees two 409 idempotency conflicts and then a connection reset now still retries the
  reset: 409 attempts have their own budget and no longer spend `max_retries`.
- Responses the HTTP stack decodes itself (`br`, `zstd`) are now read through that decoder instead of
  being handed to the JSON decoder as compressed bytes.
- The sandbox smoke job and the newest-runtime socket pass now use the Python their jobs
  installed; the smoke suite's `[timeout]` case waits past the sandbox's 120 s.
- Release signing no longer receives the removed `--repository`/`--environment` flags, the release
  verify job installs runtime dependencies before the memory probe, and API-break can read the
  built wheel. CI now runs only the in-process results pass on the floor runtime and merges the
  socket pass on the newest.
- The error classes carry `allow` and `field_errors` as real fields; the retry engine no longer
  passes an unused function; and the async flag lives in the search state rather than a dict.
- Fix-check follow-ups: gzip/br/zstd bodies decode through the HTTP stack, delete confirmation
  catches only SDK and decode errors, 409 conflicts stop selecting the conflict message unless
  the 409 budget ended the call, and the examples include `handle_errors`.
- The retry policy has table-driven tests, the cooldown probe proves `exclude-newer` rather than
  any failure, and the release workflow's verify jobs use the Python they install.
- Error state, webhook byte headers and request-ID suffixes now have CHANGELOG entries; the
  results merge no longer hides a skip in one pass behind a pass in the other.
- The memory budget reports the decode-only RSS delta (616 MiB on CPython 3.11) rather than a peak
  that included generating the body.
- The release workflow checks the signing requirements against hashes the build job outputs before the
  OIDC jobs use them, runs the TestPyPI install check in a job without `id-token` that installs the
  rehearsal wheel by hash and its dependencies from PyPI by hash, and adds a rehearsal verify job
  with the release verify's steps. The verify jobs run the packaging test, the sandbox smoke and
  the memory budget from one clean venv holding the built wheel (asserting that `alsoasked` comes
  from it) and keep the runtime requirements out of `dist/`. Guard tests cover these rules.
- The sandbox smoke suite asserts the plan's three requests for `[rate_limit]` instead of accepting two.
- The API-break check compares a release tag with the previous tag instead of with itself, loads the
  built wheel and the baseline through griffe's Python API, and exits 0 before 1.0.0, including when
  no earlier tag exists.
- The conformance results report the deadline scenarios from the sync client only, found by a
  `deadline` step argument, so the skips file is empty and no lane's pass is hidden by a merge. The
  merge is one function, a lane that disagrees with another is a failure, and the contract tag
  comes from the submodule rather than from three typed copies.
- The conformance runner reads each scenario's top-level `keys` (it read a field no scenario uses),
  falls back to real UUIDs when a scenario lists none, and fails a run whose SDK asks for more keys
  than the scenario lists; a self-test with an SDK that generates a key per attempt covers it.
- The error builders that two code paths each wrote are one: the outcome-unknown error, the wait-timeout
  error, the deleted-search message, the undecodable-body error and the request-ID sentence now live in
  `_failures.py`, `_messages.py` and `_flow.py`, shared by the engine, the transport and both clients.
  This fixes the request-ID sentence on a wait timeout (it was missing without IDs, and gave 1970 when
  only a Ray ID was known), on a deleted search (the search ID was missing from the request line) and on
  a non-JSON 200 from `get_search`; the "last attempt sent at" time is the last attempt's, not the first;
  `SearchOutcomeUnknownError` now wins over the redirect error when a 3xx follows an ambiguous POST;
  and one attempt reads "after 1 attempt".
- `brotli` is a locked default dependency group (left out of the free-threaded CI cells, where it has
  no wheel and re-enables the GIL), so the `br` conformance case runs instead of being reported not
  applicable.
- Response bodies are read raw and decoded by the SDK's own gzip (including concatenated members),
  deflate, brotli and zstd decoders, stacked encodings in reverse order. A body whose compressed
  stream ends early, such as deflate without its Adler-32 trailer (which the HTTP stack returned as
  a success) or brotli through the `brotli` package, is now a retryable connection error, and a
  content encoding no decoder handles raises `UnexpectedResponseError` naming it. Real-socket tests
  cut every encoding inside the stream with a matching Content-Length.
- A `start_search` 429 or backoff sleep is no longer cut at the 15 s 409 budget: only a 409's sleep
  answers to that budget. With the default retries the sandbox's `[rate_limit]` term now sends three
  requests, as the plan says; the second sleep was cut short and the call raised after two.
- The examples project no longer exempts Django from the 7-day cooldown: its floor is `>=6.1` and
  the lock holds Django 6.1.3 until 6.1.4 is past the cooldown on 2026-12-09.
- `request_timeout`, `wait_timeout` and `deadline` now bound the total time to the response headers.
  Before, a server that sent header bytes just inside the per-read limit kept a call alive for as
  long as it liked: a header every 0.5 s for 6 s took 6 s against `request_timeout=1`. The async
  client wraps each send in `asyncio.timeout`; the sync client the SDK creates caps every socket
  operation at the time left in the attempt, through a wrapper on httpcore2's network backend. A
  sync `http_client` you inject is never changed, so its `request_timeout` still limits each socket
  read; the README says so. Real-socket tests check the elapsed time.
- The README states the idempotency key's scope and its 24-hour window, and says that `wait_timeout`
  as well as `deadline` bounds a body read in total.
- The conformance runner checks `expect.realTime.max` and runs a scenario that has one on the SDK's own
  HTTP client. The memory budget on the 244 MB body that contract-v1.1.0 generates (it was 541 MB) is
  293 MiB of decode-only growth, 792 MiB peak, 1.5 s on CPython 3.11.
- The independent review's fixes. A response body that stalls is now bound by `deadline` and
  `wait_timeout` on the client the SDK creates and on the async client (an injected sync client
  limits each socket read, in the body as in the headers), so a sync call can't hang on a slow
  body. A 3xx whose body is cut
  off is an `UnexpectedResponseError` that is not retried, and `SearchOutcomeUnknownError` after an
  ambiguous POST. The package check runs with `--frozen` in the rehearsal, whose version rewrite broke
  `--locked`, and the runtime requirements exclude `brotli`. A Cloudflare 1015 message has one
  "Retry after" sentence, the cause of `SearchOutcomeUnknownError` ends with the request-ID sentence,
  the message leads with "To get it without paying twice" for a non-409 and "To get the search"
  for a 409, and the webhook `TypeError` names Django, Flask and Starlette. The error kept on
  `__cause__` no longer carries the request, so `X-Api-Key` can't be printed from it.
- The conformance runner checks the `Idempotency-Key` value of each exchange: equal to the scenario's
  key where one is listed, the same across a replay (`sameIdempotencyKeyAs`), different where
  `distinctIdempotencyKeys` says so, and sent once (`exactlyOnce`). Self-tests change the key on the
  second attempt and expect a failure. It also fails a message that says a sentence twice.
- `SAMPLE_WEBHOOK_BODY` is a recorded v1.1 body with positions from 1. `alsoasked.testing` no longer
  exposes `hashlib`, `hmac` or `Final`.
- Doc fixes: `iterate_searches` doesn't pace itself (the example sleeps for `retry_after`),
  `start_search` carries the "may have been created and charged" sentence, an injected sync client's
  exception names `deadline` and `wait_timeout`, `timeouts_and_cancellation` now times out and
  resends with its key, `verify_webhook` is a handler that rejects, ignores another environment and
  accepts, the Flask, FastAPI and Django handlers ignore a v1 body unless `is_our_search` says the app made the search,
  the examples no longer claim to pace or retry, the async class and `results_depth_first` carry their missing
  doc-comment text, and the README puts the proxy and injected-client material under "Network".
- Ruff's `RUF100` and `B023` apply to the tests, the API-break step gates CI, and the sdist check
  rejects hidden files and key files under `tests/` and `examples/`.
- The fix check's follow-ups: a 429 whose own message mentions retrying keeps the SDK's wait sentence
  (only Cloudflare's untyped 1015 message skips it); `start_search` sends a resend to `perform_search`
  again, as the error does; every request method says how long it can block; `verify_webhook` lists
  `ConfigurationError`; the in-process fault for a cut-off non-2xx body now breaks the stream after the
  headers, so a cut-off redirect is exercised in process; the two verify jobs keep the plan's 30-minute
  timeout; and the sanitised cause keeps its traceback.
- The contract tag comes from `tools/contract_tag.py`, which asks the remote when a shallow CI checkout of
  the submodule brought no tag; two CI runs failed with "No names found" for that reason. The runner
  also waits for a complete port file from the mock server, which a free-threaded cell once read empty.
