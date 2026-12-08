# snippet:start queue_job op.performSearch helper.newIdempotencyKey
"""A Celery task that keeps the idempotency key with the job, so a redelivery is safe."""

from alsoasked import AlsoAskedClient
from celery import Celery  # pyright: ignore[reportMissingTypeStubs]

app = Celery("searches", broker="redis://localhost:6379/0")


def run_search(terms: list[str], idempotency_key: str) -> str:
    """Run a stored search; a redelivered task passes the same key, so it can't charge twice."""
    with AlsoAskedClient.from_env(max_retries=0) as client:
        search = client.perform_search(terms, idempotency_key=idempotency_key)
        return f"{search.id}: {search.status}"


# Celery's decorator and Task attributes are untyped (CONTRACT.md, job libraries).
run_search_task = app.task(name="run_search")(run_search)  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType]


def enqueue(terms: list[str]) -> None:
    """Create the key before queueing, then store it with the job."""
    with AlsoAskedClient.from_env() as client:
        key = client.new_idempotency_key()
    run_search_task.apply_async(args=[terms, key])  # pyright: ignore[reportUnknownMemberType, reportCallIssue]


if __name__ == "__main__":
    # The example scenario answers this one direct call.
    with AlsoAskedClient.from_env() as client:
        key = client.new_idempotency_key()
    print(run_search(["When to plant out broad beans?"], key))  # pyright: ignore[reportCallIssue]
# snippet:end
