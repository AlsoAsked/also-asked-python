"""SDK-value and error serialisation forms the central checker's expectations need.

The comparisons themselves live in the conformance repository's
``tools/check_observations.py``; this module only turns a Python value or error into the raw
string and serialised forms that document records.
"""

from __future__ import annotations

import json
import pickle
import traceback
from typing import Any

from conformance_support.normalise import normalise_error


def _json_form(value: object) -> list[str]:
    """Return the JSON text of a value, or the failure text if it can't be serialised."""
    try:
        return [json.dumps(value, default=str)]
    except Exception as error:
        return [f"json failed: {error!r}"]


def _local_forms(value: object, seen: set[int]) -> list[str]:
    """Return the string, debug, vars and JSON forms of one value."""
    forms = [str(value), repr(value)]
    try:
        attributes = vars(value)
    except TypeError:
        attributes = None
    if attributes is not None:
        forms.append(repr(attributes))
        forms.extend(_json_form(attributes))
    forms.extend(_json_form(value))
    if isinstance(value, BaseException):
        forms.append("".join(traceback.format_exception(value)))
        forms.append(repr(value.args))
        forms.extend(_json_form(value.args))
        for linked in (value.__cause__, value.__context__):
            if linked is not None:
                forms.extend(_string_forms(linked, seen))
    return forms


def _string_forms(value: object, seen: set[int]) -> list[str]:
    """Return every form of a value, including its raw pickle bytes and restored state."""
    identity = id(value)
    if identity in seen:
        return []
    seen.add(identity)
    forms = _local_forms(value, seen)
    try:
        serialised = pickle.dumps(value)
    except Exception as error:
        forms.append(f"pickle failed: {error!r}")
    else:
        forms.append(serialised.decode("utf-8", errors="replace"))
        forms.append(serialised.decode("latin-1"))
        try:
            restored = pickle.loads(serialised)  # noqa: S301 - the runner's own value
        except Exception as error:
            forms.append(f"unpickle failed: {error!r}")
        else:
            restored_identity = id(restored)
            if restored_identity not in seen:
                seen.add(restored_identity)
                forms.extend(_local_forms(restored, seen))
    return forms


def string_forms(value: object) -> list[str]:
    """Return every string form of a value or an error that a secret must stay out of."""
    return _string_forms(value, set())


def display_forms(value: object) -> list[str]:
    """Return the string, debug and repr forms a ``stringFormsOmit`` expectation checks."""
    forms = [str(value), repr(value)]
    if isinstance(value, BaseException):
        forms.append("".join(traceback.format_exception(value)))
    return forms


def serialised_fields(error: BaseException) -> list[str]:
    """Return the error's non-null concept fields after a ``pickle`` round trip."""
    restored = pickle.loads(pickle.dumps(error))  # noqa: S301 - the runner's own error
    fields: dict[str, Any] = normalise_error(restored)
    fields["cause"] = restored.__cause__
    return [name for name, value in fields.items() if value is not None]
