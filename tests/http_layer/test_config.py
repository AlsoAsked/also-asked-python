"""Configuration and argument validation tests."""

from __future__ import annotations

import platform
from decimal import Decimal
from typing import Any, cast

import httpx2
import pytest
from transport_support import KEY, config

import alsoasked
from alsoasked import Coordinates
from alsoasked._config import (
    _runtime_user_agent,
    make_config,
    validate_base_url,
    validate_coordinates,
    validate_idempotency_key,
    validate_search_id,
    validate_terms,
)
from alsoasked._errors import (
    ConfigurationError,
)
from alsoasked._transport import Transport


def test_base_url_validation_edges() -> None:
    for bad in ("", "   ", "not a url", "ftp://example.com/v1.1", "https://example.com"):
        with pytest.raises(ConfigurationError):
            validate_base_url(bad)
    with pytest.raises(ConfigurationError):
        validate_base_url("https://example.com:99999/v1.1")
    for empty_port in ("https://example.com:/v1.1", "http://127.0.0.1:/v1.1", "http://[::1]:/v1.1"):
        with pytest.raises(ConfigurationError, match="port is empty"):
            validate_base_url(empty_port)
    with pytest.raises(ConfigurationError):
        validate_base_url("http://example.com/v1.1")
    assert validate_base_url("http://localhost:8080/v1.1/") == "http://localhost:8080/v1.1"
    assert validate_base_url("http://127.0.0.1/v1.1") == "http://127.0.0.1/v1.1"
    assert validate_base_url("http://[::1]/v1.1") == "http://[::1]/v1.1"
    assert validate_base_url("https://example.com/v1.1/") == "https://example.com/v1.1"


def test_make_config_and_argument_validation() -> None:
    for key in ("", "bad\nkey"):
        with pytest.raises(ConfigurationError):
            make_config(
                key,
                environment=None,
                base_url=None,
                request_timeout=None,
                max_retries=2,
                max_retry_wait=60,
                user_agent_suffix=None,
            )
    assert (
        make_config(
            KEY,
            environment="sandbox",
            base_url=None,
            request_timeout=3,
            max_retries=2,
            max_retry_wait=60,
            user_agent_suffix="app",
        ).base_url
        == "https://sandbox.alsoaskedapi.com/v1.1"
    )
    assert (
        make_config(
            "unknown",
            environment=None,
            base_url="https://example.com/v1.1",
            request_timeout=None,
            max_retries=2,
            max_retry_wait=60,
            user_agent_suffix=None,
        ).environment
        is None
    )
    for kwargs in (
        {"environment": "staging"},
        {"environment": "live"},
        {"base_url": "https://example.com", "environment": "live"},
        {"request_timeout": -1},
        {"request_timeout": 0},
        {"request_timeout": float("nan")},
        {"request_timeout": float("inf")},
        {"max_retries": -1},
        {"max_retry_wait": -1},
        {"user_agent_suffix": "bad\n"},
    ):
        options: dict[str, object] = {
            "environment": None,
            "base_url": "https://example.com/v1.1",
            "request_timeout": None,
            "max_retries": 2,
            "max_retry_wait": 60,
            "user_agent_suffix": None,
        }
        options.update(kwargs)
        with pytest.raises(ConfigurationError):
            make_config(KEY, **options)  # type: ignore[arg-type]
    with pytest.raises(alsoasked.InvalidArgumentError):
        validate_terms([])
    with pytest.raises(alsoasked.InvalidArgumentError):
        validate_terms(cast("Any", {"a"}))
    with pytest.raises(alsoasked.InvalidArgumentError):
        validate_terms(cast("Any", frozenset({"a"})))
    with pytest.raises(alsoasked.InvalidArgumentError):
        validate_terms(cast("Any", [b"a"]))
    with pytest.raises(alsoasked.InvalidArgumentError):
        validate_terms(cast("Any", [1]))
    for bad_key in ("not a key", 'bad"key', "bad,key", "bad\\key", "", "x" * 256):
        with pytest.raises(alsoasked.InvalidArgumentError):
            validate_idempotency_key(bad_key)
    assert validate_idempotency_key("not-a-uuid") == "not-a-uuid"
    assert validate_idempotency_key("x" * 255) == "x" * 255
    for bad_id in ("", ".x", "../account", "a b"):
        with pytest.raises(alsoasked.InvalidArgumentError):
            validate_search_id(bad_id)
    assert validate_search_id("abc123") == "abc123"
    with pytest.raises(alsoasked.InvalidArgumentError):
        validate_coordinates(Coordinates(latitude=float("inf"), longitude=0))
    with pytest.raises(alsoasked.InvalidArgumentError):
        validate_coordinates(cast("Coordinates", cast("object", {"latitude": 1, "longitude": 2})))
    assert validate_coordinates(None) is None


