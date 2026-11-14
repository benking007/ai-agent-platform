"""JSON Schema (draft 2020-12) export of the contract types.

The committed files under ``schemas/`` are generated from these dataclasses;
``python -m invstbot_contracts.schema --check <dir>`` fails on drift.
"""
from __future__ import annotations

import argparse
import dataclasses
import json
import sys
import types
import typing
from enum import Enum
from pathlib import Path
from typing import Any

from ._serde import type_hints
from .events import RunEvent
from .policy import PolicySnapshot
from .providers import ModelRef, ProviderPublic
from .run import CONTRACT_VERSION, RunResult, RunSpec
from .tools import ToolCall, ToolDescriptor, ToolResult

ROOT_TYPES: tuple[type, ...] = (
    RunSpec,
    RunResult,
    RunEvent,
    ToolDescriptor,
    ToolCall,
    ToolResult,
    PolicySnapshot,
    ModelRef,
    ProviderPublic,
)

_SCALARS = {str: "string", int: "integer", float: "number", bool: "boolean"}


def _schema_for(tp: Any, defs: dict[str, Any]) -> dict[str, Any]:
    origin = typing.get_origin(tp)
    args = typing.get_args(tp)
    if tp is Any:
        return {}
    if origin in (typing.Union, types.UnionType):
        options = [_schema_for(arg, defs) for arg in args if arg is not type(None)]
        schema = options[0] if len(options) == 1 else {"anyOf": options}
        if type(None) in args:
            schema = {"anyOf": [schema, {"type": "null"}]}
        return schema
    if origin in (tuple, list, frozenset):
        return {"type": "array", "items": _schema_for(args[0], defs) if args else {}}
    if origin is dict or tp is dict:
        value_tp = args[1] if len(args) == 2 else Any
        return {"type": "object", "additionalProperties": _schema_for(value_tp, defs)}
    if isinstance(tp, type) and issubclass(tp, Enum):
        defs.setdefault(tp.__name__, {"type": "string", "enum": [m.value for m in tp]})
        return {"$ref": f"#/$defs/{tp.__name__}"}
    if isinstance(tp, type) and dataclasses.is_dataclass(tp):
        if tp.__name__ not in defs:
            defs[tp.__name__] = {}
            defs[tp.__name__] = _object_schema(tp, defs)
        return {"$ref": f"#/$defs/{tp.__name__}"}
    if tp in _SCALARS:
        return {"type": _SCALARS[tp]}
    raise TypeError(f"no JSON schema mapping for {tp!r}")


def _object_schema(cls: type, defs: dict[str, Any]) -> dict[str, Any]:
    hints = type_hints(cls)
    properties: dict[str, Any] = {}
    required: list[str] = []
    for f in dataclasses.fields(cls):
        properties[f.name] = _schema_for(hints[f.name], defs)
        if f.default is dataclasses.MISSING and f.default_factory is dataclasses.MISSING:
            required.append(f.name)
    schema: dict[str, Any] = {
        "type": "object",
        "properties": properties,
        "additionalProperties": False,
    }
    if required:
        schema["required"] = required
    return schema


def json_schema(cls: type) -> dict[str, Any]:
    defs: dict[str, Any] = {}
    body = _object_schema(cls, defs)
    defs.pop(cls.__name__, None)
    schema: dict[str, Any] = {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "$id": f"urn:invstbot:contracts:v{CONTRACT_VERSION}:{cls.__name__}",
        "title": cls.__name__,
        **body,
    }
    if defs:
        schema["$defs"] = dict(sorted(defs.items()))
    return schema


def render_all() -> dict[str, str]:
    return {
        f"{cls.__name__}.json": json.dumps(json_schema(cls), indent=2, ensure_ascii=False)
        + "\n"
        for cls in ROOT_TYPES
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--check", action="store_true", help="fail if files differ")
    args = parser.parse_args(argv)
    rendered = render_all()
    stale = []
    for name, text in rendered.items():
        path = args.directory / name
        if args.check:
            if not path.exists() or path.read_text(encoding="utf-8") != text:
                stale.append(name)
        else:
            args.directory.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")
    if stale:
        print(f"stale contract schemas: {', '.join(stale)}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
