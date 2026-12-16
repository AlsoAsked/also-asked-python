"""The conformance runner's HTTP seams, argument bindings and secret-form checks."""

from __future__ import annotations

import os
import shutil
import socket
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any

import httpx2
import pytest
from conformance_support import checks, mock_server, runner, scenarios
from conformance_support.clients import build_client
from conformance_support.inprocess import InProcessTransport, VirtualClock, http_date
from conformance_support.matchers import secret_failure
from conformance_support.scenarios import load_scenario, parse_time
from typing_extensions import override

import alsoasked

if TYPE_CHECKING:
    from collections.abc import Iterator


@pytest.fixture
def server() -> Iterator[mock_server.MockServer]:
    mock = mock_server.MockServer()
    mock.start()
    try:
        yield mock
    finally:
        mock.stop()


@pytest.mark.parametrize("async_client", [False, True])
@pytest.mark.parametrize(
    ("named", "injected"),
    [(None, False), ("sdk", False), ("marker-header", True)],
)
def test_socket_pass_only_injects_a_named_non_sdk_http_client(
    monkeypatch: pytest.MonkeyPatch,
    server: mock_server.MockServer,
    named: str | None,
    injected: bool,
    async_client: bool,
) -> None:
    original_load = load_scenario

    def load(scenario_id: str, case: str | None = None) -> dict[str, Any]:
        scenario = original_load(scenario_id, case)
        options = scenario.setdefault("client", {}).setdefault("options", {})
        if named is None:
            options.pop("httpClient", None)
        else:
            options["httpClient"] = named
        return scenario

    monkeypatch.setattr("conformance_support.runner.load_scenario", load)
    seen: list[bool] = []
    if async_client:
        original = alsoasked.AsyncAlsoAskedClient.get_account

        async def record(self: Any, *args: Any, **kwargs: Any) -> Any:
            seen.append(self._owns_http)
            return await original(self, *args, **kwargs)

        monkeypatch.setattr(alsoasked.AsyncAlsoAskedClient, "get_account", record)
        result = runner.run_async_scenario(
            "decoding/account-credits-from-body", socket_pass=True, server=server
        )
    else:
        original_sync = alsoasked.AlsoAskedClient.get_account

        def record_sync(self: Any, *args: Any, **kwargs: Any) -> Any:
            seen.append(self._owns_http)
            return original_sync(self, *args, **kwargs)

        monkeypatch.setattr(alsoasked.AlsoAskedClient, "get_account", record_sync)
        result = runner.run_scenario(
            "decoding/account-credits-from-body", socket_pass=True, server=server
        )
    assert result["status"] == "passed", result
    assert seen == [not injected]


