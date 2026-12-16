"""Guards on the release workflow that the shared template checker can't express."""

from __future__ import annotations

import itertools
import re
import tomllib
from pathlib import Path
from typing import cast

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = (ROOT / ".github" / "workflows" / "release.yml").read_text(encoding="utf-8")
CI_WORKFLOW = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
JOB_HEADER = re.compile(r"^  ([a-z][a-z-]*):\n", re.MULTILINE)
STEP_HEADER = re.compile(r"^      - name: ", re.MULTILINE)
TEMPLATE_MARKER = re.compile(r"^ *# (BEGIN|END) template: .*\n", re.MULTILINE)


def jobs() -> dict[str, str]:
    body = WORKFLOW.split("\njobs:\n", 1)[1]
    matches = list(JOB_HEADER.finditer(body))
    return {
        match.group(1): body[
            match.start() : matches[index + 1].start() if index + 1 < len(matches) else None
        ]
        for index, match in enumerate(matches)
    }


def steps(job: str) -> dict[str, str]:
    starts = [match.start() for match in STEP_HEADER.finditer(job)]
    bounds = [*starts, len(job)]
    found: dict[str, str] = {}
    for begin, end in itertools.pairwise(bounds):
        text = TEMPLATE_MARKER.sub("", job[begin:end]).rstrip("\n")
        name = text.split("\n", 1)[0].removeprefix("      - name: ")
        found[name] = text
    return found


def test_mise_trust_is_set_per_job_that_runs_mise() -> None:
    assert not re.search(r"^env:", WORKFLOW, re.MULTILINE)
    for name, job in jobs().items():
        if "mise " in job:
            assert re.search(
                r"^    env:\n      MISE_TRUSTED_CONFIG_PATHS: \$\{\{ github.workspace \}\}$",
                job,
                re.MULTILINE,
            ), name


def test_both_uv_install_blocks_are_identical_and_match_the_lock() -> None:
    blocks = {name: steps(job)["Install uv"] for name, job in jobs().items() if "Install uv" in job}
    assert set(blocks) == {"publish", "rehearse-publish"}
    assert len(set(blocks.values())) == 1
    tools = cast(
        "dict[str, list[dict[str, object]]]",
        tomllib.loads((ROOT / "mise.lock").read_text(encoding="utf-8"))["tools"],
    )
    lock = tools["uv"][0]
    platform = cast("dict[str, str]", lock["platforms.linux-x64"])
    block = next(iter(blocks.values()))
    assert f"UV_URL: {platform['url']}" in block
    assert f"UV_SHA256: {platform['checksum'].removeprefix('sha256:')}" in block


def test_no_job_resolves_dependencies_across_indexes() -> None:
    assert "--extra-index-url" not in WORKFLOW


def test_jobs_with_id_token_check_release_meta_before_using_it() -> None:
    privileged = {name: job for name, job in jobs().items() if "id-token: write" in job}
    assert set(privileged) == {"attest", "publish", "rehearse-attest", "rehearse-publish"}
    for name, job in privileged.items():
        if "name: release-meta" not in job and "name: rehearsal-meta" not in job:
            continue
        check = job.index("sha256sum -c ../release-meta.sums")
        for use in ("bin/pip", "sign_attestations.py"):
            assert job.index(use) > check, name


def test_the_release_requirements_are_not_installed_in_a_job_with_id_token() -> None:
    install = jobs()["rehearse-install"]
    assert "id-token" not in install
    assert "permissions" not in install
    assert "--no-deps" in install
    assert "--require-hashes" in install


def test_the_rehearsal_verify_runs_the_same_steps_as_the_release_verify() -> None:
    def normal(text: str) -> str:
        return text.replace("rehearsal-dist", "dist").replace("rehearse-build", "build")

    verify = {name: normal(text) for name, text in steps(jobs()["verify"]).items()}
    rehearsal = {name: normal(text) for name, text in steps(jobs()["rehearse-verify"]).items()}
    assert list(verify) == list(rehearsal)
    for name, text in verify.items():
        assert rehearsal[name] == text, name


def test_nothing_but_the_distributions_is_written_into_dist() -> None:
    assert "dist/runtime-requirements" not in WORKFLOW
    for line in WORKFLOW.splitlines():
        if re.search(r"(?:^|\s)(?:-o|--output-file|--output)\s+dist(?:/|\s|$)", line):
            assert "uv build" in line, line


def test_the_runtime_exports_leave_out_every_dependency_group() -> None:
    exports = [line for line in WORKFLOW.splitlines() if "uv export" in line and "runtime-" in line]
    assert len(exports) == 3
    for line in exports:
        assert "--no-default-groups" in line, line
        assert "--no-dev" not in line, line


def test_the_built_wheel_runs_the_smoke_suite_and_the_memory_budget() -> None:
    for name in ("verify", "rehearse-verify"):
        job = steps(jobs()[name])
        smoke = job["Sandbox smoke from the installed wheel"]
        assert "wheel-venv/bin/python" in smoke
        assert "alsoasked.__file__.startswith(sys.prefix)" in smoke
        assert "wheel-venv/bin/python" in job["Memory budget on the built wheel"]


def test_ci_and_check_run_the_release_signing_tests_with_the_release_group() -> None:
    step = "uv run --locked --group release pytest -q tests/test_release_signing.py"
    assert step in CI_WORKFLOW
    assert 'ALSOASKED_REQUIRE_RELEASE: "1"' in CI_WORKFLOW
    raw = (ROOT / "mise.toml").read_text(encoding="utf-8")
    config = cast("dict[str, object]", tomllib.loads(raw))
    tasks = cast("dict[str, object]", config["tasks"])
    check = cast("dict[str, object]", tasks["check"])
    assert "test:release" in cast("list[str]", check["depends"])
    release = cast("dict[str, object]", tasks["test:release"])
    run = cast("str", release["run"])
    assert "ALSOASKED_REQUIRE_RELEASE=1" in run
    assert step in run
