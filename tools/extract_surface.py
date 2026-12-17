"""List the SDK's exported names for the conformance names check (CONTRACT.md, "Names").

Usage:
    uv run --locked python tools/extract_surface.py --output .cache/names/surface.json
    python3 conformance/tools/surface.py check --language python --actual .cache/names/surface.json

It imports ``alsoasked`` and ``alsoasked.testing`` and walks the names in their ``__all__`` with
``inspect``: classes (models, enums and errors by kind), their own public members (methods,
properties, dataclass fields, enum members), the constructor of each plain class, every parameter
of every callable (keyword-only parameters as keyword arguments), and each SDK class's SDK parent.
Inherited members aren't listed; the check adds them from ``parents``.
"""

import argparse
import dataclasses
import enum
import importlib
import inspect
import json
import sys
import types
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import cast

MODULES = ["alsoasked", "alsoasked.testing"]
SKIPPED_PARAMETERS = {"self", "cls"}

Entry = dict[str, str | list[str]]


def entry(owner: list[str], symbol: str, kind: str) -> Entry:
    """Return one surface entry."""
    return {"owner": owner, "symbol": symbol, "kind": kind}


def class_kind(cls: type[object]) -> str:
    """Return the names.json kind of an exported class."""
    if issubclass(cls, BaseException):
        return "error class"
    if issubclass(cls, enum.Enum):
        return "enum"
    if dataclasses.is_dataclass(cls):
        return "model"
    return "class"


def arguments(owner: list[str], function: Callable[..., object]) -> list[Entry]:
    """Return an entry per parameter of a callable."""
    entries: list[Entry] = []
    for parameter in inspect.signature(function).parameters.values():
        if parameter.name in SKIPPED_PARAMETERS:
            continue
        keyword = parameter.kind is inspect.Parameter.KEYWORD_ONLY
        entries.append(entry(owner, parameter.name, "keyword argument" if keyword else "parameter"))
    return entries


def member_kind(name: str, value: object) -> str:
    """Return the names.json kind of a class member that isn't a property or a field."""
    if isinstance(value, classmethod):
        return "class method"
    if isinstance(value, staticmethod):
        return "static method"
    if name == "__init__":
        return "constructor"
    if inspect.isfunction(value):
        return "method"
    return "constant"


def class_members(qualified: str, cls: type[object]) -> list[Entry]:
    """Return an entry per public member a class declares itself, with their arguments."""
    owner = [qualified]
    if issubclass(cls, enum.Enum):
        return [entry(owner, name, "enum case") for name in cls.__members__]
    fields: set[str] = set()
    if dataclasses.is_dataclass(cls):
        fields = {field.name for field in dataclasses.fields(cls) if not field.name.startswith("_")}
    entries = [entry(owner, name, "field") for name in sorted(fields)]
    plain = class_kind(cls) == "class"
    own = cast("Mapping[str, object]", vars(cls))
    for name, value in own.items():
        if name in fields or (name.startswith("_") and not (plain and name == "__init__")):
            continue
        if isinstance(value, property):
            entries.append(entry(owner, name, "property"))
            continue
        kind = member_kind(name, value)
        entries.append(entry(owner, name, kind))
        if kind != "constant":
            method = cast("Callable[..., object]", getattr(cls, name))
            entries += arguments([qualified, name], method)
    if issubclass(cls, BaseException):
        listed = {entry["symbol"] for entry in entries if entry["owner"] == owner}
        for parameter in inspect.signature(cls.__init__).parameters.values():
            if parameter.name in SKIPPED_PARAMETERS or parameter.name in listed:
                continue
            entries.append(entry(owner, parameter.name, "property"))
    return entries


def surface() -> dict[str, object]:
    """Return the surface document for the names check."""
    entries: list[Entry] = []
    exported: dict[type[object], str] = {}
    for module_name in MODULES:
        module = importlib.import_module(module_name)
        if module_name != "alsoasked":
            entries.append(entry([], module_name, "module"))
        names = cast("list[str]", vars(module)["__all__"])
        for name in names:
            value = cast("object", getattr(module, name))
            qualified = f"{module_name}.{name}"
            if isinstance(value, type):
                cls = cast("type[object]", value)
                exported[cls] = qualified
                entries.append(entry([], qualified, class_kind(cls)))
                entries += class_members(qualified, cls)
            elif isinstance(value, types.FunctionType):
                entries.append(entry([], qualified, "free function"))
                entries += arguments([qualified], cast("Callable[..., object]", value))
            else:
                entries.append(entry([], qualified, "constant"))
    parents = {
        qualified: exported[cls.__bases__[0]]
        for cls, qualified in exported.items()
        if cls.__bases__[0] in exported
    }
    return {"language": "python", "entries": entries, "parents": parents}


def main(argv: list[str] | None = None) -> int:
    """Run the command line."""
    parser = argparse.ArgumentParser(description="List the SDK's exported names.")
    _ = parser.add_argument("--output", type=Path, required=True)
    output = cast("Path", parser.parse_args(argv).output)
    output.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(surface(), indent=2) + "\n"
    _ = output.write_text(text, encoding="utf-8", newline="\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
