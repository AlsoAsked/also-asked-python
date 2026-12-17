"""Use the conformance repository's central observation checker through its ``--serve`` mode.

The runner only drives the SDK and records raw observations. This module keeps one standard-library
``conformance/tools/check_observations.py --serve --language python`` subprocess alive and sends
it JSON-line requests, so the runner needs no private checker imports.
"""

from __future__ import annotations

import atexit
import json
import subprocess
import sys
import threading
from typing import Any, cast

from conformance_support.scenarios import CONFORMANCE

FORMAT = "also-asked-observations/1"
SCRIPT = CONFORMANCE / "tools" / "check_observations.py"

_lock = threading.Lock()
_process: subprocess.Popen[str] | None = None


def _start() -> subprocess.Popen[str]:
    global _process  # noqa: PLW0603
    if _process is None or _process.poll() is not None:
        _process = subprocess.Popen(
            [sys.executable, str(SCRIPT), "--serve", "--language", "python"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            encoding="utf-8",
            bufsize=1,
        )
    return _process


def _stop() -> None:
    global _process  # noqa: PLW0603
    process = _process
    _process = None
    if process is None:
        return
    try:
        if process.poll() is None and process.stdin is not None:
            process.stdin.write(json.dumps({"op": "quit"}) + "\n")
            process.stdin.flush()
            process.stdin.close()
        process.wait(timeout=5)
    except (OSError, subprocess.TimeoutExpired):
        process.kill()
        process.wait(timeout=5)
    finally:
        if process.stdout is not None:
            process.stdout.close()


atexit.register(_stop)


def close() -> None:
    """Stop the checker subprocess, if one is running."""
    with _lock:
        _stop()


def _request(payload: dict[str, object]) -> object:
    with _lock:
        process = _start()
        assert process.stdin is not None and process.stdout is not None
        try:
            process.stdin.write(json.dumps(payload, ensure_ascii=False) + "\n")
            process.stdin.flush()
            line = process.stdout.readline()
        except (BrokenPipeError, OSError) as exc:
            _stop()
            msg = f"the conformance checker stopped: {exc}"
            raise RuntimeError(msg) from exc
        if not line:
            _stop()
            msg = "the conformance checker closed its output"
            raise RuntimeError(msg)
        answer = cast("object", json.loads(line))
    if isinstance(answer, dict) and "error" in answer:
        msg = f"the conformance checker failed: {answer['error']}"
        raise RuntimeError(msg)
    return answer


def result_for_scenario(scenario: dict[str, Any], observation: dict[str, Any]) -> dict[str, Any]:
    """Return the result entry the central checker gives one scenario observation."""
    answer = _request({"op": "scenario", "scenario": scenario, "observation": observation})
    return cast("dict[str, Any]", answer)


def result_for_vector(name: str, observation: dict[str, Any]) -> dict[str, Any]:
    """Return the result entry the central checker gives one webhook vector observation."""
    answer = _request({"op": "vector", "name": name, "observation": observation})
    return cast("dict[str, Any]", answer)


def checker_vectors() -> list[object]:
    """Return the central checker's checker-vector problems."""
    answer = _request({"op": "vectors"})
    return cast("list[object]", answer)


def check_document(document: dict[str, Any]) -> dict[str, Any]:
    """Return the results document for one raw-observations document."""
    answer = _request({"op": "document", "document": document})
    return cast("dict[str, Any]", answer)
