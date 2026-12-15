"""Run the frozen scenarios in process, through the mock server, and the wire cases.

The runner is deliberately test-only. It maps the contract's concept calls and argument forms to
this SDK, drives internal clock/sleep/random/key seams, and writes the results document that
``tools/check_results.py`` validates against the manifest.
"""

from __future__ import annotations

import base64
import contextlib
import copy
import hashlib
import json
import threading
import time
from typing import TYPE_CHECKING, Any, cast

import httpx2

import alsoasked
from conformance_support.checks import (
    check_outcome,
    distinct_key_failures,
    error_failures,
    key_failures,
    real_time_failures,
    string_forms,
)
from conformance_support.clients import (
    build_client,
    environment_variables,
    expanded_environment,
    injects_http_client,
    make_http,
)
from conformance_support.inprocess import Cancelled, InProcessTransport, VirtualClock
from conformance_support.matchers import secret_failure
from conformance_support.normalise import camel_to_snake, missing, normalise_error, normalise_value
from conformance_support.scenarios import (
    load_scenario,
    load_vector,
    parse_time,
    result,
    scenario_secrets,
    synthetic_key,
    verify_vector,
)

if TYPE_CHECKING:
    from conformance_support.mock_server import MockServer


class BindingError(Exception):
    """A scenario argument bound a value an earlier step didn't produce."""


def _resolve_ref(ref: str, steps: dict[str, Any], client: Any | None) -> Any:
    head, *segments = ref.split(".")
    if head == "client":
        if client is None:
            raise BindingError(f"binding {ref!r} has no client to read")
        if not segments:
            raise BindingError(f"binding {ref!r} is missing its field")
        current: Any = client
        path = segments
    else:
        if head not in steps:
            raise BindingError(f"binding {ref!r} refers to an unknown step {head!r}")
        if not segments:
            raise BindingError(f"binding {ref!r} is missing its value, error or meta segment")
        kind, *path = segments
        outcome = steps[head]
        if isinstance(outcome, Cancelled):
            raise BindingError(f"binding {ref!r}: step {head!r} was cancelled")
        is_error = isinstance(outcome, BaseException)
        if kind == "error":
            if not is_error:
                raise BindingError(f"binding {ref!r}: step {head!r} did not produce an error")
            current = outcome
        elif kind == "value":
            if is_error:
                raise BindingError(f"binding {ref!r}: step {head!r} produced an error, not a value")
            current = outcome
        elif kind == "meta":
            if not path:
                raise BindingError(f"binding {ref!r} is missing its meta field")
            if is_error:
                meta = None
            elif isinstance(outcome, dict):
                meta = outcome.get("meta")
            else:
                meta = getattr(outcome, "meta", None)
            if meta is None:
                raise BindingError(f"binding {ref!r}: step {head!r} produced no meta")
            current = meta
        else:
            raise BindingError(
                f"binding {ref!r}: expected value, error or meta after step {head!r}"
            )
    for part in path:
        if current is None:
            raise BindingError(f"binding {ref!r} is null at {part!r}")
        if isinstance(current, dict):
            key = part if part in current else camel_to_snake(part)
            if key not in current:
                raise BindingError(f"binding {ref!r} is missing field {part!r}")
            current = current[key]
        elif isinstance(current, (list, tuple)) and part.isdigit():
            index = int(part)
            if index >= len(current):
                raise BindingError(f"binding {ref!r} is missing item {part!r}")
            current = current[index]
        else:
            attribute = camel_to_snake(part)
            if not hasattr(current, attribute):
                raise BindingError(f"binding {ref!r} is missing field {part!r}")
            current = getattr(current, attribute)
    if current is None:
        raise BindingError(f"binding {ref!r} is null")
    return current


def _resolve_arg(value: Any, steps: dict[str, Any], client: Any | None = None) -> Any:
    if isinstance(value, dict):
        if "$ref" in value:
            return _resolve_ref(str(value["$ref"]), steps, client)
        if "$number" in value:
            return {"NaN": float("nan"), "Infinity": float("inf"), "-Infinity": float("-inf")}[
                value["$number"]
            ]
        if "$set" in value:
            return set(value["$set"])
        if "$frozenset" in value:
            return frozenset(value["$frozenset"])
        if "seconds" in value:
            return _resolve_arg(value["seconds"], steps, client)
        return {key: _resolve_arg(item, steps, client) for key, item in value.items()}
    if isinstance(value, list):
        return [_resolve_arg(item, steps, client) for item in value]
    return value


