# Changelog

All notable changes to this project that its users need to know about are documented in this file. The format is based
on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and this project follows
[Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Changed

- The `wait_timeout` example keeps the search `wait_for_search` returns: with `wait_timeout=0` it reads the search
  once, so a complete search prints its status instead of the one `start_search` returned.
- The `perform_search` and `start_search` doc comments say the server refuses identical terms with a
  `ValidationError`, and merges only terms that become equal after its trimming. They said it merged terms that were
  equal after trimming.
- The examples handle what a real program meets. The bulk search waits the default 20 minutes for each batch, keeps a
  batch that is still running and moves on, and sends a batch with an unknown outcome once more with the same key. The
  Lambda handler takes the caller's `Idempotency-Key` header, returns the key, and answers an unknown outcome with
  `503` so the caller sends the same request again. `perform_search` no longer makes a key inline, which protected
  nothing, and the Celery job has no type-checker comments.

### Fixed

- An empty `X-Request-Id` or `CF-Ray` header now counts as missing like a joined one, so `request_id` and `ray_id`
  are `None` instead of `""`.
- A JSON body whose `status` is `true` or `false` is no longer mistaken for Cloudflare's integer status: it keeps the
  body's own message and the 429 wait sentence. A body `ray_id` that is empty, comma-joined or not a string counts as
  missing, and a 2xx body's `ray_id` is ignored; a Cloudflare `error_code` that isn't a non-empty string or an integer
  renders as `unknown`.
- `SearchDeletedError`, a wait timeout in a poll gap, and every error that parses an HTTP-date `Retry-After` now
  report the wait from the response's arrival time, and deleted and gap-timeout errors carry the last response's
  value instead of losing it.
- A 409 conflict sleep that returns late past the 409 budget, `wait_timeout` or `deadline` now raises
  `SearchOutcomeUnknownError` with the conflict message and sends no extra attempt. A status code of `600` or above
  is no longer treated as a retryable 5xx.
- The conflict message of `SearchOutcomeUnknownError` is used whenever the last response was the typed
  `idempotency_key_in_progress` 409, including when a retry after it got no response; a later response that isn't
  that typed 409 uses the generic message.
- Every error `perform_search` raises once its search exists (a poll failed after the POST's 2xx, so the error has
  `search_id`) has `retryable` `False`, whatever its class, because calling `perform_search` again makes a new key and
  creates and charges a second search. Its message now says so after the class's own message and before the
  request-ID sentence: `Search <id> was created. To keep waiting for it, call wait_for_search("<id>"); don't perform
  it again.` The class, `type` and `status_code` are unchanged. `wait_for_search` and every other call keep the
  class's own `retryable`. A poll's response that doesn't decode now carries `search_id` too, in both calls. A typed
  `not_found` (`NotFoundError`) has no such sentence, since the search is gone and waiting for it would 404 again.
- A call whose `deadline` had passed before its first attempt (`deadline=0`) sends nothing and raises
  `APITimeoutError` with `attempts` 0, and its message ends with "No request was sent, GET /account." (the method and
  path of the request it would have sent). The message said when the last attempt was sent, although there was none.
- `wait_for_search` whose `deadline` had passed before its first attempt sends no request and raises
  `SearchWaitTimeoutError` with its `search_id`, none of the optional response fields, and a message ending with
  `No request was sent, GET /search/{search_id}.`
- A poll's 429 without a `Retry-After` now waits longer each time: about 1, 2, 4 and then 8 seconds, each with
  jitter, counting the 429s that poll has had in a row. It waited about a second every time, so a poll that kept
  getting 429s was retried about 1,600 times in the 20-minute wait. A 429 with a `Retry-After` is unchanged, and a
  poll's 429s still don't count against `max_retries`.
- `start_search` no longer stops a retry at 20 minutes: its 429 and 409 retries are bounded by `max_retry_wait`, the 409
  budget and `max_retries`, never by the default `wait_timeout`.
- A v1 webhook body of a successful search keeps every query, as the API sends them: a query with results has the
  status `success`, and one without has the status `""` and no results, because v1 can't tell `error` from
  `no_results`. Such a search used to arrive as `success` with no queries when any term failed or had no results.
  Top-level copies of nested results are removed one for one, so a result whose content equals one nested under
  another result now stays.
- `verify_webhook` treats a signature or timestamp header that is empty after trimming as missing (`missing_header`),
  and refuses a signing key whose first or last character is a space, a control character or outside printable ASCII
  with `ConfigurationError`. A key with a leading byte order mark or a trailing U+001C used to pass.
- Every 429 is a `RateLimitError`, retryable, whatever its body says: a 429 typed `not_found` or with an unknown type
  was a `NotFoundError` or an `APIError` that said it wasn't retryable although the client retried it. Its `type`
  keeps the body's own.
- After `close()` every call raises `ConfigurationError`, saying the client is closed, before sending anything. A
  client with an injected `http_client` used to keep sending, and one whose HTTP client was closed raised
  `RuntimeError`.
- `base_url` and `ALSOASKED_BASE_URL` are refused with `ConfigurationError` when they have whitespace at either end,
  which used to be trimmed, or a path whose last segment is `v1`: the API serves v1 there, which this SDK doesn't
  support, and the message says to use `/v1.1`. Plain `http` is allowed only to `localhost`, a four-part `127.x.y.z`
  or `[::1]`, as written, so `http://127.1` and `http://[::ffff:127.0.0.1]` are refused.
- A `base_url` or `ALSOASKED_BASE_URL` with an empty port, such as `https://api.example.test:/v1.1`, is refused with
  `ConfigurationError`. It was read as the scheme's default port.
- An infinite `wait_timeout` or `deadline` is an `InvalidArgumentError`, as NaN already was.
- A timestamp decodes only from an RFC 3339 date-time with `Z` or an offset, converted to UTC, its fraction truncated.
  A value without a zone, a date alone or another format decodes as missing (the Unix epoch, or `None` where the field
  is optional). It used to be read as UTC.
- `meta.replayed` is `True` when `Idempotent-Replayed`, trimmed of spaces and tabs, is `true` in any case, so `True`
  and `TRUE` count.
- `Retry-After` is parsed without overflow and every delay is clamped to 31536000 seconds (365 days), as used and as
  `retry_after`: a value too long to convert used to be ignored, so the client backed off and retried, and a date
  years ahead was reported as it was. A date whose weekday isn't its date's, or whose date doesn't exist, is unusable.
  A `Date` header that isn't a valid HTTP date now counts as absent, so the local clock measures a `Retry-After` date;
  it used to make the `Retry-After` unusable.
- A response header that occurs more than once counts as missing, and so does an `X-Request-Id` or `CF-Ray` that
  holds a comma. The first value was used.
- An untyped 403 without a `Content-Type` says `(403, no content type)` in its message, not `(403, None)`.
- The first `GET` of `wait_for_search` isn't cut by `wait_timeout`: its time to the response headers is the request
  timeout (30 seconds by default) and the `deadline`, and `wait_timeout` doesn't cut its body, so a short
  `wait_timeout` still reads the search once. Every later attempt answers to `wait_timeout` as before.
- A `SearchOutcomeUnknownError` raised when the `deadline`, the `wait_timeout` or the 409 budget ends the call has the
  last attempt's error as its `__cause__`: the 429's `RateLimitError`, the 500's `ServerError` or the reset's
  `APIConnectionError`. It had none.
- `wait_for_search` with a `wait_timeout` of 0 now sends one `GET` and returns the search if it is complete, or raises
  `SearchWaitTimeoutError` with the last search. It used to raise without asking.
- An attempt that ends the call, such as the last 429 or 5xx once `max_retries` is spent, no longer draws a jitter
  value it never sleeps. The next sleep of a later call now gets that draw.
- A call whose `wait_timeout` or `deadline` has passed by the time the next attempt would start, because a 429 sleep
  returned late, now raises that 429's `RateLimitError` instead of an `APITimeoutError`.
- A webhook body whose `event_id` is not a JSON string is now a `WebhookMalformedBodyError`, not an event without an
  event ID. A signature or timestamp header that joins several values with a comma, as Fetch's `Headers` does for a
  repeated header, uses its first element, as a list-valued header already did.
- The `GET` that confirms a `delete_search` after a retried `404 not_found` is now retried like any other `GET`, with
  its own `max_retries` budget, instead of being sent once. A `5xx` or a lost connection on it no longer turns a
  deleted search into a `NotFoundError`.
- An `UnknownEndpointError` no longer adds its own sentence about including the API version in the base URL: the API's
  own message already says so, and it appeared twice.
- A `request_timeout` of zero, below zero or not finite is a `ConfigurationError` when the client is built. The client
  accepted `0`, which no attempt could finish within.
- After a lost `POST /search`, a typed error body proves that no search exists only on the status that carries it: 400
  `invalid_body`, 402 `insufficient_credits` and 422. `start_search` and `perform_search` used to raise the typed class
  for `invalid_body` on a 503 or `insufficient_credits` on a 404 too, which invited a resend under a new key while the
  first search might exist. They now raise `SearchOutcomeUnknownError`.
- An `X-RateLimit-Limit`, `X-RateLimit-Remaining` or `X-AlsoAsked-Credits` header above 9007199254740991 (2^53 - 1), or
  an `X-RateLimit-Reset` above 253402300799 (9999-12-31T23:59:59Z), now counts as missing like any other unusable
  value: `rate_limit` or `credits` is `None` instead of an out-of-range number. A negative `X-AlsoAsked-Credits` is
  missing too.
- An error for a call whose last attempt got no response now carries the `ray_id`, `credits`, `rate_limit` and
  `retry_after` of the request's last response, as the contract says, instead of `None`: an `APITimeoutError` or
  `APIConnectionError` after a `500` or a `429`, a `SearchOutcomeUnknownError` after a `500` then a lost response, and
  the timeout of a deadline or a wait that ends after an answered attempt. They come from that one response, so a
  field it lacks stays `None` even when an earlier response had it. The `APIConnectionError` or `APITimeoutError` an
  outcome-unknown error carries as its `__cause__` carries them too.
- A `SearchWaitTimeoutError` raised during a poll now carries that poll's metadata: none when no attempt of the poll
  got a response, instead of the previous poll's, whose request ID wasn't among the error's `request_ids`.
- `meta.replayed` is `True` only for the response of `POST /search`. `get_account`, `list_searches`, `get_search`,
  `delete_search` and `wait_for_search` report `False`, and `perform_search` carries the POST's value through its
  polls; an `Idempotent-Replayed` header on a `GET` or `DELETE` used to set it.
- A response body that isn't usable JSON is an SDK error instead of a raw Python exception: an integer too long to
  convert, an array or object nested too deeply, or the non-standard `NaN`, `Infinity` and `-Infinity` make a 2xx an
  `UnexpectedResponseError`, an error response an untyped `APIError`, and a webhook a `WebhookMalformedBodyError`.
  They raised `ValueError` or `RecursionError`. A coordinate too large for a float, or one that isn't finite, decodes
  as missing instead of raising `OverflowError`.
- A timestamp whose offset has more than 23 hours or 59 minutes decodes as missing: `+05:60` was read as `+06:00`. One
  that converts to a UTC time before year 1 or after year 9999 decodes as missing instead of raising `OverflowError`.
- An `UnexpectedResponseError` for a 2xx body that doesn't decode carries the response's `retry_after`, and one from a
  poll of `perform_search` carries the `idempotency_key`.
- The Ray ID of a Cloudflare JSON body (`ray_id`) is used by every error a response ends in: a 3xx, a 2xx that doesn't
  decode, a `SearchOutcomeUnknownError`, and a timeout or connection error after it. It is in `ray_ids` after the Ray
  IDs of the earlier attempts, and `ray_id` and `ray_ids` agree; a body's Ray ID used to be left out when an earlier
  attempt's header had one, and missing from `ray_id` while present in `ray_ids`.
- A 2xx whose `Content-Encoding` the SDK can't decode is an `UnexpectedResponseError` with an `http_client` whose
  transport has already read the body (`httpx2.MockTransport`, say), as with a real one. It used to succeed.
- `coordinates` that isn't a `Coordinates` (a dict, say) is an `InvalidArgumentError`, and a webhook signing key that
  isn't a string is a `ConfigurationError`; both raised `AttributeError` or `TypeError`. A webhook header whose value
  is neither text, bytes nor a list counts as missing.
- A successful response's JSON is parsed once instead of twice, so a large search decodes faster.

## [1.0.1] - 2026-12-12

### Fixed

- A response compressed with zstd decodes on Python 3.11 to 3.13 when the `backports.zstd` package is installed, for
  example through `httpx2[zstd]`. httpx2 asks for zstd when that package imports, but the SDK decoded zstd only with
  `compression.zstd` (Python 3.14 or later) or `zstandard`, so the response raised `UnexpectedResponseError`.

## [1.0.0] - 2026-12-11

### Changed

- A 409 on `POST /search` is retried as an idempotency conflict only when it is the API's typed
  `idempotency_key_in_progress` response. Any other 409 (a proxy's HTML, JSON without that `status`) raises
  `APIError` at once, or `SearchOutcomeUnknownError` with the generic message after a lost response.
- Call arguments are checked before anything is sent. `terms` with a lone surrogate, a `language`, `region`, `fresh`
  or `notify_webhooks` of the wrong type, a `wait_timeout` or `deadline` that isn't a number of seconds (or is NaN
  or negative), and a `search_id` or `idempotency_key` that isn't text raise `InvalidArgumentError`.
- Constructor options are type-checked (`max_retries=2.5`, a string `max_retries` or a bytes key raise
  `ConfigurationError`). A `base_url` with a query, fragment, credentials, whitespace or empty path segments is
  rejected, and so is an API key or `user_agent_suffix` with non-ASCII characters.
- `httpcore2`, which the SDK imports, is now a declared dependency.

### Fixed

- A poll failure after a `perform_search` whose first POST attempt was ambiguous and whose retry succeeded now raises
  the poll's own error, or `SearchWaitTimeoutError`, instead of `SearchOutcomeUnknownError`.
- `SearchWaitTimeoutError` raised in the first poll gap and `APITimeoutError` raised when the deadline cuts a 5xx
  backoff now carry the last response's `ray_id`, `credits` and `rate_limit`; the second no longer says no response
  arrived.
- `SearchOutcomeUnknownError.__cause__` of a timed-out POST is an `APITimeoutError`.
- Failures that happen before anything is sent (a closed HTTP client, coordinates that aren't plain numbers) are
  raised at once instead of being retried and reported as network failures. A closed client raises `RuntimeError`.
- A non-ASCII API key can no longer appear in a later error's `__cause__`.
- An out-of-range `X-RateLimit-Reset` or a very long numeric `Retry-After` or `X-AlsoAsked-Credits` reads as absent
  instead of raising `ValueError` or `OverflowError`.
- The request-ID sentence of a `list_searches` error names `GET /search` without the query string.
- A wire `depth` of `false` decodes to `None`, not `0`.
- A response with a `Content-Encoding` no decoder handles is an `UnexpectedResponseError` naming the encoding, and
  an error status with one is an `APIError` that names it.
- A redirect without a `Location` header says so.

## [1.0.0-beta.1] - 2026-12-08

The first beta of the Python SDK, built against the AlsoAsked API v1.1 and `contract-v1.1.1`. It claims the
`alsoasked` name on PyPI; until 1.0.0 it is the default install.
