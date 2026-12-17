"""The API-break report's baseline choice and exit codes, against throwaway tagged repos."""

from __future__ import annotations

import subprocess
import zipfile
from typing import TYPE_CHECKING

import api_break
import pytest
from api_break import check

if TYPE_CHECKING:
    from pathlib import Path


def git(repo: Path, *args: str) -> str:
    command = ["git", "-c", "user.name=t", "-c", "user.email=t@example.test"]
    completed = subprocess.run(
        [*command, "-c", "commit.gpgsign=false", *args],
        cwd=repo,
        check=True,
        capture_output=True,
        text=True,
    )
    return completed.stdout


def commit(repo: Path, version: str, signature: str, tag: str | None = None) -> None:
    package = repo / "src" / "alsoasked"
    package.mkdir(parents=True, exist_ok=True)
    _ = (package / "__init__.py").write_text(f"def f({signature}) -> None: ...\n", encoding="utf-8")
    _ = (package / "_version.py").write_text(f'__version__ = "{version}"\n', encoding="utf-8")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", f"release {version}")
    if tag is not None:
        git(repo, "tag", tag)


def rewrite(repo: Path, *, version: str, signature: str) -> str:
    git(repo, "checkout", "-q", "--orphan", "rewritten")
    git(repo, "rm", "-rf", "-q", ".")
    commit(repo, version, signature)
    return git(repo, "rev-parse", "HEAD").strip()


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    git(tmp_path, "init", "-q")
    return tmp_path


def test_first_tag_has_no_baseline(repo: Path, capsys: pytest.CaptureFixture[str]) -> None:
    commit(repo, "0.1.0", "a: int", "v0.1.0")
    assert check(repo, None) == 0
    assert "no earlier v* tag" in capsys.readouterr().out


def test_a_shallow_clone_without_tags_fails_instead_of_passing(
    repo: Path, tmp_path_factory: pytest.TempPathFactory
) -> None:
    commit(repo, "0.1.0", "a: int", "v0.1.0")
    commit(repo, "0.2.0", "a: int", "v0.2.0")
    clone = tmp_path_factory.mktemp("shallow")
    git(clone, "clone", "-q", "--depth", "1", "--no-tags", repo.as_uri(), ".")
    assert check(clone, None) == 1


def test_tagged_head_is_compared_with_the_previous_tag(
    repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    commit(repo, "0.1.0", "a: int", "v0.1.0")
    commit(repo, "0.2.0", "a: int, b: int", "v0.2.0")
    assert check(repo, None) == 0
    output = capsys.readouterr().out
    assert "baseline v0.1.0" in output
    assert "1 breaking change(s)" in output


def test_a_stable_release_fails_on_a_breaking_change(repo: Path) -> None:
    commit(repo, "1.0.0", "a: int", "v1.0.0")
    commit(repo, "1.1.0", "a: int, b: int", "v1.1.0")
    assert check(repo, None) == 1


def test_a_major_release_may_break_the_previous_release(
    repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    commit(repo, "1.0.1", "a: int", "v1.0.1")
    commit(repo, "2.0.0", "a: int, b: int", "v2.0.0")
    assert check(repo, None) == 0
    output = capsys.readouterr().out
    assert "baseline v1.0.1" in output
    assert "1 breaking change(s) since v1.0.1" in output


def test_a_beta_reports_breaking_changes_without_failing(repo: Path) -> None:
    commit(repo, "1.0.0", "a: int", "v1.0.0")
    commit(repo, "1.1.0b1", "a: int, b: int", "v1.1.0-beta.1")
    assert check(repo, None) == 0


def test_an_unreachable_tag_maps_to_its_rewritten_commit(
    repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    commit(repo, "0.1.0", "a: int", "v0.1.0")
    baseline = rewrite(repo, version="0.2.0", signature="a: int")
    commit(repo, "0.3.0", "a: int, b: int")
    monkeypatch.setattr(api_break, "REWRITTEN_TAGS", {"v0.1.0": baseline})
    assert check(repo, None) == 0
    output = capsys.readouterr().out
    assert f"baseline {baseline}" in output
    assert "1 breaking change(s)" in output


def test_an_unmapped_unreachable_tag_falls_back_to_the_tag_ref(
    repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    commit(repo, "0.1.0", "a: int", "v0.1.0")
    rewrite(repo, version="0.2.0", signature="a: int")
    commit(repo, "0.3.0", "a: int, b: int")
    monkeypatch.setattr(api_break, "REWRITTEN_TAGS", {})
    assert check(repo, None) == 0
    assert "baseline v0.1.0" in capsys.readouterr().out


def test_an_unreachable_baseline_skips_a_tag_on_head(
    repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    commit(repo, "0.1.0", "a: int", "v0.1.0")
    rewrite(repo, version="0.2.0", signature="a: int, b: int")
    git(repo, "tag", "v0.2.0")
    monkeypatch.setattr(api_break, "REWRITTEN_TAGS", {})
    assert check(repo, None) == 0
    output = capsys.readouterr().out
    assert "baseline v0.1.0" in output
    assert "since v0.2.0" not in output


def test_the_built_wheel_is_loaded_without_git(
    repo: Path, tmp_path_factory: pytest.TempPathFactory
) -> None:
    commit(repo, "0.1.0", "a: int", "v0.1.0")
    commit(repo, "0.2.0", "a: int, b: int", "v0.2.0")
    wheel = tmp_path_factory.mktemp("wheel") / "alsoasked-0.2.0-py3-none-any.whl"
    with zipfile.ZipFile(wheel, "w") as archive:
        for name in ("__init__.py", "_version.py"):
            archive.write(repo / "src" / "alsoasked" / name, f"alsoasked/{name}")
    assert check(repo, wheel) == 0