async def _call_async(client: Any, call: str, args: dict[str, Any], steps: dict[str, Any]) -> Any:
    args = _resolve_arg(args, steps, client)
    args = {camel_to_snake(key): value for key, value in args.items()}
    if isinstance(args.get("coordinates"), dict):
        args["coordinates"] = alsoasked.Coordinates(**args["coordinates"])
    if call == "op.performSearch":
        return await client.perform_search(**args)
    if call == "op.startSearch":
        return await client.start_search(**args)
    if call == "op.getAccount":
        return await client.get_account(**args)
    if call == "op.getSearch":
        return await client.get_search(**args)
    if call == "op.deleteSearch":
        return await client.delete_search(**args)
    if call == "op.listSearches":
        return await client.list_searches(**args)
    if call == "helper.waitForSearch":
        return await client.wait_for_search(**args)
    if call == "helper.iterateSearches":
        return [item async for item in client.iterate_searches(**args)]
    if call == "helper.newIdempotencyKey":
        return client.new_idempotency_key()
    if call == "method.close":
        return await client.close()
    if call in {"helper.verifyWebhook", "helper.signWebhookForTesting", "helper.sampleWebhookBody"}:
        return _call(client, call, args, steps)
    msg = f"unknown call {call}"
    raise AssertionError(msg)


def _call(client: Any, call: str, args: dict[str, Any], steps: dict[str, Any]) -> Any:
    args = _resolve_arg(args, steps, client)
    args = {camel_to_snake(key): value for key, value in args.items()}
    if isinstance(args.get("coordinates"), dict):
        args["coordinates"] = alsoasked.Coordinates(**args["coordinates"])
    if call == "op.performSearch":
        return client.perform_search(**args)
    if call == "op.startSearch":
        return client.start_search(**args)
    if call == "op.getAccount":
        return client.get_account(**args)
    if call == "op.getSearch":
        return client.get_search(**args)
    if call == "op.deleteSearch":
        return client.delete_search(**args)
    if call == "op.listSearches":
        return client.list_searches(**args)
    if call == "helper.waitForSearch":
        return client.wait_for_search(**args)
    if call == "helper.iterateSearches":
        return list(client.iterate_searches(**args))
    if call == "helper.newIdempotencyKey":
        return client.new_idempotency_key()
    if call == "method.close":
        return client.close()
    if call == "helper.sampleWebhookBody":
        return {"sha256": hashlib.sha256(alsoasked.testing.SAMPLE_WEBHOOK_BODY).hexdigest()}
    if call == "helper.verifyWebhook":
        vector = load_vector(args["vector"])
        return verify_vector(vector)
    if call == "helper.signWebhookForTesting":
        vector = load_vector(args["vector"])
        key = vector["signingKey"]
        if isinstance(key, dict):
            key = key["key"]
            if key == "synthetic-1":
                key = synthetic_key(1)
            elif key == "synthetic-2":
                key = synthetic_key(2)
        timestamp = vector["signedWith"].get("signedTimestamp", vector["now"])
        return alsoasked.testing.sign_webhook_for_testing(
            base64.b64decode(vector["body"]["base64"]), key, int(timestamp)
        )
    msg = f"unknown call {call}"
    raise AssertionError(msg)


def _construct(
    scenario: dict[str, Any],
    expected: dict[str, Any],
    clock: VirtualClock,
    transport: httpx2.BaseTransport | httpx2.AsyncBaseTransport | None,
    *,
    async_client: bool,
) -> tuple[list[str], Any | None]:
    """Run a construction check and return its failures and the client, if one was built."""
    try:
        client, _ = build_client(scenario, clock, transport, async_client=async_client)
    except BaseException as error:
        if "error" not in expected:
            return [f"unexpected construction error {error}"], None
        return error_failures("c1", error, expected["error"], scenario), None
    if "error" in expected:
        return [f"c1: expected error {expected['error']['class']}, construction succeeded"], client
    value = {
        "environment": None if client.environment is None else str(client.environment),
        "baseUrl": client._base_url,
        "defaults": client._defaults(),
    }
    failures = missing(value, expected["value"], "c1")
    if expected.get("secretsAbsent"):
        problem = secret_failure(scenario_secrets(scenario), string_forms(client))
        if problem:
            failures.append(f"c1: secretsAbsent: {problem}")
        transport_forms = [repr(client._transport)]
        problem = secret_failure(scenario_secrets(scenario), transport_forms)
        if problem:
            failures.append(f"c1: secretsAbsent: {problem}")
    return failures, client


