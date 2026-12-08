"""Check the wheel and sdist against the package-contents allow-list (plan section 5).

No conformance data, fixtures, caches or local environments may ship. The wheel holds the package
only; the sdist holds the package, examples, tests and the project metadata needed to rebuild.

Usage:
    uv run --locked python tools/check_package.py <dist-dir>
"""

import sys
import tarfile
import zipfile
from pathlib import Path

WHEEL_ALLOWED_PREFIXES = ("alsoasked/",)
WHEEL_ALLOWED_SUFFIXES = (".dist-info/",)
SDIST_ALLOWED = {
    "PKG-INFO",
    "pyproject.toml",
    "pyproject.toml.orig",
    "LICENSE",
    "README.md",
    "conformance-skips.json",
    "examples",
    "src",
    "src/alsoasked",
    "tests",
}
SDIST_ALLOWED_PREFIXES = ("src/alsoasked/", "tests/", "examples/")
SDIST_SECRET_SUFFIXES = (".env", ".pem", ".key", ".p12", ".pfx")
SDIST_ALLOWED_HIDDEN = {".python-version"}
FORBIDDEN_PARTS = {
    "conformance",
    "__pycache__",
    ".venv",
    ".mypy_cache",
    ".ruff_cache",
    ".pytest_cache",
}


def check_wheel(path: Path) -> list[str]:
    """Return allow-list violations in a wheel."""
    problems: list[str] = []
    with zipfile.ZipFile(path) as archive:
        names = archive.namelist()
        if "alsoasked/__init__.py" not in names:
            problems.append(f"{path.name}: the wheel holds no alsoasked package")
        for name in names:
            parts = set(Path(name).parts)
            if FORBIDDEN_PARTS & parts:
                problems.append(f"{path.name}: {name} is forbidden")
            if name.endswith("/"):
                continue
            if name.startswith(WHEEL_ALLOWED_PREFIXES) or any(
                part.endswith(".dist-info") for part in Path(name).parts
            ):
                continue
            problems.append(f"{path.name}: {name} isn't in the wheel allow-list")
    return problems


def check_sdist(path: Path) -> list[str]:
    """Return allow-list violations in an sdist."""
    problems: list[str] = []
    with tarfile.open(path) as archive:
        for name in archive.getnames():
            relative = name.split("/", 1)[1] if "/" in name else ""
            if not relative:
                continue
            parts = set(Path(relative).parts)
            if FORBIDDEN_PARTS & parts:
                problems.append(f"{path.name}: {relative} is forbidden")
                continue
            if relative in SDIST_ALLOWED:
                continue
            if relative.startswith(SDIST_ALLOWED_PREFIXES):
                hidden = any(
                    part.startswith(".") and part not in SDIST_ALLOWED_HIDDEN
                    for part in Path(relative).parts
                )
                if hidden or relative.endswith(SDIST_SECRET_SUFFIXES):
                    problems.append(f"{path.name}: {relative} looks like a local or secret file")
                continue
            if name.endswith("/") and relative.rstrip("/") in SDIST_ALLOWED:
                continue
            problems.append(f"{path.name}: {relative} isn't in the sdist allow-list")
    return problems


def main(argv: list[str]) -> int:
    """Check every distribution in the directory."""
    if len(argv) != 2:  # noqa: PLR2004 - argv length
        sys.stderr.write("usage: check_package.py <dist-dir>\n")
        return 2
    dist = Path(argv[1])
    problems: list[str] = []
    wheels = sorted(dist.glob("*.whl"))
    sdists = sorted(dist.glob("*.tar.gz"))
    if not wheels or not sdists:
        sys.stderr.write(f"{dist}: expected both a wheel and an sdist\n")
        return 2
    for wheel in wheels:
        problems += check_wheel(wheel)
    for sdist in sdists:
        problems += check_sdist(sdist)
    for problem in problems:
        sys.stderr.write(f"{problem}\n")
    sys.stdout.write(
        f"checked {len(wheels)} wheel(s) and {len(sdists)} sdist(s): {len(problems)} problems\n"
    )
    return 1 if problems else 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
