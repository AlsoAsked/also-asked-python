"""Builders the transport tests share."""

from __future__ import annotations

from alsoasked._config import (
    ClientConfig,
)
from alsoasked._enums import Environment
from alsoasked._response import Response
from alsoasked._transport import Transport

KEY = "aa-sandbox-0000000000000000"


def response(
    status: int = 200,
    *,
    headers: dict[str, str] | None = None,
    body: bytes = b"{}",
    method: str = "GET",
    path: str = "/account",
) -> Response:
    return Response(
        status=status,
        headers=list((headers or {}).items()),
        body=body,
        arrived_at=1_796_000_000.0,
    )


def config(**overrides: object) -> ClientConfig:
    values: dict[str, object] = {
        "api_key": KEY,
        "environment": Environment.SANDBOX,
        "base_url": "https://example.invalid/v1.1",
        "request_timeout": 5.0,
        "max_retries": 2,
        "max_retry_wait": 60.0,
        "user_agent_suffix": None,
        "user_agent": "alsoasked-test",
    }
    values.update(overrides)
    return ClientConfig(**values)  # type: ignore[arg-type]


def transport(**overrides: object) -> Transport:
    return Transport(config(**overrides))


async def record_sleep(target: list[float], seconds: float) -> None:
    target.append(seconds)
