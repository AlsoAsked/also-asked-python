"""Call the conformance repository's central observation checker.

The runner only drives the SDK and records raw observations; this module loads the shared
``conformance/tools/check_observations.py`` and asks it to turn those observations into the result
entries the results document holds.
"""

from __future__ import annotations

import importlib
import sys
from typing import Any, cast

from conformance_support.scenarios import CONFORMANCE, manifest

_module: Any = None


def module() -> Any:
    """Load and return ``tools.check_observations`` from the conformance submodule."""
    global _module  # noqa: PLW0603
    if _module is None:
        root = str(CONFORMANCE)
        if root not in sys.path:
            sys.path.insert(0, root)
        _module = importlib.import_module("tools.check_observations")
    return _module


def result_for_scenario(scenario: dict[str, Any], observation: dict[str, Any]) -> dict[str, Any]:
    """Return the result entry the central checker gives one scenario observation."""
    return cast(
        "dict[str, Any]",
        module().result_for_scenario(scenario, observation, language="python"),
    )


def result_for_vector(name: str, observation: dict[str, Any]) -> dict[str, Any]:
    """Return the result entry the central checker gives one webhook vector observation."""
    return cast(
        "dict[str, Any]",
        module().result_for_vector(name, observation, language="python"),
    )


def check_document(document: dict[str, Any]) -> dict[str, Any]:
    """Return the results document for one raw-observations document."""
    return cast(
        "dict[str, Any]",
        module().check_document(document, manifest(), "python"),
    )
