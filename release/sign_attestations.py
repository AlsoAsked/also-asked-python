# ruff: noqa: S310
"""Sign the built distributions with PEP 740 attestations (plan section 4.8).

Runs in the publish job, which has `id-token: write`. It uses the stable
`pypi-attestations` Python API, not the experimental CLI, and writes
`<dist>.publish.attestation` next to each file; `uv publish` uploads those.

Usage:
    uv run --locked python release/sign_attestations.py dist/ --repository OWNER/REPO
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.parse
import urllib.request
from pathlib import Path

from pypi_attestations import Attestation, Distribution
from sigstore.models import ClientTrustConfig
from sigstore.oidc import IdentityToken
from sigstore.sign import SigningContext


def github_oidc_token() -> str:
    """Exchange the GitHub Actions OIDC request for a token with the sigstore audience."""
    url = os.environ["ACTIONS_ID_TOKEN_REQUEST_URL"]
    bearer = os.environ["ACTIONS_ID_TOKEN_REQUEST_TOKEN"]
    separator = "&" if "?" in url else "?"
    request = urllib.request.Request(
        f"{url}{separator}audience=sigstore",
        headers={"Authorization": f"Bearer {bearer}"},
    )
    with urllib.request.urlopen(request, timeout=30) as response:
        payload = response.read()

    token = json.loads(payload)["value"]
    if not isinstance(token, str) or not token:
        msg = "GitHub returned an empty OIDC token"
        raise RuntimeError(msg)
    return token


def sign(directory: Path, *, repository: str, environment: str | None) -> int:
    """Sign every wheel and sdist in directory; return the number signed."""
    files = sorted([*directory.glob("*.whl"), *directory.glob("*.tar.gz")])
    if not files:
        msg = f"{directory} holds no distributions"
        raise RuntimeError(msg)
    identity = IdentityToken(github_oidc_token())
    trust_config = ClientTrustConfig.production()
    # pypi-attestations keeps Rekor v1 until attestations are compatible with v2.
    trust_config.force_tlog_version = 1
    context = SigningContext.from_trust_config(trust_config)
    count = 0
    with context.signer(identity, cache=True) as signer:
        for path in files:
            attestation = Attestation.sign(signer, Distribution.from_file(path))
            output = path.with_name(path.name + ".publish.attestation")
            output.write_text(attestation.model_dump_json(), encoding="utf-8")
            sys.stdout.write(f"signed {path.name}\n")
            count += 1
    _ = (repository, environment)
    return count


def main(argv: list[str] | None = None) -> int:
    """Run the command line."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("directory", type=Path)
    parser.add_argument("--repository", default="AlsoAsked/also-asked-python")
    parser.add_argument("--environment", default=None)
    args = parser.parse_args(argv)
    count = sign(args.directory, repository=args.repository, environment=args.environment)
    sys.stdout.write(f"{count} attestation(s) written\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
