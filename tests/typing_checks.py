"""Static checks that mypy and basedpyright must reject; pytest never runs this module.

Each rejected line carries an ignore comment for both checkers. mypy's ``warn_unused_ignores``
(part of ``strict``) and basedpyright's ``reportUnnecessaryTypeIgnoreComment`` (on in ``all``) fail
the type check if a line stops being an error, so the rejections are tested by the type check.
"""

from alsoasked import AlsoAskedClient, AsyncAlsoAskedClient


def terms_reject_sets(client: AlsoAskedClient) -> None:
    """A set of terms is a type error, because its order changes between processes (plan 2.3)."""
    _ = client.perform_search({"coffee", "tea"})  # type: ignore[arg-type]  # pyright: ignore[reportArgumentType]
    _ = client.start_search(frozenset({"coffee"}))  # type: ignore[arg-type]  # pyright: ignore[reportArgumentType]
    _ = client.perform_search(["coffee", "tea"])
    _ = client.perform_search(("coffee",))
    _ = client.perform_search("coffee")


def options_are_keyword_only(client: AlsoAskedClient) -> None:
    """Options can't be passed by position."""
    client.perform_search("coffee", "en")  # type: ignore[call-arg]  # pyright: ignore[reportCallIssue]


async def async_client_has_no_deadline(client: AsyncAlsoAskedClient) -> None:
    """The asyncio client uses asyncio timeouts, not a deadline option (plan 2.6)."""
    await client.get_account(deadline=5.0)  # type: ignore[call-arg]  # pyright: ignore[reportCallIssue]
