# Examples

Each file is one complete program or handler with one snippet region, which the conformance repo's snippet script
copies into the SDK's README. The examples are their own uv project (`pyproject.toml` and `uv.lock` here), with the
SDK as a path dependency, so Django and the other framework dependencies never enter the SDK's own lockfile. They
run on one Python, the newest (`.python-version`).

| Example | Shows |
|---|---|
| `core/quickstart.py` | The README quick start: perform a search, then print each query's questions or status, and the credits left. |
| `core/handle_errors.py` | One `except` per error class a call can raise, then a default arm, printing the request ID, Ray ID and `retryable`. |
| `webhooks/django/views.py` | The README webhook handler for Django, with `settings.py` raising `DATA_UPLOAD_MAX_MEMORY_SIZE`. |

At the stub step they only type-check: `mise run examples-lint`. The rest of the example set of plan section 2.17
follows with the pilot.