def _run_construct(
    scenario: dict[str, Any],
    expected: dict[str, Any],
    clock: VirtualClock,
    transport: httpx2.BaseTransport | None,
) -> list[str]:
    """Run a construction check in process and return its failures.

    Construction never needs a socket: the socket pass runs the steps of a scenario that also
    checks construction, while this check always runs in process.
    """
    failures, client = _construct(scenario, expected, clock, transport, async_client=False)
    if client is not None:
        client.close()
    return failures


async def _run_construct_async(
    scenario: dict[str, Any],
    expected: dict[str, Any],
    clock: VirtualClock,
    transport: httpx2.AsyncBaseTransport | httpx2.BaseTransport | None,
) -> list[str]:
    """Run a construction check against the async client and return its failures."""
    failures, client = _construct(scenario, expected, clock, transport, async_client=True)
    if client is not None:
        await client.close()
    return failures


def run_scenario(
    scenario_id: str,
    case: str | None = None,
    *,
    socket_pass: bool = False,
    server: MockServer | None = None,
) -> dict[str, Any]:
    """Run one scenario (and case) and return its result entry."""
    with contextlib.ExitStack() as stack:
        return _run_scenario(
            scenario_id,
            case,
            socket_pass=socket_pass,
            server=server,
            stack=stack,
        )


