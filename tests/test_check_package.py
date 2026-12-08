"""The sdist allow-list lets the source tree in and keeps local and secret files out."""

from __future__ import annotations

import io
import tarfile
from typing import TYPE_CHECKING

import check_package

if TYPE_CHECKING:
    from pathlib import Path


def sdist(tmp_path: Path, *names: str) -> Path:
    path = tmp_path / "alsoasked-1.0.0.tar.gz"
    with tarfile.open(path, "w:gz") as archive:
        for name in names:
            info = tarfile.TarInfo(f"alsoasked-1.0.0/{name}")
            info.size = 1
            archive.addfile(info, io.BytesIO(b"x"))
    return path


def test_source_tests_and_examples_pass(tmp_path: Path) -> None:
    path = sdist(tmp_path, "src/alsoasked/__init__.py", "tests/test_x.py", "examples/core/q.py")
    assert check_package.check_sdist(path) == []


def test_hidden_and_key_files_under_an_allowed_prefix_fail(tmp_path: Path) -> None:
    path = sdist(tmp_path, "tests/.env", "examples/deploy.pem", "tests/.local/notes.py")
    problems = check_package.check_sdist(path)
    assert len(problems) == 3
