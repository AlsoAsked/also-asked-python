"""The wheel and sdist allow-lists let the package in and keep local and secret files out."""

from __future__ import annotations

import io
import tarfile
import zipfile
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


def wheel(tmp_path: Path, *names: str) -> Path:
    path = tmp_path / "alsoasked-1.0.0-py3-none-any.whl"
    with zipfile.ZipFile(path, "w") as archive:
        for name in names:
            archive.writestr(name, b"x")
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


def test_a_valid_wheel_with_package_and_dist_info_passes(tmp_path: Path) -> None:
    path = wheel(
        tmp_path,
        "alsoasked/__init__.py",
        "alsoasked/py.typed",
        "alsoasked-1.0.0.dist-info/METADATA",
    )
    assert check_package.check_wheel(path) == []


def test_a_wheel_without_the_package_fails(tmp_path: Path) -> None:
    path = wheel(tmp_path, "alsoasked-1.0.0.dist-info/METADATA")
    problems = check_package.check_wheel(path)
    assert any("holds no alsoasked package" in problem for problem in problems)


def test_a_wheel_with_an_extra_top_level_file_or_foreign_dist_info_fails(tmp_path: Path) -> None:
    path = wheel(
        tmp_path,
        "alsoasked/__init__.py",
        "README.md",
        "evil-1.0.dist-info/METADATA",
    )
    problems = check_package.check_wheel(path)
    assert len(problems) == 2
    assert any("README.md" in problem for problem in problems)
    assert any("evil-1.0.dist-info" in problem for problem in problems)


def test_a_wheel_with_forbidden_hidden_or_secret_paths_fails(tmp_path: Path) -> None:
    path = wheel(
        tmp_path,
        "alsoasked/__init__.py",
        "conformance/data.json",
        ".venv/lib/python3.11/site-packages/x.py",
        "alsoasked/__pycache__/x.pyc",
        "alsoasked/.env",
        "alsoasked/key.pem",
    )
    problems = check_package.check_wheel(path)
    assert len(problems) == 5
    assert any("forbidden" in problem for problem in problems)
    assert sum("local or secret file" in problem for problem in problems) == 2


def test_an_sdist_with_a_link_or_absolute_path_fails(tmp_path: Path) -> None:
    path = tmp_path / "alsoasked-1.0.0.tar.gz"
    with tarfile.open(path, "w:gz") as archive:
        link = tarfile.TarInfo("alsoasked-1.0.0/src/alsoasked/link")
        link.type = tarfile.SYMTYPE
        link.linkname = "/etc/passwd"
        archive.addfile(link)
        absolute = tarfile.TarInfo("/etc/passwd")
        absolute.size = 1
        archive.addfile(absolute, io.BytesIO(b"x"))
    problems = check_package.check_sdist(path)
    assert any("is a link" in problem for problem in problems)
    assert any("is an unsafe path" in problem for problem in problems)
