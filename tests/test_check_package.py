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


def test_source_and_tests_pass_and_examples_and_the_skips_file_fail(tmp_path: Path) -> None:
    path = sdist(tmp_path, "src/alsoasked/__init__.py", "tests/test_x.py")
    assert check_package.check_sdist(path) == []
    shipped = sdist(tmp_path, "examples/core/q.py", "conformance-skips.json")
    assert len(check_package.check_sdist(shipped)) == 2


def test_hidden_and_key_files_under_an_allowed_prefix_fail(tmp_path: Path) -> None:
    path = sdist(tmp_path, "tests/.env", "tests/deploy.pem", "tests/.local/notes.py")
    problems = check_package.check_sdist(path)
    assert len(problems) == 3