def test_new_idempotency_key_uses_the_key_factory() -> None:
    first = "1f3b3bb6-1b7b-4b2d-9a4d-1bb5f7f0c0f1"
    generated = Transport(config(), key_factory=lambda: first)
    assert generated.new_idempotency_key() == first


def test_runtime_user_agent_names_the_interpreter() -> None:
    assert _runtime_user_agent().startswith("also-asked-python/")
    assert platform.python_version() in _runtime_user_agent()


def _recording_client(log: list[httpx2.Request]) -> alsoasked.AlsoAskedClient:
    def handler(request: httpx2.Request) -> httpx2.Response:
        log.append(request)
        return httpx2.Response(200, json={})

    return alsoasked.AlsoAskedClient(
        KEY,
        base_url="http://127.0.0.1:9/v1.1",
        http_client=httpx2.Client(transport=httpx2.MockTransport(handler)),
    )


def test_non_ascii_credentials_are_rejected_without_echoing_the_key() -> None:
    secret = "aa-sandbox-\u200b" + "0" * 32
    with pytest.raises(ConfigurationError) as caught:
        alsoasked.AlsoAskedClient(secret)
    assert secret not in str(caught.value)
    with pytest.raises(ConfigurationError):
        alsoasked.AlsoAskedClient("aa-sandbox-" + "é" * 32)
    with pytest.raises(ConfigurationError):
        alsoasked.AlsoAskedClient(KEY, user_agent_suffix="é")


def test_option_types_are_validated() -> None:
    for options in (
        {"max_retries": 2.5},
        {"max_retries": "3"},
        {"request_timeout": "5"},
        {"max_retry_wait": "5"},
    ):
        with pytest.raises(ConfigurationError):
            alsoasked.AlsoAskedClient(KEY, **options)
    with pytest.raises(ConfigurationError):
        alsoasked.AlsoAskedClient(cast("str", cast("object", b"aa-sandbox-" + b"0" * 32)))


@pytest.mark.parametrize(
    "url",
    [
        "https://example.com/v1.1?x=1",
        "https://example.com/v1.1#frag",
        "https://user:pw@example.com/v1.1",
        "https://exa mple.com/v1.1",
        "https://example.com//",
        "https://example.com/v1.1//",
        "https://example.com//v1.1",
    ],
)
def test_base_url_rejects_malformed_forms(url: str) -> None:
    with pytest.raises(ConfigurationError):
        validate_base_url(url)


@pytest.mark.parametrize(
    "url",
    [
        "https://example.com/v1.1/..",
        "https://example.com/v1.1/.",
        "https://example.com/v1.1/./gateway",
        "https://example.com/v1.1/../gateway",
        "https://example.com/v1.1/%2e%2e",
        "https://example.com/v1.1/%2E%2E/gateway",
        "https://example.com/v1.1/%2e",
        "https://example.com/v1.1/%2E/gateway",
        "https://example.com/v1.1/.%2e/gateway",
        "https://example.com/v1.1\\gateway",
        "https://example.com\\v1.1",
        "https://example.com/v1.1/a\\b",
        "https://example.com/v1\t.1",
        "https://example.com/v1.1/a b",
        "https://example.com/v1.1/\x00",
        "https://example.com/v1.1/\x1f",
    ],
)
def test_base_url_rejects_dot_segments_backslashes_and_controls(url: str) -> None:
    with pytest.raises(ConfigurationError):
        validate_base_url(url)


