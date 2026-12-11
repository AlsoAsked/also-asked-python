# Examples

Each file is one complete program, handler or test with one snippet region. The conformance repo's
snippet script copies those regions into `README.md`, and CI checks that they match.
The examples are their own uv project (`pyproject.toml` and `uv.lock` here), with the SDK as a path
dependency, so Django and the other framework dependencies never enter the SDK's own lockfile. They
run on one Python, the newest (`.python-version`).

| Group | Examples |
|---|---|
| Core operations | `core/quickstart.py`, `get_account.py`, `perform_search.py`, `search_options.py`, `start_and_wait.py`, `get_search.py`, `delete_search.py`, `list_searches.py`, `iterate_searches.py`, `verify_webhook.py`, `sign_webhook.py`, `idempotency_key.py`, `custom_http_client.py`, `configuration.py` |
| Error handling | `core/handle_errors.py`, `catch_errors.py`, `safe_resend.py`, `retry_loop.py`, `rate_limits.py`, `timeouts_and_cancellation.py`, `wait_timeout.py` |
| Workloads | `core/bulk_search.py`, `jobs/celery_job.py`, `serverless/lambda_handler.py`, `testing_example.py` |
| Webhook handlers | `webhooks/django/`, `webhooks/flask/`, `webhooks/fastapi/`, each with a handler test |

Run them against the conformance mock with `mise run examples:run`; run the handler tests with
`mise run examples:test`; type-check with `mise run examples-lint`.
