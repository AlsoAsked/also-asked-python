"""The version constant and the package metadata agree."""

import tomllib
from pathlib import Path

from alsoasked._version import __version__


def test_version_constant_matches_pyproject() -> None:
    root = Path(__file__).resolve().parents[1]
    data = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))
    assert data["project"]["version"] == __version__
