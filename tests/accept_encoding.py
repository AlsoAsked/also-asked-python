"""The content encodings this runtime asks for, and a zstd compressor for test bodies.

httpx2 builds its Accept-Encoding header from the decoders it can import, so what a test runtime
asks for depends on its Python version and its installed packages. Tests gate on what is asked for,
as the API does: the HTTP stack negotiates and decodes, and a gate on the SDK's side can't fail.
"""

from __future__ import annotations

import importlib
from typing import TYPE_CHECKING, cast

import httpx2

if TYPE_CHECKING:
    from collections.abc import Callable


def asked_for() -> list[str]:
    """Return the encodings in the Accept-Encoding header of the HTTP client the SDK creates."""
    with httpx2.Client() as client:
        header = client.headers.get("Accept-Encoding", "")
    return [name.strip() for name in header.split(",") if name.strip()]


def zstd_compress() -> Callable[[bytes], bytes] | None:
    """Return the compress function of a zstd module that httpx2 decodes with, if installed."""
    for name in ("compression.zstd", "backports.zstd"):
        try:
            module = importlib.import_module(name)
        except ImportError:
            continue
        return cast("Callable[[bytes], bytes]", module.compress)
    return None
