"""Print the contract tag the conformance submodule is checked out at.

A CI checkout fetches the submodule at depth 1 and may not bring the tag, so when
``git describe`` finds none this asks the remote which tag points at the checked-out commit.

Usage:
    uv run --locked python tools/contract_tag.py
"""

import shutil
import subprocess
import sys
from pathlib import Path

CONFORMANCE = Path(__file__).resolve().parent.parent / "conformance"
GIT = shutil.which("git") or "git"


def git(*args: str) -> str:
    """Run git in the conformance checkout and return its output."""
    return subprocess.check_output([GIT, "-C", str(CONFORMANCE), *args], text=True).strip()  # noqa: S603


def contract_tag() -> str:
    """Return the tag at the submodule's commit.

    Returns:
        The tag name, for example ``contract-v1.1.1``.

    Raises:
        LookupError: If neither the checkout nor the remote has a tag at the commit.
    """
    try:
        return git("describe", "--tags", "--exact-match")
    except subprocess.CalledProcessError:
        pass
    head = git("rev-parse", "HEAD")
    peeled: dict[str, str] = {}
    for line in git("ls-remote", "--tags", "origin").splitlines():
        sha, _, ref = line.partition("\t")
        if ref.endswith("^{}"):
            peeled[sha] = ref.removeprefix("refs/tags/").removesuffix("^{}")
        elif sha == head:
            peeled.setdefault(sha, ref.removeprefix("refs/tags/"))
    if head not in peeled:
        msg = f"no tag points at {head}"
        raise LookupError(msg)
    return peeled[head]


if __name__ == "__main__":
    sys.stdout.write(contract_tag() + "\n")