def _run_scenario(
    scenario_id: str,
    case: str | None = None,
    *,
    socket_pass: bool = False,
    server: MockServer | None = None,
    stack: contextlib.ExitStack,
) -> dict[str, Any]:
    scenario = load_scenario(scenario_id, case)
    clock_spec = scenario.get("clock", {})
    start = parse_time(clock_spec.get("start", "2026-12-01T12:00:00Z"))
    clock = VirtualClock(
        start,
        float(clock_spec.get("serverOffset", 0)),
        float(clock_spec.get("sleepOverrun", 0)),
    )
    transport: httpx2.BaseTransport | None = None
    http_client: httpx2.Client | None = None
    session_id: str | None = None
    record_proxy = False
    if socket_pass:
        assert server is not None
        time_scale = 1.0 if "wire-only" in scenario["tags"] else 0.01
        created = server.create_session(scenario_id, case, time_scale=time_scale)
        session_id = created["id"]
        scenario = copy.deepcopy(scenario)
        options = scenario.setdefault("client", {}).setdefault("options", {})
        raw_base = options.get("baseUrl")
        if raw_base is None or str(raw_base).startswith("$mock"):
            options["baseUrl"] = created["baseUrl"]
        else:
            for placeholder, value in created["placeholders"].items():
                if isinstance(options.get("baseUrl"), str):
                    options["baseUrl"] = options["baseUrl"].replace(placeholder, value)
        env = expanded_environment(scenario, created["placeholders"])
        if env:
            scenario.setdefault("client", {})["env"] = env
            stack.enter_context(environment_variables(env))
        record_proxy = scenario.get("expect", {}).get("proxySawConnect") == "record"
        if record_proxy:
            server.clear_connects()
        transport = httpx2.HTTPTransport()
        if injects_http_client(scenario) and "realTime" not in scenario.get("expect", {}):
            http_client = cast("httpx2.Client", make_http(scenario, transport, async_client=False))
    expected = scenario["expect"]
    pass_name = "socket" if socket_pass else "in-process"
    if "construct" in expected and not scenario.get("steps"):
        construct_only_failures = _run_construct(scenario, expected["construct"], clock, transport)
        return result(construct_only_failures, "in-process")
    if "construct" in expected:
        construct_failures = _run_construct(scenario, expected["construct"], clock, transport)
        if "error" in expected["construct"]:
            # A failed construction has no client to run the steps with; the construction error
            # is the whole result, on both passes.
            return result(construct_failures, pass_name)
    else:
        construct_failures = []
    own_http = socket_pass and ("realTime" in expected or not injects_http_client(scenario))
    if socket_pass and http_client is not None and not own_http:
        client, inprocess = build_client(scenario, clock, transport, async_client=False)
        client._http = http_client
        client._owns_http = False
    else:
        client, inprocess = build_client(
            scenario, clock, transport, async_client=False, own_http=own_http
        )
    steps: dict[str, Any] = {}
    step_outcomes: dict[str, Any] = {}
    cancel_events = sorted(
        (step for step in scenario["steps"] if "cancel" in step), key=lambda item: item["at"]
    )
    started_at = clock.mono
    real_started = time.monotonic()
    cancel_index = 0
    for step in scenario["steps"]:
        if "cancel" in step:
            continue
        while cancel_index < len(cancel_events) and cancel_events[cancel_index]["at"] <= clock.mono:
            cancel_index += 1
        calls = step.get("parallel", [step])
        clock.watch_bounds(calls)
        results: dict[str, Any] = {}
        cancelled_call = next(
            (event for event in cancel_events if event["cancel"] in {call["id"] for call in calls}),
            None,
        )
        if cancelled_call is not None:
            clock.cancel_at = cancelled_call["at"]
            for call in calls:
                results[call["id"]] = _invoke(call, client, steps)
            steps.update(results)
            step_outcomes.update(results)
            continue
        if len(calls) > 1:
            threads = []
            for call in calls:
                thread = threading.Thread(
                    target=lambda call=call, results=results: results.setdefault(
                        call["id"], _invoke(call, client, steps)
                    )
                )
                thread.start()
                threads.append(thread)
            for thread in threads:
                thread.join()
        else:
            call = calls[0]
            results[call["id"]] = _invoke(call, client, steps)
        step_outcomes.update(results)
        steps.update(results)
    elapsed = clock.mono - started_at
    failures: list[str] = list(construct_failures)
    failures.extend(_binding_failures(steps))
    failures.extend(_distinct_step_failures(scenario, steps))
    failures.extend(key_failures(client))
    failures.extend(real_time_failures(expected, time.monotonic() - real_started))
    failures.extend(distinct_key_failures(scenario, inprocess))
    for step_id, outcome in expected.get("steps", {}).items():
        actual = steps.get(step_id)
        failures.extend(check_outcome(step_id, actual, outcome, scenario))
    if "elapsed" in expected:
        bounds = expected["elapsed"]
        if not bounds.get("min", 0) <= elapsed <= bounds.get("max", float("inf")):
            failures.append(f"elapsed {elapsed} outside {bounds}")
    if inprocess is not None:
        if inprocess.remaining:
            failures.append(f"unconsumed exchanges: {inprocess.remaining}")
        for exchange in inprocess.exchanges:
            failures.extend(exchange.get("failures", []))
        failures.extend(f"unexpected request {item}" for item in inprocess.unexpected)
    if session_id is not None:
        assert server is not None
        verdict = server.verdict(session_id)
        failures.extend(verdict.get("failures", []))
        if verdict.get("unconsumed"):
            failures.append(f"unconsumed {verdict['unconsumed']}")
        unchecked = [
            item
            for item in verdict.get("unchecked", [])
            if "the reset comes before it is read" not in item
            and "(checked in process)" not in item
        ]
        if unchecked:
            failures.append(f"unchecked {unchecked}")
    client.close()
    if socket_pass:
        entry = result(failures, pass_name)
        assert server is not None
        note = _proxy_note(server, record_proxy)
        if note is not None:
            entry["note"] = note
        return entry
    return _result_with_trace(failures, pass_name, inprocess, started_at, elapsed, steps)


def _proxy_note(server: MockServer, record: bool) -> str | None:
    """Return the proxy recording note for a socket result, if the scenario asks for one."""
    if not record:
        return None
    connects = server.connects()
    return "HTTPS_PROXY was used" if connects else "HTTPS_PROXY was not used"


def _binding_failures(steps: dict[str, Any]) -> list[str]:
    """Return a failure for each step whose argument binding was unresolved."""
    return [
        f"{step_id}: {outcome}"
        for step_id, outcome in steps.items()
        if isinstance(outcome, BindingError)
    ]


