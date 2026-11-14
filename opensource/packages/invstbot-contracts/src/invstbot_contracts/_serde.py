"""Dependency-free (de)serialization for the contract dataclasses."""
from __future__ import annotations

import dataclasses
import types
import typing
from enum import Enum
from functools import lru_cache
from typing import Any, TypeVar

T = TypeVar("T", bound="Serializable")


def clean_identifier(value: Any, *, fallback: str = "", limit: int = 160) -> str:
    if value is None:
        return fallback[:limit]
    text = " ".join(str(value).split())
    return (text or fallback)[:limit]


@lru_cache(maxsize=None)
def type_hints(cls: type) -> dict[str, Any]:
    return typing.get_type_hints(cls)


def _encode(value: Any) -> Any:
    if isinstance(value, Enum):
        return value.value
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        return {
            f.name: _encode(getattr(value, f.name)) for f in dataclasses.fields(value)
        }
    if isinstance(value, (list, tuple, frozenset, set)):
        return [_encode(item) for item in value]
    if isinstance(value, dict):
        return {str(key): _encode(item) for key, item in value.items()}
    return value


def _decode(tp: Any, value: Any) -> Any:
    if value is None:
        return None
    origin = typing.get_origin(tp)
    args = typing.get_args(tp)
    if origin in (typing.Union, types.UnionType):
        inner = [arg for arg in args if arg is not type(None)]
        return _decode(inner[0], value) if len(inner) == 1 else value
    if origin in (tuple, list, frozenset):
        item_tp = args[0] if args else Any
        items = [_decode(item_tp, item) for item in value]
        return origin(items)
    if origin is dict:
        value_tp = args[1] if len(args) == 2 else Any
        return {key: _decode(value_tp, item) for key, item in value.items()}
    if isinstance(tp, type) and issubclass(tp, Enum):
        return tp(value)
    if isinstance(tp, type) and dataclasses.is_dataclass(tp):
        return tp.from_dict(value)  # type: ignore[attr-defined]
    return value


class Serializable:
    """Mixin: ``to_dict`` emits JSON-safe values, ``from_dict`` reverses it."""

    def to_dict(self) -> dict[str, Any]:
        return _encode(self)

    @classmethod
    def from_dict(cls: type[T], payload: typing.Mapping[str, Any]) -> T:
        hints = type_hints(cls)
        kwargs = {}
        for f in dataclasses.fields(cls):  # type: ignore[arg-type]
            if f.name in payload:
                kwargs[f.name] = _decode(hints[f.name], payload[f.name])
        return cls(**kwargs)
