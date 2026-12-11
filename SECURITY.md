# Security policy

## Reporting a vulnerability

Please report a security problem privately, not in a public issue. Either:

- email <service@alsoasked.com>, or
- use GitHub's private vulnerability reporting, where the repository has it turned on (the "Report a vulnerability"
  button on the repository's Security tab).

Tell us what you found, how to reproduce it, and which version or commit it affects.

## What happens next

- We acknowledge your report within 3 working days.
- We send you our assessment within 10 working days.
- We aim to fix the problem and disclose it within 90 days of your report, and we agree the disclosure date with you.

## Supported versions

Only the latest major version gets fixes. Version 1 targets the AlsoAsked API v1.1; this policy was last checked
against the API's changelog on 2026-12-07.

Semantic versioning applies from 1.0.0: a breaking change is a new major, and httpx2 3.x means a new SDK major.
Dropping a Python version that has reached its end of life is a minor release; Python 3.11 is dropped after
2027-10-31.

A public name is deprecated only in a minor release, with a `DeprecationWarning` and a Deprecated entry in the
CHANGELOG that names the replacement. It is removed only in a later major, at least six months after the deprecation.

## Verifying a release

Releases carry PyPI attestations. Check a downloaded wheel with `gh attestation verify` (gh 2.102.0 or later):

```sh
gh attestation verify alsoasked-1.0.0-py3-none-any.whl \
  --repo AlsoAsked/also-asked-python \
  --signer-workflow AlsoAsked/also-asked-python/.github/workflows/release.yml \
  --source-ref refs/tags/v1.0.0
```

Use the file and tag of the release you downloaded; `--source-ref` makes a wheel built from a branch or a rehearsal
run fail the check.

Don't pass `--deny-self-hosted-runners`: the builds run on AlsoAsked's own self-hosted runners, which that flag
rejects. The same-bytes check in the release run compares the files on PyPI with the attested build.
