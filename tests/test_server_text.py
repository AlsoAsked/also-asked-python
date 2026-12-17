"""Server-supplied response text is returned as received; SDK text never leaks a key."""

from __future__ import annotations

import pickle
import traceback
from typing import TYPE_CHECKING

import httpx2
import pytest
from conformance_support.checks import string_forms

import alsoasked

if TYPE_CHECKING:
    from collections.abc import Callable

KEY = "aa-sandbox-" + "0" * 32
SEARCH_ID = "k3N8y7xBDvJMlXgY6JpzKr14jGZamoQg"


def client(
    handler: Callable[[httpx2.Request], httpx2.Response],
    *,
    key: str = KEY,
    max_retries: int = 0,
) -> alsoasked.AlsoAskedClient:
    return alsoasked.AlsoAskedClient(
        key,
        base_url="https://api.example.test/v1.1",
        http_client=httpx2.Client(transport=httpx2.MockTransport(handler)),
        max_retries=max_retries,
    )


def assert_no_key(error: BaseException, key: str = KEY) -> None:
    forms = [
        str(error),
        repr(error),
        repr(vars(error)),
        pickle.dumps(error).decode("utf-8", errors="replace"),
        "".join(traceback.format_exception(error)),
        *string_forms(error),
    ]
    for form in forms:
        assert key not in form, form


def test_a_typed_message_that_echoes_the_key_is_returned_as_received() -> None:
    def handler(_request: httpx2.Request) -> httpx2.Response:
        message = f"Invalid API key {KEY}."
        return httpx2.Response(403, json={"status": "invalid_api_key", "message": message})

    with pytest.raises(alsoasked.AuthenticationError) as caught:
        _ = client(handler).get_search(SEARCH_ID)
    assert caught.value.message.startswith(f"Invalid API key {KEY}.")
    assert caught.value.type == "invalid_api_key"


@pytest.mark.anyio
async def test_the_async_typed_message_is_returned_as_received() -> None:
    async def handler(_request: httpx2.Request) -> httpx2.Response:
        message = f"Invalid API key {KEY}."
        return httpx2.Response(403, json={"status": "invalid_api_key", "message": message})

    http = httpx2.AsyncClient(transport=httpx2.MockTransport(handler))
    async_client = alsoasked.AsyncAlsoAskedClient(
        KEY,
        base_url="https://api.example.test/v1.1",
        http_client=http,
        max_retries=0,
    )
    with pytest.raises(alsoasked.AuthenticationError) as caught:
        _ = await async_client.get_search(SEARCH_ID)
    assert caught.value.message.startswith(f"Invalid API key {KEY}.")
    await http.aclose()


