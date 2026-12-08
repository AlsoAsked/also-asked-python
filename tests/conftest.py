import sys
from pathlib import Path

import pytest

# The release and conformance tools are scripts; their tests import them by name.
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))


@pytest.fixture
def anyio_backend() -> str:
    """Run anyio-marked tests on asyncio only: the async client supports asyncio only in v1."""
    return "asyncio"
