"""Build the SDK's client for a scenario, with the key seam that counts generated keys."""

from __future__ import annotations

import logging
import os
import uuid
from contextlib import contextmanager
from typing import TYPE_CHECKING, Any, cast

import httpx2
from typing_extensions import override

import alsoasked
from alsoasked import AlsoAskedClient
from conformance_support.inprocess import InProcessTransport, VirtualClock
from conformance_support.scenarios import api_key

if TYPE_CHECKING:
    from collections.abc import Generator


def duration_seconds(value: dict[str, Any]) -> float:
    """Return a scenario duration's seconds, converting a ``$number`` tag with Python's floats."""
    seconds = value["seconds"]
    if isinstance(seconds, dict):
        return {"NaN": float("nan"), "Infinity": float("inf"), "-Infinity": float("-inf")}[
            seconds["$number"]
        ]
    return cast("float", seconds)


def base_path(base_url: str) -> str:
    from urllib.parse import urlsplit

    path = urlsplit(base_url).path
    return path.removesuffix("/")


def sequence(values: list[Any]) -> Any:
    index = 0

    def next_value() -> Any:
        nonlocal index
        value = values[min(index, len(values) - 1)]
        index += 1
        return value

    return next_value


class KeySeam:
    """The key seam: the scenario's ``keys`` in order, or real UUIDs when the scenario has none.

    Asking for more keys than the list holds fails the run (CONTRACT.md, "Seams"). The seam hands
    out a distinct stand-in key so the run continues to its own checks and reports the overuse.
    """

    def __init__(self, values: list[str] | None) -> None:
        self.values = values
        self.asked = 0

    def __call__(self) -> str:
        self.asked += 1
        if self.values is None:
            return str(uuid.uuid4())
        if self.asked > len(self.values):
            return f"overflow-key-{self.asked:04d}"
        return self.values[self.asked - 1]

    def failures(self) -> list[str]:
        """Return the failure for asking for more keys than the scenario lists."""
        if self.values is not None and self.asked > len(self.values):
            return [
                f"the SDK asked for {self.asked} keys, but the scenario lists {len(self.values)}"
            ]
        return []


class MarkerTransport(httpx2.BaseTransport, httpx2.AsyncBaseTransport):
    """The stack's transport wrapped so each request it sends carries ``X-Injected-Client: 1``."""

    def __init__(self, inner: httpx2.BaseTransport | httpx2.AsyncBaseTransport) -> None:
        self.inner = inner

    @override
    def handle_request(self, request: httpx2.Request) -> httpx2.Response:
        request.headers["X-Injected-Client"] = "1"
        return cast("httpx2.BaseTransport", self.inner).handle_request(request)

    @override
    async def handle_async_request(self, request: httpx2.Request) -> httpx2.Response:
        request.headers["X-Injected-Client"] = "1"
        return await cast("httpx2.AsyncBaseTransport", self.inner).handle_async_request(request)


class ThrowingLogger(logging.Logger):
    """A native logger whose debug call raises, to prove the SDK drops logger errors."""

    called = False

    @override
    def debug(self, msg: object, *args: object, **kwargs: object) -> None:
        self.called = True
        raise RuntimeError("scripted logger failure")


def make_http(
    scenario: dict[str, Any],
    transport: httpx2.BaseTransport | httpx2.AsyncBaseTransport | None,
    *,
    async_client: bool,
) -> httpx2.Client | httpx2.AsyncClient:
    """Build the HTTP client the scenario's ``httpClient`` option names, on the given transport.

    ``sdk``, ``default`` and ``readme-form`` are httpx2's plain client, the form the README and the
    examples show; the others configure it as the option says. In socket mode, ``default`` is a
    default-constructed client with no explicit transport, so the stack's own defaults apply.
    """
    named = scenario_http_client(scenario)
    kwargs: dict[str, Any] = {}
    if named == "default" and isinstance(
        transport, httpx2.HTTPTransport | httpx2.AsyncHTTPTransport
    ):
        transport = None
    if named == "marker-header":
        transport = None if transport is None else MarkerTransport(transport)
    elif named == "default-with-headers":
        kwargs["headers"] = {"User-Agent": "injected-client/1.0", "Accept": "text/html"}
    elif named == "default-timeout-2s":
        kwargs["timeout"] = 2.0
    if async_client:
        if transport is None:
            return httpx2.AsyncClient(**kwargs)
        return httpx2.AsyncClient(transport=cast("httpx2.AsyncBaseTransport", transport), **kwargs)
    if transport is None:
        return httpx2.Client(**kwargs)
    return httpx2.Client(transport=cast("httpx2.BaseTransport", transport), **kwargs)


def scenario_http_client(scenario: dict[str, Any]) -> str:
    """Return the scenario's ``httpClient`` option, defaulting to ``sdk``."""
    return cast("str", scenario.get("client", {}).get("options", {}).get("httpClient", "sdk"))


def injects_http_client(scenario: dict[str, Any]) -> bool:
    """Whether the runner must build and inject the HTTP client for this scenario.

    ``sdk`` and an absent option mean the SDK creates its own client; only a named non-``sdk``
    option is the runner's to build (CONTRACT.md, "Runners").
    """
    return scenario_http_client(scenario) != "sdk"


def expanded_environment(
    scenario: dict[str, Any], placeholders: dict[str, str] | None = None
) -> dict[str, str]:
    """Return the scenario's ``client.env`` with every placeholder replaced."""
    values: dict[str, str] = {}
    for name, value in scenario.get("client", {}).get("env", {}).items():
        text = str(value)
        for placeholder, replacement in (placeholders or {}).items():
            text = text.replace(placeholder, replacement)
        values[str(name)] = text
    return values


