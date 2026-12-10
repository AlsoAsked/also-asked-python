# ruff: noqa: S603, S607
"""Report public API changes against the previous tag with griffe (plan section 4.1).

Report-only before 1.0.0: the script prints the report and exits 0. From 1.0.0 it exits 1 on a
breaking change. The baseline is the latest v* tag before the checked commit, so a release tag is
never compared with itself.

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
from packaging.version import Version

ROOT = Path(__file__).resolve().parent.parent
FIRST_STABLE = Version("1.0.0")


def _git(repo: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["git", *args], cwd=repo, capture_output=True, text=True, check=False)


def baseline_ref(repo: Path) -> str | None:
    """Return the latest v* tag before the checked-out commit, or None when there isn't one."""
    exact = _git(repo, "describe", "--tags", "--exact-match", "--match", "v*", "HEAD")
    start = "HEAD^" if exact.returncode == 0 else "HEAD"
    found = _git(repo, "describe", "--tags", "--abbrev=0", "--match", "v*", start)
    return found.stdout.strip() if found.returncode == 0 else None


def _version_of(package_dir: Path) -> Version:
    text = (package_dir / "_version.py").read_text(encoding="utf-8")
    match = re.search(r'^__version__ = "([^"]+)"', text, re.MULTILINE)
    if match is None:
        message = f"no __version__ in {package_dir / '_version.py'}"
        raise ValueError(message)
    return Version(match.group(1))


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
        breakages = list(griffe.find_breaking_changes(old, new))
    for breakage in breakages:
        sys.stdout.write(f"{breakage.explain(style=griffe.ExplanationStyle.ONE_LINE)}\n")
    sys.stdout.write(f"{len(breakages)} breaking change(s) since {baseline}\n")
    if breakages and version >= FIRST_STABLE and not version.is_prerelease:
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
