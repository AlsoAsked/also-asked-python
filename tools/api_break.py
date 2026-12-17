# ruff: noqa: S603, S607
"""Report public API changes against the previous tag with griffe.

The script prints the report and exits 1 on a breaking change in a stable release that doesn't
raise the major version. The baseline is the latest v* tag before the checked commit, so a release
tag is never compared with itself. When the tags point at pre-rewrite history, known release tags
are mapped to their rewritten commits.

Usage:
    uv run --locked python tools/api_break.py [--wheel dist/alsoasked-X-py3-none-any.whl]
"""

import argparse
import re
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

import griffe
from packaging.version import InvalidVersion, Version

ROOT = Path(__file__).resolve().parent.parent
FIRST_STABLE = Version("1.0.0")
REWRITTEN_TAGS: dict[str, str] = {
    "v1.0.1": "ac0dd4d58bbe4b323877ab3d3b773d34697e84a4",
    "v1.0.0": "d3bfbd8af837c683a59ddc2592c248292c386032",
    "v1.0.0-beta.1": "4450de942eda9e4d7ef4a3d106042ec96f6d1ee6",
}


def _git(repo: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["git", *args], cwd=repo, capture_output=True, text=True, check=False)


def _commit_of(repo: Path, ref: str) -> str | None:
    found = _git(repo, "rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}")
    return found.stdout.strip() if found.returncode == 0 else None


def _version_tag(tag: str) -> Version | None:
    try:
        return Version(tag.removeprefix("v"))
    except InvalidVersion:
        return None


def _latest_version_tag(repo: Path, head: str) -> str | None:
    listed = _git(repo, "tag", "--list", "v*")
    if listed.returncode != 0:
        return None
    candidates: list[tuple[Version, str]] = []
    for tag in listed.stdout.splitlines():
        version = _version_tag(tag)
        if version is None:
            continue
        commit = _commit_of(repo, tag)
        if commit is None or commit == head:
            continue
        candidates.append((version, tag))
    return max(candidates)[1] if candidates else None


def baseline_ref(repo: Path) -> str | None:
    """Return the baseline ref before the checked-out commit, or None when there isn't one."""
    exact = _git(repo, "describe", "--tags", "--exact-match", "--match", "v*", "HEAD")
    start = "HEAD^" if exact.returncode == 0 else "HEAD"
    found = _git(repo, "describe", "--tags", "--abbrev=0", "--match", "v*", start)
    if found.returncode == 0:
        return found.stdout.strip()
    head = _commit_of(repo, "HEAD")
    if head is None:
        return None
    tag = _latest_version_tag(repo, head)
    if tag is None:
        return None
    mapped = REWRITTEN_TAGS.get(tag)
    if mapped is not None:
        commit = _commit_of(repo, mapped)
        if commit is not None:
            return commit
    return tag if _commit_of(repo, tag) is not None else None


def _version_of(package_dir: Path) -> Version:
    text = (package_dir / "_version.py").read_text(encoding="utf-8")
    match = re.search(r'^__version__ = "([^"]+)"', text, re.MULTILINE)
    if match is None:
        message = f"no __version__ in {package_dir / '_version.py'}"
        raise ValueError(message)
    return Version(match.group(1))


def _version_at(repo: Path, ref: str) -> Version | None:
    found = _git(repo, "show", f"{ref}:src/alsoasked/_version.py")
    if found.returncode != 0:
        return None
    match = re.search(r'^__version__ = "([^"]+)"', found.stdout, re.MULTILINE)
    if match is None:
        return None
    try:
        return Version(match.group(1))
    except InvalidVersion:
        return None


def check(repo: Path, wheel: Path | None) -> int:
    """Compare the source tree or the built wheel with the baseline and return the exit code."""
    baseline = baseline_ref(repo)
    if baseline is None:
        if _git(repo, "rev-parse", "--is-shallow-repository").stdout.strip() == "true":
            sys.stderr.write("shallow clone without a v* tag: fetch the tags and history first\n")
            return 1
        sys.stdout.write("no earlier v* tag: no API baseline to compare\n")
        return 0
    sys.stdout.write(f"baseline {baseline}\n")
    with tempfile.TemporaryDirectory(prefix="api-break-") as unpacked:
        if wheel is None:
            search = repo / "src"
        else:
            with zipfile.ZipFile(wheel) as archive:
                archive.extractall(unpacked)
            search = Path(unpacked)
        new = griffe.load("alsoasked", search_paths=[search])
        old = griffe.load_git("alsoasked", ref=baseline, repo=repo, search_paths=["src"])
        version = _version_of(search / "alsoasked")
        baseline_version = _version_at(repo, baseline)
        breakages = list(griffe.find_breaking_changes(old, new))
    for breakage in breakages:
        sys.stdout.write(f"{breakage.explain(style=griffe.ExplanationStyle.ONE_LINE)}\n")
    sys.stdout.write(f"{len(breakages)} breaking change(s) since {baseline}\n")
    major_bump = baseline_version is not None and version.major > baseline_version.major
    if breakages and version >= FIRST_STABLE and not version.is_prerelease and not major_bump:
        return 1
    return 0


def main() -> int:
    """Run the command line."""
    parser = argparse.ArgumentParser(description=__doc__)
    _ = parser.add_argument(
        "--wheel", type=Path, default=None, help="the built wheel to check, not the source tree"
    )
    args = parser.parse_args()
    return check(ROOT, args.wheel)


if __name__ == "__main__":
    raise SystemExit(main())
