"""Static checks that mypy must reject; pytest never runs this module.

Each rejected line carries a mypy ignore comment. mypy's ``warn_unused_ignores`` (part of
``strict``) fails the type check if a line stops being an error, so the rejections are tested by
the type check.
"""

from alsoasked import AlsoAskedClient, AsyncAlsoAskedClient


def terms_reject_sets(client: AlsoAskedClient) -> None:
    """A set of terms is a type error, because its order changes between processes."""
    _ = client.perform_search({"coffee", "tea"})  # type: ignore[arg-type]
    _ = client.start_search(frozenset({"coffee"}))  # type: ignore[arg-type]
    _ = client.perform_search(["coffee", "tea"])
    _ = client.perform_search(("coffee",))
    _ = client.perform_search("coffee")


def options_are_keyword_only(client: AlsoAskedClient) -> None:
    """Options can't be passed by position."""
    client.perform_search("coffee", "en")  # type: ignore[call-arg]


async def async_client_has_no_deadline(client: AsyncAlsoAskedClient) -> None:
    """The asyncio client uses asyncio timeouts, not a deadline option."""
    await client.get_account(deadline=5.0)  # type: ignore[call-arg]