def test_async_construction_builds_the_async_client(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    original = build_client
    calls: list[tuple[bool, bool]] = []

    def record(
        scenario: dict[str, Any],
        clock: Any,
        transport: Any,
        *,
        async_client: bool = False,
        own_http: bool = False,
    ) -> Any:
        calls.append((async_client, own_http))
        return original(
            scenario,
            clock,
            transport,
            async_client=async_client,
            own_http=own_http,
        )

    monkeypatch.setattr("conformance_support.runner.build_client", record)
    result = runner.run_async_scenario("options/negative-client-options")
    assert result["status"] == "passed", result
    assert calls == [(True, False)]


@pytest.mark.parametrize(
    ("signed_with", "now", "expected"),
    [
        ({"signedTimestamp": "1796125400"}, 1796126400, 1796125400),
        ({}, 1796126400, 1796126400),
    ],
)
def test_sign_webhook_uses_the_signed_timestamp(
    monkeypatch: pytest.MonkeyPatch,
    signed_with: dict[str, str],
    now: int,
    expected: int,
) -> None:
    vector = {
        "signingKey": "key",
        "body": {"base64": ""},
        "now": now,
        "signedWith": signed_with,
    }
    seen: list[tuple[bytes, str, int]] = []

    def sign(body: bytes, key: str, timestamp: int) -> dict[str, str]:
        seen.append((body, key, timestamp))
        return {}

    monkeypatch.setattr(runner, "load_vector", lambda _name: vector)
    monkeypatch.setattr(alsoasked.testing, "sign_webhook_for_testing", sign)
    runner._call(None, "helper.signWebhookForTesting", {"vector": "x"}, {})
    assert seen == [(b"", "key", expected)]


def _seed_connect(server: mock_server.MockServer) -> None:
    with socket.create_connection(("127.0.0.1", server.port), timeout=5) as connection:
        connection.sendall(
            b"CONNECT proxy-probe.invalid:443 HTTP/1.1\r\nHost: proxy-probe.invalid:443\r\n\r\n"
        )
        connection.settimeout(5)
        _ = connection.recv(1024)


def test_mock_server_connects_reads_and_clears() -> None:
    server = mock_server.MockServer()
    server.start()
    try:
        server.clear_connects()
        assert server.connects() == []
        _seed_connect(server)
        connects = server.connects()
        assert [item["target"] for item in connects] == ["proxy-probe.invalid:443"]
        server.clear_connects()
        assert server.connects() == []
    finally:
        server.stop()


@pytest.mark.parametrize("async_client", [False, True])
def test_proxy_scenario_uses_expanded_env_and_restores_it(
    monkeypatch: pytest.MonkeyPatch,
    server: mock_server.MockServer,
    async_client: bool,
) -> None:
    monkeypatch.setenv("HTTPS_PROXY", "http://sentinel.invalid:9")
    monkeypatch.setenv("NO_PROXY", "sentinel")
    if async_client:
        result = runner.run_async_scenario("wire/proxy-connect", socket_pass=True, server=server)
    else:
        result = runner.run_scenario("wire/proxy-connect", socket_pass=True, server=server)
    assert result["status"] == "passed", result
    assert result["note"] == "HTTPS_PROXY was used"
    assert os.environ["HTTPS_PROXY"] == "http://sentinel.invalid:9"
    assert os.environ["NO_PROXY"] == "sentinel"


@pytest.mark.parametrize("async_client", [False, True])
def test_proxy_unused_records_a_note_without_failing(
    monkeypatch: pytest.MonkeyPatch,
    server: mock_server.MockServer,
    async_client: bool,
) -> None:
    original_load = load_scenario

    def load(scenario_id: str, case: str | None = None) -> dict[str, Any]:
        scenario = original_load(scenario_id, case)
        scenario["client"]["env"]["NO_PROXY"] = "*"
        return scenario

    monkeypatch.setattr("conformance_support.runner.load_scenario", load)
    _seed_connect(server)
    assert server.connects()
    if async_client:
        result = runner.run_async_scenario("wire/proxy-connect", socket_pass=True, server=server)
    else:
        result = runner.run_scenario("wire/proxy-connect", socket_pass=True, server=server)
    assert result["status"] == "passed", result
    assert result["note"] == "HTTPS_PROXY was not used"
    assert server.connects() == []


def test_bindings_resolve_value_error_and_meta_paths() -> None:
    class FailureError(Exception):
        idempotency_key: str = "key-1"
        page: int = 2

    value = SimpleNamespace(id="search-1", meta=SimpleNamespace(idempotency_key="key-2"))
    steps = {"s1": value, "s2": FailureError()}
    assert runner._resolve_arg({"$ref": "s1.value.id"}, steps) == "search-1"
    assert runner._resolve_arg({"$ref": "s1.meta.idempotencyKey"}, steps) == "key-2"
    assert runner._resolve_arg({"$ref": "s2.error.idempotencyKey"}, steps) == "key-1"
    assert runner._resolve_arg({"$ref": "s2.error.page"}, steps) == 2


def test_unresolved_bindings_fail_instead_of_passing_null() -> None:
    class EmptyFailureError(Exception):
        page: None = None

    steps = {
        "s1": SimpleNamespace(id=None, meta=None),
        "s2": SimpleNamespace(id="ok"),
        "s3": EmptyFailureError(),
    }
    for ref in (
        "missing.value.id",
        "s1.value.id",
        "s1.value.nope",
        "s1.meta.idempotencyKey",
        "s2.error.id",
        "s3.error.page",
    ):
        with pytest.raises(runner.BindingError):
            runner._resolve_arg({"$ref": ref}, steps)


@pytest.mark.parametrize("async_client", [False, True])
def test_a_missing_binding_fails_the_run(
    monkeypatch: pytest.MonkeyPatch,
    async_client: bool,
) -> None:
    scenario: dict[str, Any] = {
        "id": "test/missing-binding",
        "tags": ["local", "synthetic"],
        "client": {
            "apiKey": "$sandboxKey",
            "options": {"environment": "sandbox", "baseUrl": "$mockBaseUrl"},
        },
        "steps": [
            {"id": "s1", "call": "helper.newIdempotencyKey"},
            {
                "id": "s2",
                "call": "helper.newIdempotencyKey",
                "args": {"vector": {"$ref": "s1.value.missing"}},
            },
        ],
        "exchanges": [],
        "expect": {"steps": {}},
    }

    def load(_scenario_id: str, _case: str | None = None) -> dict[str, Any]:
        return scenario

    monkeypatch.setattr("conformance_support.runner.load_scenario", load)
    if async_client:
        result = runner.run_async_scenario("test/missing-binding")
    else:
        result = runner.run_scenario("test/missing-binding")
    assert result["status"] == "failed"
    assert "binding 's1.value.missing'" in result["reason"]


SECRET = "aa-sandbox-" + "s" * 32


class HiddenRepr:
    _secret: str

    def __init__(self, secret: str) -> None:
        self._secret = secret

    @override
    def __repr__(self) -> str:
        return "HiddenRepr()"


class SlottedLeak:
    __slots__: tuple[str, ...] = ("_secret",)
    _secret: str

    def __init__(self, secret: str) -> None:
        self._secret = secret

    @override
    def __repr__(self) -> str:
        return "SlottedLeak()"


class UnpicklableLeak:
    _secret: str

    def __init__(self, secret: str) -> None:
        self._secret = secret

    @override
    def __repr__(self) -> str:
        return "UnpicklableLeak()"

    @override
    def __reduce__(self) -> str:
        msg = "pickle refused"
        raise TypeError(msg)


class HiddenArgsError(Exception):
    def __init__(self, secret: str) -> None:
        super().__init__(secret)

    @override
    def __str__(self) -> str:
        return "HiddenArgsError()"

    @override
    def __repr__(self) -> str:
        return "HiddenArgsError()"


def test_a_private_attribute_secret_is_detected_in_pickle_bytes_and_vars() -> None:
    value = HiddenRepr(SECRET)
    assert SECRET not in repr(value)
    forms = checks.string_forms(value)
    assert any(SECRET in form for form in forms)
    assert secret_failure([SECRET], forms) is not None

    slotted = SlottedLeak(SECRET)
    assert SECRET not in repr(slotted)
    assert secret_failure([SECRET], checks.string_forms(slotted)) is not None


def test_a_pickle_failure_is_reported_and_vars_still_find_the_secret() -> None:
    value = UnpicklableLeak(SECRET)
    forms = checks.string_forms(value)
    assert any("pickle refused" in form for form in forms)
    assert secret_failure([SECRET], forms) is not None


def test_an_error_args_secret_is_detected() -> None:
    error = HiddenArgsError(SECRET)
    assert SECRET not in str(error)
    assert SECRET not in repr(error)
    assert secret_failure([SECRET], checks.string_forms(error)) is not None


def test_clean_objects_and_errors_still_pass_the_secret_check() -> None:
    clean = SimpleNamespace(name="clean", nested={"count": 1})
    assert secret_failure([SECRET], checks.string_forms(clean)) is None
    assert secret_failure([SECRET], checks.string_forms(ValueError("clean"))) is None
    client = alsoasked.AlsoAskedClient(SECRET, base_url="http://127.0.0.1:9/v1.1")
    try:
        assert secret_failure([SECRET], checks.string_forms(client)) is None
    finally:
        client.close()


def test_in_process_date_uses_the_last_earlier_window_start() -> None:
    start = parse_time("2026-12-01T12:00:00Z")
    clock = VirtualClock(start, server_offset=5)
    scenario: dict[str, Any] = {
        "clock": {"start": "2026-12-01T12:00:00Z", "serverOffset": 5},
        "client": {"apiKey": "test-key"},
        "exchanges": [
            {
                "id": "x1",
                "request": {
                    "method": "GET",
                    "path": "/account",
                    "window": [12, 20],
                    "headers": {"required": {"X-Api-Key": "test-key"}},
                },
                "reply": {"status": 200, "body": {"json": {"id": "first"}}},
            },
            {
                "id": "x2",
                "request": {
                    "method": "GET",
                    "path": "/account",
                    "headers": {"required": {"X-Api-Key": "test-key"}},
                },
                "reply": {"status": 200, "body": {"json": {"id": "second"}}},
            },
        ],
    }
    transport = InProcessTransport(scenario, clock, base_path="/v1.1")

    def get() -> httpx2.Response:
        request = httpx2.Request(
            "GET", "http://127.0.0.1/v1.1/account", headers={"X-Api-Key": "test-key"}
        )
        return transport.handle_request(request)

    clock.sleep(12)
    first = get()
    clock.sleep(30)
    second = get()
    assert first.headers["Date"] == http_date(start + 5 + 12)
    assert second.headers["Date"] == http_date(start + 5 + 12)
    assert not transport.exchanges[0].get("failures")
    assert not transport.exchanges[1].get("failures")


def test_in_process_date_without_a_window_uses_the_scenario_start() -> None:
    start = parse_time("2026-12-01T12:00:00Z")
    clock = VirtualClock(start, server_offset=5)
    scenario: dict[str, Any] = {
        "clock": {"start": "2026-12-01T12:00:00Z", "serverOffset": 5},
        "client": {"apiKey": "test-key"},
        "exchanges": [
            {
                "id": "x1",
                "request": {
                    "method": "GET",
                    "path": "/account",
                    "headers": {"required": {"X-Api-Key": "test-key"}},
                },
                "reply": {"status": 200, "body": {"json": {"id": "first"}}},
            }
        ],
    }
    transport = InProcessTransport(scenario, clock, base_path="/v1.1")
    clock.sleep(30)
    request = httpx2.Request(
        "GET", "http://127.0.0.1/v1.1/account", headers={"X-Api-Key": "test-key"}
    )
    response = transport.handle_request(request)
    assert response.headers["Date"] == http_date(start + 5)
    assert not transport.exchanges[0].get("failures")


def test_the_scenario_manifest_loads_lazily(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(scenarios, "CONFORMANCE", tmp_path)
    monkeypatch.setattr(scenarios, "_manifest_cache", None)
    with pytest.raises(FileNotFoundError):
        _ = scenarios.MANIFEST


def test_conformance_support_imports_without_reading_the_corpus() -> None:
    tests = Path(__file__).resolve().parent
    script = "\n".join(
        [
            "import pathlib, sys",
            f"sys.path.insert(0, {str(tests)!r})",
            "original = pathlib.Path.read_text",
            "def guard(self, *args, **kwargs):",
            "    if self.name in {'manifest.json', 'scenario.schema.json'}:",
            "        raise AssertionError(f'read {self} at import')",
            "    return original(self, *args, **kwargs)",
            "pathlib.Path.read_text = guard",
            "import conformance_support.scenarios",
            "import conformance_support.checks",
            "import conformance_support.runner",
            "print('ok')",
        ]
    )
    result = subprocess.run(
        [sys.executable, "-c", script], capture_output=True, text=True, check=False
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "ok"


def test_test_conformance_skips_outside_ci_without_the_corpus(tmp_path: Path) -> None:
    root = tmp_path / "sdk"
    tests = root / "tests"
    tests.mkdir(parents=True)
    source = Path(__file__).resolve().parent
    _ = shutil.copy(source / "test_conformance.py", tests / "test_conformance.py")
    _ = shutil.copytree(
        source / "conformance_support",
        tests / "conformance_support",
        ignore=shutil.ignore_patterns("__pycache__", "*.pyc"),
    )
    env = os.environ.copy()
    _ = env.pop("CI", None)
    command = [sys.executable, "-m", "pytest", str(tests / "test_conformance.py"), "-q", "-rs"]
    skipped = subprocess.run(
        command, cwd=root, env=env, capture_output=True, text=True, check=False
    )
    assert skipped.returncode == 0, skipped.stdout + skipped.stderr
    assert "git submodule update --init" in skipped.stdout + skipped.stderr
    failed = subprocess.run(
        command,
        cwd=root,
        env={**env, "CI": "1"},
        capture_output=True,
        text=True,
        check=False,
    )
    assert failed.returncode != 0
    assert "git submodule update --init" in failed.stdout + failed.stderr


def test_test_webhook_vectors_skips_outside_ci_without_the_corpus(tmp_path: Path) -> None:
    root = tmp_path / "sdk"
    tests = root / "tests"
    tests.mkdir(parents=True)
    source = Path(__file__).resolve().parent
    _ = shutil.copy(source / "test_webhook_vectors.py", tests / "test_webhook_vectors.py")
    _ = shutil.copytree(
        source / "conformance_support",
        tests / "conformance_support",
        ignore=shutil.ignore_patterns("__pycache__", "*.pyc"),
    )
    env = os.environ.copy()
    _ = env.pop("CI", None)
    command = [sys.executable, "-m", "pytest", str(tests / "test_webhook_vectors.py"), "-q", "-rs"]
    skipped = subprocess.run(
        command, cwd=root, env=env, capture_output=True, text=True, check=False
    )
    assert skipped.returncode == 0, skipped.stdout + skipped.stderr
    assert "git submodule update --init" in skipped.stdout + skipped.stderr
    failed = subprocess.run(
        command,
        cwd=root,
        env={**env, "CI": "1"},
        capture_output=True,
        text=True,
        check=False,
    )
    assert failed.returncode != 0
    assert "git submodule update --init" in failed.stdout + failed.stderr


def test_distinct_steps_fail_for_equal_or_missing_values() -> None:
    scenario: dict[str, Any] = {"expect": {"distinctSteps": ["s1", "s2"]}}
    assert runner._distinct_step_failures(scenario, {"s1": "a", "s2": "b"}) == []
    duplicate = runner._distinct_step_failures(scenario, {"s1": "a", "s2": "a"})
    assert duplicate
    assert "s1" in duplicate[0]
    assert "s2" in duplicate[0]
    reordered = runner._distinct_step_failures(
        scenario, {"s1": {"a": 1, "b": 2}, "s2": {"b": 2, "a": 1}}
    )
    assert reordered
    assert runner._distinct_step_failures(scenario, {"s1": "a"})
    assert runner._distinct_step_failures(scenario, {"s1": "a", "s2": None})
    assert runner._distinct_step_failures(scenario, {"s1": "a", "s2": ValueError("x")})


@pytest.mark.parametrize("async_client", [False, True])
@pytest.mark.parametrize(
    ("keys", "passed"),
    [
        (["key-1", "key-2"], True),
        (["same-key", "same-key"], False),
    ],
)
def test_distinct_steps_enforce_distinct_returned_values(
    monkeypatch: pytest.MonkeyPatch,
    async_client: bool,
    keys: list[str],
    passed: bool,
) -> None:
    scenario: dict[str, Any] = {
        "id": "test/distinct-steps",
        "tags": ["local", "synthetic"],
        "client": {
            "apiKey": "$sandboxKey",
            "options": {"environment": "sandbox", "baseUrl": "$mockBaseUrl"},
        },
        "keys": keys,
        "steps": [
            {"id": "s1", "call": "helper.newIdempotencyKey"},
            {"id": "s2", "call": "helper.newIdempotencyKey"},
        ],
        "exchanges": [],
        "expect": {"distinctSteps": ["s1", "s2"], "steps": {}},
    }

    def load(_scenario_id: str, _case: str | None = None) -> dict[str, Any]:
        return scenario

    monkeypatch.setattr("conformance_support.runner.load_scenario", load)
    if async_client:
        result = runner.run_async_scenario("test/distinct-steps")
    else:
        result = runner.run_scenario("test/distinct-steps")
    if passed:
        assert result["status"] == "passed", result
    else:
        assert result["status"] == "failed"
        assert "distinctSteps" in result["reason"]