def _distinct_step_failures(scenario: dict[str, Any], steps: dict[str, Any]) -> list[str]:
    """Return failures for ``expect.distinctSteps`` values that are missing or equal."""
    names = scenario.get("expect", {}).get("distinctSteps") or []
    if not names:
        return []
    failures: list[str] = []
    seen: dict[str, str] = {}
    for name in names:
        if name not in steps:
            failures.append(f"distinctSteps: step {name!r} returned no value")
            continue
        value = steps[name]
        if value is None or isinstance(value, BaseException):
            failures.append(f"distinctSteps: step {name!r} returned no value")
            continue
        normalised = normalise_value(value)
        try:
            key = json.dumps(normalised, sort_keys=True, separators=(",", ":"), default=repr)
        except Exception:
            key = repr(normalised)
        if key in seen:
            failures.append(
                f"distinctSteps: steps {seen[key]!r} and {name!r} returned the same value"
            )
        else:
            seen[key] = name
    return failures


async def _invoke_async(call: dict[str, Any], client: Any, steps: dict[str, Any]) -> Any:
    if "call" not in call:
        return None
    try:
        return await _call_async(client, call["call"], call.get("args", {}), steps)
    except BaseException as error:
        return error


def _invoke(call: dict[str, Any], client: Any, steps: dict[str, Any]) -> Any:
    if "call" not in call:
        return None
    try:
        return _call(client, call["call"], call.get("args", {}), steps)
    except BaseException as error:
        return error


def _result_with_trace(
    failures: list[str],
    pass_name: str,
    inprocess: InProcessTransport | None,
    started_at: float,
    elapsed: float,
    steps: dict[str, Any],
) -> dict[str, Any]:
    """Return the result entry, with the normalised trace of an in-process run that passed."""
    entry = result(failures, pass_name)
    if failures or inprocess is None:
        return entry
    outcomes: dict[str, Any] = {}
    for step_id, outcome in steps.items():
        if isinstance(outcome, Cancelled):
            outcomes[step_id] = {"cancelled": True}
            continue
        if not isinstance(outcome, BaseException):
            outcomes[step_id] = {"ok": True}
            continue
        error = normalise_error(outcome)
        outcomes[step_id] = {
            "error": error["class"],
            "retryable": error.get("retryable"),
            "attempts": error.get("attempts"),
        }
    entry["trace"] = {
        "elapsed": round(elapsed, 2),
        "requests": [
            {"request": request, "at": round(at - (started_at if origin is None else origin), 2)}
            for request, at, origin in inprocess.log
        ],
        "steps": outcomes,
    }
    return entry