@contextmanager
def environment_variables(values: dict[str, str]) -> Generator[None]:
    """Set environment variables for a run and restore their earlier values afterwards."""
    normalized: dict[str, str] = {}
    for name, value in values.items():
        normalized[name] = value
        if "PROXY" in name:
            normalized[name.lower()] = value
    previous = {name: os.environ.get(name) for name in normalized}
    os.environ.update(normalized)
    try:
        yield
    finally:
        for name, previous_value in previous.items():
            if previous_value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = previous_value


def build_client(
    scenario: dict[str, Any],
    clock: VirtualClock,
    transport: httpx2.BaseTransport | httpx2.AsyncBaseTransport | None,
    *,
    async_client: bool = False,
    own_http: bool = False,
) -> tuple[Any, InProcessTransport | None]:
    client_spec = scenario.get("client", {})
    key = api_key(scenario)
    env_base = client_spec.get("env", {}).get("ALSOASKED_BASE_URL")
    options = dict(client_spec.get("options", {}))
    explicit_base = "baseUrl" in options
    raw_base_url = options.pop("baseUrl", None) or env_base
    is_construct = "construct" in scenario.get("expect", {})
    base_url = raw_base_url if is_construct else (raw_base_url or "http://127.0.0.1/v1.1")
    if isinstance(base_url, str):
        base_url = base_url.replace("$mockBaseUrl", "http://127.0.0.1/s/inprocess/v1.1")
        base_url = base_url.replace("$mockSessionUrl", "http://127.0.0.1/s/inprocess")
        base_url = base_url.replace("$closedPortBaseUrl", "http://127.0.0.1:1/v1.1")
    # Construction cases use real inference; request cases point at the in-process mock.
    if is_construct and raw_base_url is None:
        base_url = None
    elif raw_base_url == "$mockSessionUrl":
        base_url = "http://127.0.0.1/s/inprocess"
    for name in ("requestTimeout", "maxRetryWait"):
        if name in options:
            options[name] = duration_seconds(options[name])
    options.pop("httpClient", None)
    # Only the options the scenario states reach the constructor, so a scenario that leaves
    # one out tests the constructor's own default (CONTRACT.md, "Runners").
    names = {
        "environment": "environment",
        "requestTimeout": "request_timeout",
        "maxRetries": "max_retries",
        "maxRetryWait": "max_retry_wait",
        "userAgentSuffix": "user_agent_suffix",
    }
    kwargs: dict[str, Any] = {names[name]: value for name, value in options.items()}
    if base_url is not None:
        kwargs["base_url"] = base_url
    seam = client_spec.get("seams", {})
    logger: ThrowingLogger | None = None
    if seam.get("logger") == "throwing":
        logger = ThrowingLogger("alsoasked.conformance.throwing")
        kwargs["logger"] = logger
    if transport is None:
        transport = InProcessTransport(
            scenario, clock, base_path=base_path(base_url or "http://127.0.0.1/v1.1")
        )
    cls = alsoasked.AsyncAlsoAskedClient if async_client else AlsoAskedClient
    http = make_http(scenario, transport, async_client=async_client)
    construct = client_spec.get("construct")
    # A scenario with a real-time ceiling runs on the SDK's own HTTP client, which holds the total.
    injected = None if own_http else cast("Any", http)
    if construct == "fromEnv":
        previous = {
            name: os.environ.get(name) for name in ("ALSOASKED_API_KEY", "ALSOASKED_BASE_URL")
        }
        os.environ["ALSOASKED_API_KEY"] = key
        env_base_url = client_spec.get("env", {}).get("ALSOASKED_BASE_URL")
        if env_base_url:
            env_base_url = env_base_url.replace("$mockBaseUrl", "http://127.0.0.1/s/inprocess/v1.1")
            env_base_url = env_base_url.replace("$mockSessionUrl", "http://127.0.0.1/s/inprocess")
            os.environ["ALSOASKED_BASE_URL"] = env_base_url
        else:
            os.environ.pop("ALSOASKED_BASE_URL", None)
        try:
            env_kwargs = {k: v for k, v in kwargs.items() if k != "base_url"}
            if explicit_base:
                env_kwargs["base_url"] = base_url
            client = (
                cls.from_env(**env_kwargs)
                if injected is None
                else cls.from_env(http_client=injected, **env_kwargs)
            )
        finally:
            for name, value in previous.items():
                if value is None:
                    os.environ.pop(name, None)
                else:
                    os.environ[name] = value
    else:
        client = (
            cls(key, **kwargs) if injected is None else cls(key, http_client=injected, **kwargs)
        )
    client._transport.clock = cast("Any", clock)
    client._transport.random = sequence(scenario.get("random", [0]))
    object.__setattr__(client, "_conformance_logger", logger)
    if isinstance(transport, InProcessTransport):
        original_build_request = http.build_request

        def build_request(*args: Any, **kwargs: Any) -> httpx2.Request:
            built = original_build_request(*args, **kwargs)
            timeout = kwargs.get("timeout")
            if timeout is not None:
                built.extensions["x-alsoasked-time-to-headers"] = getattr(timeout, "read", None)
            return built

        http.build_request = build_request  # type: ignore[method-assign]
    if async_client:

        async def virtual_sleep(seconds: float) -> None:
            clock.sleep(seconds)

        client._transport._async_sleep_seam = virtual_sleep
    keys = scenario.get("keys")
    client._transport.key_factory = KeySeam(keys)
    if "bodyInactivityLimit" in seam:
        client._transport.set_body_inactivity_limit(duration_seconds(seam["bodyInactivityLimit"]))
    return client, transport if isinstance(transport, InProcessTransport) else None
