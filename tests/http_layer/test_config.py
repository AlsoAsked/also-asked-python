"""Configuration and argument validation tests."""

from __future__ import annotations

import platform
from typing import Any, cast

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
    assert validate_coordinates(None) is None


def test_new_idempotency_key_uses_the_key_factory() -> None:
    first = "1f3b3bb6-1b7b-4b2d-9a4d-1bb5f7f0c0f1"
    generated = Transport(config(), key_factory=lambda: first)
    assert generated.new_idempotency_key() == first


def test_runtime_user_agent_names_the_interpreter() -> None:
    assert _runtime_user_agent().startswith("also-asked-python/")
    assert platform.python_version() in _runtime_user_agent()
