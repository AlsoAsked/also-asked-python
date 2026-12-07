import dataclasses
import inspect
from collections.abc import Callable
from typing import cast

import pytest

import alsoasked
import alsoasked.testing
from alsoasked import (
    AlsoAskedClient,
    AsyncAlsoAskedClient,
    Query,
    Result,
    Search,
    SearchSummary,
)


def member(owner: type, name: str) -> Callable[..., object]:
    """Return a class's method, typed for inspect."""
    return cast("Callable[..., object]", getattr(owner, name))


def static_member(owner: type, name: str) -> object:
    """Return a class attribute without running descriptors."""
    return cast("object", inspect.getattr_static(owner, name))


EXPORTED: list[object] = [cast("object", getattr(alsoasked, name)) for name in alsoasked.__all__]
MODELS: list[type] = [
    value for value in EXPORTED if isinstance(value, type) and dataclasses.is_dataclass(value)
]

HELPER_PROPERTIES = [
    (Search, "is_complete"),
    (Search, "is_deleted"),
    (SearchSummary, "is_deleted"),
    (Query, "is_success"),
]

OPERATIONS = [
    "get_account",
    "list_searches",
    "iterate_searches",
    "get_search",
    "delete_search",
    "perform_search",
    "start_search",
    "wait_for_search",
]


@pytest.mark.parametrize(("model", "name"), HELPER_PROPERTIES)
def test_helpers_are_properties(model: type, name: str) -> None:
    # A bound method is always truthy, so `if search.is_complete:` would treat a running search
    # as complete if the helper were a method (plan section 2.1).
    assert isinstance(static_member(model, name), property)


@pytest.mark.parametrize("model", [Search, Query, Result])
def test_results_depth_first_is_a_method(model: type) -> None:
    assert inspect.isfunction(static_member(model, "results_depth_first"))


@pytest.mark.parametrize("model", MODELS)
def test_models_are_frozen_slotted_keyword_only(model: type) -> None:
    params = cast("object", vars(model)["__dataclass_params__"])
    assert "frozen=True" in repr(params)
    assert "__slots__" in vars(model)
    fields = dataclasses.fields(model)  # ty: ignore[invalid-argument-type]
    assert all(field.kw_only for field in fields)


def test_every_exported_name_resolves() -> None:
    assert len(MODELS) == 12
    assert all(value is not None for value in EXPORTED)
    for name in alsoasked.testing.__all__:
        assert cast("object", getattr(alsoasked.testing, name)) is not None


@pytest.mark.parametrize("client", [AlsoAskedClient, AsyncAlsoAskedClient])
def test_options_are_keyword_only(client: type) -> None:
    for name in ["__init__", "from_env", *OPERATIONS]:
        for parameter in inspect.signature(member(client, name)).parameters.values():
            if parameter.name in {"self", "api_key", "terms", "search_id"}:
                continue
            assert parameter.kind is inspect.Parameter.KEYWORD_ONLY, (name, parameter.name)


def test_deadline_is_on_the_sync_client_only() -> None:
    for name in OPERATIONS:
        assert "deadline" in inspect.signature(member(AlsoAskedClient, name)).parameters
        assert "deadline" not in inspect.signature(member(AsyncAlsoAskedClient, name)).parameters


def test_async_operations_are_coroutines() -> None:
    for name in OPERATIONS:
        is_coroutine = inspect.iscoroutinefunction(member(AsyncAlsoAskedClient, name))
        assert is_coroutine is (name != "iterate_searches"), name


def test_clients_construct_with_a_sandbox_key() -> None:
    assert (
        AlsoAskedClient("aa-sandbox-0000", environment=alsoasked.Environment.SANDBOX).environment
        is alsoasked.Environment.SANDBOX
    )
    with pytest.raises(alsoasked.ConfigurationError):
        _ = alsoasked.verify_webhook(b"{}", {}, "")
    headers = alsoasked.testing.sign_webhook_for_testing(
        alsoasked.testing.SAMPLE_WEBHOOK_BODY, "k", 0
    )
    assert set(headers) == {"x-alsoasked-signature", "x-alsoasked-timestamp"}


@pytest.mark.anyio
async def test_async_client_constructs_with_a_sandbox_key() -> None:
    client = AsyncAlsoAskedClient("aa-sandbox-0000", environment=alsoasked.Environment.SANDBOX)
    assert client.environment is alsoasked.Environment.SANDBOX


@pytest.mark.parametrize(
    ("constant", "raw"),
    [
        (alsoasked.SearchStatus.SUCCESS, "success"),
        (alsoasked.Language.ZH_CN, "zh-CN"),
        (alsoasked.Region.GB, "gb"),
        (alsoasked.WebhookFormat.V1_1, "v1.1"),
    ],
)
def test_open_enums_compare_with_raw_strings(constant: str, raw: str) -> None:
    assert constant == raw