def test_untyped_messages_html_excerpt_and_repeated_key_return_as_received() -> None:
    def json_handler(_request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(403, json={"message": f"blocked {KEY}"})

    with pytest.raises(alsoasked.APIError) as caught:
        _ = client(json_handler).get_search(SEARCH_ID)
    assert f"blocked {KEY}" in caught.value.message

    html = f"<html><body>Bad gateway for X-Api-Key: {KEY}</body></html>".encode()

    def html_handler(_request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(502, content=html)

    with pytest.raises(alsoasked.APIError) as caught_html:
        _ = client(html_handler).get_search(SEARCH_ID)
    assert caught_html.value.body_excerpt == html.decode()
    assert "[redacted]" not in (caught_html.value.body_excerpt or "")

    repeated = ("12345" + KEY * 60).encode()

    def repeated_handler(_request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(502, content=repeated)

    with pytest.raises(alsoasked.APIError) as caught_repeated:
        _ = client(repeated_handler).get_search(SEARCH_ID)
    excerpt = caught_repeated.value.body_excerpt or ""
    assert excerpt.startswith("12345" + KEY)
    assert "[redacted]" not in excerpt


def test_a_plain_body_is_left_as_it_is() -> None:
    def handler(_request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(502, content=b"<html>Bad gateway</html>")

    with pytest.raises(alsoasked.APIError) as caught:
        _ = client(handler).get_search(SEARCH_ID)
    assert caught.value.body_excerpt == "<html>Bad gateway</html>"


def test_a_key_in_a_redirect_location_is_returned_as_received() -> None:
    location = f"https://elsewhere.example/?k={KEY}"

    def handler(_request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(302, headers={"Location": location})

    with pytest.raises(alsoasked.UnexpectedResponseError) as caught:
        _ = client(handler).get_search(SEARCH_ID)
    assert location in caught.value.message
    assert caught.value.location == location


def test_field_errors_allow_type_headers_and_content_type_return_as_received() -> None:
    def validation(_request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(
            422,
            json={
                "status": "validation",
                "message": "bad",
                "errors": [{"field": KEY, "message": f"no {KEY}"}],
            },
        )

    with pytest.raises(alsoasked.ValidationError) as caught:
        _ = client(validation).get_search(SEARCH_ID)
    field = caught.value.field_errors[0]
    assert field.field == KEY
    assert field.message == f"no {KEY}"

    def method_not_allowed(_request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(
            405,
            json={"status": "method_not_allowed", "message": "no"},
            headers={"Allow": f"GET, {KEY}"},
        )

    with pytest.raises(alsoasked.MethodNotAllowedError) as caught_allow:
        _ = client(method_not_allowed).get_search(SEARCH_ID)
    assert caught_allow.value.allow == f"GET, {KEY}"

    def error_type(_request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(403, json={"status": KEY, "message": "x"})

    with pytest.raises(alsoasked.APIError) as caught_type:
        _ = client(error_type).get_search(SEARCH_ID)
    assert caught_type.value.type == KEY

    def content_type(_request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(
            502,
            content=b"bad gateway",
            headers={"Content-Type": f"text/html; key={KEY}"},
        )

    with pytest.raises(alsoasked.APIError) as caught_content_type:
        _ = client(content_type).get_search(SEARCH_ID)
    assert caught_content_type.value.content_type == f"text/html; key={KEY}"
    assert f"text/html; key={KEY}" in caught_content_type.value.message


def test_cloudflare_and_request_ids_return_as_received() -> None:
    def cloudflare(_request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(
            502,
            json={
                "status": 502,
                "error_code": f"E{KEY}",
                "ray_id": f"ray-{KEY}",
            },
        )

    with pytest.raises(alsoasked.APIError) as caught:
        _ = client(cloudflare).get_search(SEARCH_ID)
    assert f"Cloudflare returned error E{KEY} (502). Ray ID ray-{KEY}." in caught.value.message
    assert caught.value.ray_id == f"ray-{KEY}"

    def headers(_request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(
            500,
            content=b"x",
            headers={
                "X-Request-Id": f"req-{KEY}",
                "CF-Ray": f"ray-{KEY}",
            },
        )

    with pytest.raises(alsoasked.APIError) as caught_headers:
        _ = client(headers).get_search(SEARCH_ID)
    assert caught_headers.value.request_id == f"req-{KEY}"
    assert caught_headers.value.ray_id == f"ray-{KEY}"
    assert caught_headers.value.request_ids == (f"req-{KEY}",)
    assert caught_headers.value.ray_ids == (f"ray-{KEY}",)


def test_an_unsupported_encoding_and_decode_failure_return_as_received() -> None:
    encoding_value = f"bad-{KEY}"

    def encoding(_request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(
            200,
            content=b"{}",
            headers={"Content-Encoding": encoding_value},
        )

    with pytest.raises(alsoasked.UnexpectedResponseError) as caught:
        _ = client(encoding).get_account()
    assert encoding_value in caught.value.message

    def decode_failure(_request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(200, content=f"not json {KEY}".encode())

    with pytest.raises(alsoasked.UnexpectedResponseError) as caught_decode:
        _ = client(decode_failure).get_account()
    assert caught_decode.value.body_excerpt == f"not json {KEY}"


def test_the_key_is_absent_from_sdk_messages_client_forms_and_transport_causes() -> None:
    def handler(_request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(
            403,
            json={
                "status": "invalid_api_key",
                "message": "The API key provided is invalid.",
            },
        )

    sdk = client(handler)
    for form in (str(sdk), repr(sdk), repr(vars(sdk)), *string_forms(sdk)):
        assert KEY not in form, form
    with pytest.raises(alsoasked.AuthenticationError) as caught:
        _ = sdk.get_search(SEARCH_ID)
    assert_no_key(caught.value)

    def reset(request: httpx2.Request) -> httpx2.Response:
        raise httpx2.ConnectError(f"failed for X-Api-Key: {KEY}", request=request)

    with pytest.raises(alsoasked.APIConnectionError) as transport_error:
        _ = client(reset).get_account()
    assert_no_key(transport_error.value)
    assert transport_error.value.__cause__ is not None
    assert "X-Api-Key" in str(transport_error.value.__cause__)
    assert "[redacted]" in str(transport_error.value.__cause__)
    assert KEY not in repr(transport_error.value.__cause__)
    assert KEY not in str(transport_error.value.__cause__)
    assert KEY not in pickle.dumps(transport_error.value).decode("utf-8", errors="replace")


def test_a_short_key_does_not_mangle_the_sdks_own_message_text() -> None:
    def reset(request: httpx2.Request) -> httpx2.Response:
        raise httpx2.ConnectError("Connection reset.", request=request)

    with pytest.raises(alsoasked.SearchOutcomeUnknownError) as caught:
        _ = client(reset, key="k").perform_search("beans")
    assert "perform_search(terms, idempotency_key=" in caught.value.message
    assert "[redacted]" not in caught.value.message


@pytest.mark.parametrize("key", ["1", "a"])
def test_a_short_key_leaves_success_values_and_metadata_unchanged(key: str) -> None:
    body = {
        "id": "abc123",
        "language": "en",
        "region": "gb",
        "status": "success",
        "deleted": False,
        "depth": 2,
        "cached": False,
        "created_at": "2026-12-01T12:00:00+00:00",
        "updated_at": "2026-12-01T12:00:00+00:00",
        "cached_at": None,
        "queries": [
            {
                "term": f"term {key}",
                "status": "success",
                "language_fallback": False,
                "region_fallback": False,
                "results": [
                    {
                        "question": f"question {key}",
                        "position": [1],
                        "answer_excerpt": f"answer {key}",
                        "answer_href": "https://example.test/r1",
                        "answer_page_title": f"title {key}",
                        "ai_overview": False,
                        "ai_overview_hrefs": [f"href {key}"],
                        "ai_overview_page_titles": [f"page {key}"],
                        "results": [],
                    }
                ],
            }
        ],
    }

    def handler(_request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(
            200,
            json=body,
            headers={
                "X-Request-Id": f"req-{key}",
                "CF-Ray": f"ray-{key}",
                "X-AlsoAsked-Credits": "7",
            },
        )

    search = client(handler, key=key).get_search(SEARCH_ID)
    assert search.queries[0].term == f"term {key}"
    assert search.queries[0].results[0].question == f"question {key}"
    assert search.queries[0].results[0].ai_overview_hrefs == (f"href {key}",)
    assert search.meta is not None
    assert search.meta.request_id == f"req-{key}"
    assert search.meta.ray_id == f"ray-{key}"
    assert search.meta.credits == 7
    assert "[redacted]" not in repr(search)
