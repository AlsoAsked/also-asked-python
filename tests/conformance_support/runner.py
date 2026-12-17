"""Drive the frozen scenarios through the SDK and record raw observations.

The runner is deliberately test-only. It maps the contract's concept calls and argument forms to
this SDK, drives internal clock/sleep/random/key seams, and writes a raw observation document for
each scenario, case or webhook vector. The conformance repository's
``tools/check_observations.py`` (called through ``conformance_support.checker``) checks those
observations against the scenario's expectations and builds the results document.
"""

from __future__ import annotations

import base64
import contextlib
import copy
import hashlib
import threading
import time
from typing import TYPE_CHECKING, Any, cast

import httpx2

import alsoasked
from conformance_support import checker
from conformance_support.checks import display_forms, serialised_fields, string_forms
from conformance_support.clients import (
    KeySeam,
    build_client,
    environment_variables,
    expanded_environment,
    injects_http_client,
    make_http,
)
from conformance_support.inprocess import Cancelled, InProcessTransport, VirtualClock
from conformance_support.normalise import camel_to_snake, normalise_error, normalise_value
from conformance_support.scenarios import (
    load_scenario,
    load_vector,
    parse_time,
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


def _error_forms(expected: dict[str, Any] | None) -> dict[str, bool]:
    error = (expected or {}).get("error") or {}
    return {
        "strings": bool(error.get("secretsAbsent")),
        "serialised": "serialisedKeeps" in error or "serialisedDrops" in error,
    }


def _value_forms(expected: dict[str, Any] | None) -> dict[str, bool]:
    expected = expected or {}
    return {
        "strings": bool(expected.get("secretsAbsent")),
        "display": "stringFormsOmit" in expected,
    }


def _observe_error(error: BaseException, expected: dict[str, Any] | None) -> dict[str, Any]:
    observation: dict[str, Any] = {
        "kind": "error",
        "type": type(error).__name__,
        "error": normalise_error(error),
        "cause": True if error.__cause__ is not None else None,
    }
    forms = _error_forms(expected)
    if forms["strings"]:
        observation["strings"] = string_forms(error)
    if forms["serialised"]:
        observation["serialised"] = serialised_fields(error)
    return observation


def _observe_outcome(outcome: Any, expected: dict[str, Any] | None) -> dict[str, Any]:
    """Turn one SDK step outcome into the raw observation the central checker reads."""
    if isinstance(outcome, Cancelled):
        return {"kind": "cancelled", "type": "Cancelled"}
    if isinstance(outcome, BindingError):
        return {"kind": "binding-error", "type": "BindingError", "message": str(outcome)}
    if isinstance(outcome, BaseException):
        return _observe_error(outcome, expected)
    observation: dict[str, Any] = {
        "kind": "value",
        "type": type(outcome).__name__,
        "value": normalise_value(outcome),
    }
    forms = _value_forms(expected)
    if forms["strings"]:
        observation["strings"] = string_forms(outcome)
    if forms["display"]:
        observation["displayStrings"] = display_forms(outcome)
    if isinstance(outcome, alsoasked.ResponseMeta):
        observation["hasMeta"] = True
        observation["meta"] = normalise_value(outcome)
    elif isinstance(
        outcome,
        (
            alsoasked.Search,
            alsoasked.SearchSummary,
            alsoasked.Account,
            alsoasked.SearchPage,
        ),
    ):
        observation["hasMeta"] = True
        meta = getattr(outcome, "meta", None)
        observation["meta"] = None if meta is None else normalise_value(meta)
    else:
        observation["hasMeta"] = False
        observation["meta"] = None
    return observation


def _construct_observation(
    scenario: dict[str, Any],
    expected: dict[str, Any],
    clock: VirtualClock,
    transport: httpx2.BaseTransport | httpx2.AsyncBaseTransport | None,
    *,
    async_client: bool,
) -> tuple[dict[str, Any], Any | None]:
    """Run a construction check and return its raw observation and the client, if built."""
    try:
        client, _ = build_client(scenario, clock, transport, async_client=async_client)
    except BaseException as error:
        return _observe_error(error, expected), None
    if "error" in expected:
        return {"kind": "value", "type": type(client).__name__}, client
    value = {
        "environment": None if client.environment is None else str(client.environment),
        "baseUrl": client._base_url,
        "defaults": client._defaults(),
    }
    observation: dict[str, Any] = {
        "kind": "value",
        "type": type(client).__name__,
        "value": value,
    }
    forms = _value_forms(expected)
    if forms["strings"]:
        observation["strings"] = [*string_forms(client), repr(client._transport)]
    if forms["display"]:
        observation["displayStrings"] = display_forms(client)
    return observation, client


def _run_construct_observation(
    scenario: dict[str, Any],
    expected: dict[str, Any],
    clock: VirtualClock,
    transport: httpx2.BaseTransport | None,
) -> dict[str, Any]:
    """Run a construction check in process and return its raw observation."""
    observation, client = _construct_observation(
        scenario, expected, clock, transport, async_client=False
    )
    if client is not None:
        client.close()
    return observation


async def _run_construct_observation_async(
    scenario: dict[str, Any],
    expected: dict[str, Any],
    clock: VirtualClock,
    transport: httpx2.AsyncBaseTransport | httpx2.BaseTransport | None,
) -> dict[str, Any]:
    """Run a construction check against the async client and return its raw observation."""
    observation, client = _construct_observation(
        scenario, expected, clock, transport, async_client=True
    )
    if client is not None:
        await client.close()
    return observation


def _common_observation(
    *,
    pass_name: str,
    steps: dict[str, Any],
    expected: dict[str, Any],
    client: Any,
    inprocess: InProcessTransport | None,
    started_at: float,
    elapsed: float,
    real_started: float,
    server: MockServer | None,
    session_id: str | None,
    record_proxy: bool,
) -> dict[str, Any]:
    """Build the observation of one scenario run from the SDK's outcomes and the seams."""
    observation: dict[str, Any] = {
        "kind": "scenario",
        "pass": pass_name,
        "steps": {
            step_id: _observe_outcome(outcome, expected.get("steps", {}).get(step_id))
            for step_id, outcome in steps.items()
        },
        "startedAt": started_at,
        "elapsed": elapsed,
        "realTime": time.monotonic() - real_started,
    }
    if inprocess is not None:
        observation["requests"] = inprocess.requests
    seam = getattr(client._transport, "key_factory", None)
    observation["keysAsked"] = seam.asked if isinstance(seam, KeySeam) else 0
    if "loggerCalled" in expected:
        logger = getattr(client, "_conformance_logger", None)
        observation["loggerCalled"] = bool(getattr(logger, "called", False))
    if session_id is not None:
        assert server is not None
        verdict = server.verdict(session_id)
        observation["server"] = {
            "failures": verdict.get("failures", []),
            "unconsumed": verdict.get("unconsumed", []),
            "unchecked": verdict.get("unchecked", []),
        }
    if record_proxy:
        assert server is not None
        observation["proxySawConnect"] = bool(server.connects())
    return observation


def observe_scenario(
    scenario_id: str,
    case: str | None = None,
    *,
    socket_pass: bool = False,
    server: MockServer | None = None,
) -> dict[str, Any]:
    """Run one scenario (and case) and return its raw observation."""
    with contextlib.ExitStack() as stack:
        return _observe_scenario(
            scenario_id,
            case,
            socket_pass=socket_pass,
            server=server,
            stack=stack,
        )


def _observe_scenario(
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
        return {
            "kind": "scenario",
            "pass": "in-process",
            "requests": [],
            "construct": _run_construct_observation(
                scenario, expected["construct"], clock, transport
            ),
        }
    construct: dict[str, Any] | None = None
    if "construct" in expected:
        construct = _run_construct_observation(scenario, expected["construct"], clock, transport)
        if "error" in expected["construct"]:
            observation: dict[str, Any] = {
                "kind": "scenario",
                "pass": pass_name,
                "construct": construct,
            }
            if not socket_pass:
                observation["requests"] = []
            return observation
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
        steps.update(results)
    elapsed = clock.mono - started_at
    observation = _common_observation(
        pass_name=pass_name,
        steps=steps,
        expected=expected,
        client=client,
        inprocess=inprocess,
        started_at=started_at,
        elapsed=elapsed,
        real_started=real_started,
        server=server,
        session_id=session_id,
        record_proxy=record_proxy,
    )
    if construct is not None:
        observation["construct"] = construct
    client.close()
    return observation


def run_scenario(
    scenario_id: str,
    case: str | None = None,
    *,
    socket_pass: bool = False,
    server: MockServer | None = None,
) -> dict[str, Any]:
    """Run one scenario (and case) and return its result entry through the central checker."""
    observation = observe_scenario(scenario_id, case, socket_pass=socket_pass, server=server)
    scenario = load_scenario(scenario_id, case)
    return checker.result_for_scenario(scenario, observation)


def run_async_scenario(
    scenario_id: str,
    case: str | None = None,
    *,
    socket_pass: bool = False,
    server: MockServer | None = None,
) -> dict[str, Any]:
    """Run one scenario against the asyncio client and return its result entry."""
    observation = observe_async_scenario(scenario_id, case, socket_pass=socket_pass, server=server)
    scenario = load_scenario(scenario_id, case)
    return checker.result_for_scenario(scenario, observation)


def observe_async_scenario(
    scenario_id: str,
    case: str | None = None,
    *,
    socket_pass: bool = False,
    server: MockServer | None = None,
) -> dict[str, Any]:
    """Run one scenario against the asyncio client and return its raw observation."""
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
            pass_name = "socket" if socket_pass else "in-process"
            if "construct" in expected and not scenario.get("steps"):
                return {
                    "kind": "scenario",
                    "pass": "in-process",
                    "requests": [],
                    "construct": await _run_construct_observation_async(
                        scenario, expected["construct"], clock, transport
                    ),
                }
            construct: dict[str, Any] | None = None
            if "construct" in expected:
                construct = await _run_construct_observation_async(
                    scenario, expected["construct"], clock, transport
                )
                if "error" in expected["construct"]:
                    observation: dict[str, Any] = {
                        "kind": "scenario",
                        "pass": pass_name,
                        "construct": construct,
                    }
                    if not socket_pass:
                        observation["requests"] = []
                    return observation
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
            observation = _common_observation(
                pass_name=pass_name,
                steps=steps,
                expected=expected,
                client=client,
                inprocess=inprocess,
                started_at=started_at,
                elapsed=elapsed,
                real_started=real_started,
                server=server,
                session_id=session_id,
                record_proxy=record_proxy,
            )
            if construct is not None:
                observation["construct"] = construct
            await client.close()
            return observation

        return asyncio.run(run())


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


def observe_vector(name: str) -> dict[str, Any]:
    """Run one webhook vector Python owes through ``verify_webhook`` and record it."""
    vector = load_vector(name)
    expect = vector["expect"]
    try:
        actual: Any = verify_vector(vector)
    except Exception as error:
        actual = error
    expected = {"error": expect["error"]} if "error" in expect else {"value": expect["event"]}
    return {
        "kind": "vector",
        "pass": "in-process",
        "outcome": _observe_outcome(actual, expected),
    }


def run_vector(name: str) -> dict[str, Any]:
    """Run one webhook vector Python owes and return its result entry."""
    return checker.result_for_vector(name, observe_vector(name))