def test_base_url_allows_a_dot_inside_a_segment() -> None:
    assert validate_base_url("https://example.com/v1.1/a.b") == "https://example.com/v1.1/a.b"


def test_a_non_string_base_url_is_a_configuration_error() -> None:
    with pytest.raises(ConfigurationError):
        validate_base_url(cast("str", cast("object", None)))


def test_local_failures_are_not_retried_or_reported_as_network_failures() -> None:
    log: list[httpx2.Request] = []
    client = _recording_client(log)
    with pytest.raises(alsoasked.InvalidArgumentError):
        client.perform_search(
            ["a"],
            coordinates=alsoasked.Coordinates(
                latitude=cast("float", cast("object", Decimal("1.5"))),
                longitude=cast("float", cast("object", Decimal("2.5"))),
            ),
        )
    client._http.close()
    with pytest.raises(alsoasked.ConfigurationError, match="closed"):
        client.get_account()
    with pytest.raises(alsoasked.ConfigurationError, match="closed"):
        client.perform_search(["a"])
    assert log == []


@pytest.mark.parametrize(
    ("options", "argument"),
    [
        ({"terms": "a\ud800"}, "terms"),
        ({"terms": ["a", "b\udfff"]}, "terms"),
        ({"terms": "a", "language": object()}, "language"),
        ({"terms": "a", "region": 5}, "region"),
        ({"terms": "a", "fresh": "yes"}, "fresh"),
        ({"terms": "a", "wait_timeout": "5"}, "wait_timeout"),
        ({"terms": "a", "wait_timeout": float("nan")}, "wait_timeout"),
        ({"terms": "a", "deadline": "1"}, "deadline"),
        ({"terms": "a", "deadline": -1}, "deadline"),
        ({"terms": "a", "idempotency_key": 5}, "idempotency_key"),
        ({"terms": "a", "coordinates": {"latitude": 1, "longitude": 2}}, "coordinates"),
    ],
)
def test_call_arguments_are_validated_before_anything_is_sent(
    options: dict[str, object], argument: str
) -> None:
    log: list[httpx2.Request] = []
    client = _recording_client(log)
    with pytest.raises(alsoasked.InvalidArgumentError) as caught:
        client.perform_search(**options)  # type: ignore[arg-type]
    assert caught.value.argument == argument
    assert log == []


def test_ids_and_durations_of_the_wrong_type_are_invalid_arguments() -> None:
    client = _recording_client([])
    with pytest.raises(alsoasked.InvalidArgumentError):
        client.get_search(cast("str", cast("object", 5)))
    with pytest.raises(alsoasked.InvalidArgumentError):
        client.wait_for_search("abc123", wait_timeout=cast("float", cast("object", "5")))
    with pytest.raises(alsoasked.InvalidArgumentError):
        client.get_account(deadline=cast("float", cast("object", "1")))


def test_depth_page_and_count_must_be_integers() -> None:
    client = _recording_client([])
    with pytest.raises(alsoasked.InvalidArgumentError) as depth:
        client.perform_search("a", depth=cast("int", cast("object", "2")))
    assert depth.value.argument == "depth"
    with pytest.raises(alsoasked.InvalidArgumentError) as page:
        client.list_searches(page=cast("int", cast("object", "1")))
    assert page.value.argument == "page"
    with pytest.raises(alsoasked.InvalidArgumentError) as count:
        client.list_searches(count=cast("int", cast("object", 1.5)))
    assert count.value.argument == "count"