def run_async_scenario(
    scenario_id: str,
    case: str | None = None,
    *,
    socket_pass: bool = False,
    server: MockServer | None = None,
) -> dict[str, Any]:
    """Run one scenario against the asyncio client."""
    import asyncio

    with contextlib.ExitStack() as stack:

        async def run() -> dict[str, Any]:
            scenario = load_scenario(scenario_id, case)
            clock_spec = scenario.get("clock", {})
            start = parse_time(clock_spec.get("start", "2026-12-01T12:00:00Z"))
            clock = VirtualClock(
                start,
                float(clock_spec.get("serverOffset", 0)),
                float(clock_spec.get("sleepOverrun", 0)),
            )
            transport: httpx2.AsyncBaseTransport | httpx2.BaseTransport | None = None
            http_client: httpx2.AsyncClient | None = None
            session_id: str | None = None
            record_proxy = False
            if socket_pass:
                assert server is not None
                time_scale = 1.0 if "wire-only" in scenario["tags"] else 0.01
                created = server.create_session(scenario_id, case, time_scale=time_scale)
                session_id = created["id"]
                scenario = copy.deepcopy(scenario)
                options = scenario.setdefault("client", {}).setdefault("options", {})
                raw_base = options.get("baseUrl")
                if raw_base is None or str(raw_base).startswith("$mock"):
                    options["baseUrl"] = created["baseUrl"]
                else:
                    for placeholder, value in created["placeholders"].items():
                        if isinstance(options.get("baseUrl"), str):
                            options["baseUrl"] = options["baseUrl"].replace(placeholder, value)
                env = expanded_environment(scenario, created["placeholders"])
                if env:
                    scenario.setdefault("client", {})["env"] = env
                    stack.enter_context(environment_variables(env))
                record_proxy = scenario.get("expect", {}).get("proxySawConnect") == "record"
                if record_proxy:
                    server.clear_connects()
                transport = httpx2.AsyncHTTPTransport()
                if injects_http_client(scenario) and "realTime" not in scenario.get("expect", {}):
                    http_client = cast(
                        "httpx2.AsyncClient", make_http(scenario, transport, async_client=True)
                    )
            expected = scenario["expect"]
            if "construct" in expected and not scenario.get("steps"):
                construct_only_failures = await _run_construct_async(
                    scenario,
                    expected["construct"],
                    clock,
                    transport,
                )
                return result(construct_only_failures, "in-process")
            if "construct" in expected:
                construct_failures = await _run_construct_async(
                    scenario,
                    expected["construct"],
                    clock,
                    transport,
                )
                if "error" in expected["construct"]:
                    return result(construct_failures, "socket" if socket_pass else "in-process")
            else:
                construct_failures = []
            own_http = socket_pass and ("realTime" in expected or not injects_http_client(scenario))
            client, inprocess = build_client(
                scenario,
                clock,
                transport,
                async_client=True,
                own_http=own_http,
            )
            if http_client is not None and not own_http:
                client._http = http_client
                client._owns_http = False
            steps: dict[str, Any] = {}
            started_at = clock.mono
            real_started = time.monotonic()
            cancel_events = sorted(
                (step for step in scenario["steps"] if "cancel" in step),
                key=lambda item: item["at"],
            )
            for step in scenario["steps"]:
                if "cancel" in step:
                    continue
                calls = step.get("parallel", [step])
                clock.watch_bounds(calls)
                cancelled = next(
                    (
                        event
                        for event in cancel_events
                        if event["cancel"] in {call["id"] for call in calls}
                    ),
                    None,
                )
                if cancelled is not None:
                    clock.cancel_at = cancelled["at"]
                for call in calls:
                    steps[call["id"]] = await _invoke_async(call, client, steps)
            elapsed = clock.mono - started_at
            failures: list[str] = list(construct_failures)
            failures.extend(_binding_failures(steps))
            failures.extend(_distinct_step_failures(scenario, steps))
            failures.extend(key_failures(client))
            failures.extend(real_time_failures(expected, time.monotonic() - real_started))
            failures.extend(distinct_key_failures(scenario, inprocess))
            for step_id, outcome in expected.get("steps", {}).items():
                actual = steps.get(step_id)
                failures.extend(check_outcome(step_id, actual, outcome, scenario))
            if "elapsed" in expected:
                bounds = expected["elapsed"]
                if not bounds.get("min", 0) <= elapsed <= bounds.get("max", float("inf")):
                    failures.append(f"elapsed {elapsed} outside {bounds}")
            if inprocess is not None:
                if inprocess.remaining:
                    failures.append(f"unconsumed exchanges: {inprocess.remaining}")
                for exchange in inprocess.exchanges:
                    failures.extend(exchange.get("failures", []))
                failures.extend(f"unexpected request {item}" for item in inprocess.unexpected)
            if session_id is not None:
                assert server is not None
                verdict = server.verdict(session_id)
                failures.extend(verdict.get("failures", []))
                if verdict.get("unconsumed"):
                    failures.append(f"unconsumed {verdict['unconsumed']}")
                unchecked = [
                    item
                    for item in verdict.get("unchecked", [])
                    if "the reset comes before it is read" not in item
                    and "(checked in process)" not in item
                ]
                if unchecked:
                    failures.append(f"unchecked {unchecked}")
            await client.close()
            if socket_pass:
                entry = result(failures, "socket")
                assert server is not None
                note = _proxy_note(server, record_proxy)
                if note is not None:
                    entry["note"] = note
                return entry
            return _result_with_trace(failures, "in-process", inprocess, started_at, elapsed, steps)

        return asyncio.run(run())


def run_vector(name: str) -> dict[str, Any]:
    """Run one webhook vector Python owes through ``verify_webhook`` and return its result entry."""
    vector = load_vector(name)
    expect = vector["expect"]
    try:
        actual: Any = verify_vector(vector)
    except Exception as error:
        actual = error
    if "error" in expect:
        scenario = {"steps": [{"id": "v", "args": {"vector": name}}]}
        failures = error_failures(name, actual, expect["error"], scenario)
    elif isinstance(actual, BaseException):
        failures = [f"{name}: unexpected {type(actual).__name__}: {actual}"]
    else:
        failures = missing(normalise_value(actual), expect["event"], name)
    return result(failures, "in-process")
