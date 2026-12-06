import pytest


@pytest.fixture
def anyio_backend() -> str:
    """Run anyio-marked tests on asyncio only: the async client supports asyncio only in v1."""
    return "asyncio"
