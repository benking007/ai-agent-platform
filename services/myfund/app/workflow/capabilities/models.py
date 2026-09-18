"""``Capability`` 数据形状与 stamp 字符串（``key@version#hash``）。"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from typing import Any


def content_hash(*parts: str) -> str:
    digest = hashlib.sha256()
    for part in parts:
        digest.update(part.encode("utf-8"))
        digest.update(b"\0")
    return "sha256:" + digest.hexdigest()[:16]


@dataclass(frozen=True)
class Capability:
    key: str
    kind: str
    version: str
    content_hash: str
    title: dict[str, str]
    input_schema: dict[str, Any] = field(default_factory=dict)
    output_schema: dict[str, Any] = field(default_factory=dict)
    side_effect: str = "read"
    permission: str = ""
    freshness: str = ""
    source: str = ""
    status: str = "active"
    exposure: dict[str, bool] = field(default_factory=dict)
    extra: dict[str, Any] = field(default_factory=dict)

    @property
    def stamp(self) -> str:
        return f"{self.key}@{self.version}#{self.content_hash}"

    def as_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "key": self.key,
            "kind": self.kind,
            "version": self.version,
            "content_hash": self.content_hash,
            "title": dict(self.title),
            "input_schema": dict(self.input_schema),
            "output_schema": dict(self.output_schema),
            "side_effect": self.side_effect,
            "permission": self.permission,
            "freshness": self.freshness,
            "source": self.source,
            "status": self.status,
            "exposure": dict(self.exposure),
            "stamp": self.stamp,
        }
        payload.update(self.extra)
        return payload


def capability_stamp(capability: Capability | None) -> str | None:
    return None if capability is None else capability.stamp
