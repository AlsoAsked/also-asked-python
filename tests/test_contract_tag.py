"""The contract tag is found even when a shallow submodule checkout didn't fetch it."""

from __future__ import annotations

import shutil
import subprocess
from typing import TYPE_CHECKING

import contract_tag
import pytest

if TYPE_CHECKING:
    from pathlib import Path

GIT = shutil.which("git")


def run(cwd: Path, *args: str) -> None:
    if GIT is None:
        pytest.skip("git is required for the contract tag tests")
    _ = subprocess.run([GIT, "-c", "protocol.file.allow=always", *args], cwd=cwd, check=True)


@pytest.fixture
def shallow_clone(tmp_path: Path) -> Path:
    origin = tmp_path / "origin"
    origin.mkdir()
    run(origin, "init", "-q", "-b", "main")
    run(
        origin,
        "-c",
        "user.name=t",
        "-c",
        "user.email=t@example.com",
        "commit",
        "-q",
        "--allow-empty",
        "-m",
        "c",
    )
    run(
        origin,
        "-c",
        "user.name=t",
        "-c",
        "user.email=t@example.com",
        "tag",
        "-a",
        "contract-v9.9.9",
        "-m",
        "t",
    )
    clone = tmp_path / "clone"
    run(tmp_path, "clone", "-q", "--no-tags", "--depth=1", f"file://{origin}", str(clone))
    return clone


def test_a_tag_the_shallow_clone_lacks_is_read_from_the_remote(
    shallow_clone: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(contract_tag, "CONFORMANCE", shallow_clone)
    assert contract_tag.contract_tag() == "contract-v9.9.9"


def test_a_commit_without_a_tag_raises(
    shallow_clone: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    origin = shallow_clone.parent / "origin"
    run(origin, "tag", "-d", "contract-v9.9.9")
    monkeypatch.setattr(contract_tag, "CONFORMANCE", shallow_clone)
    with pytest.raises(LookupError):
        _ = contract_tag.contract_tag()
