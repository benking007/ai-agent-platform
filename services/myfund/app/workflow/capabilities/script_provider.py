"""脚本能力：``templates/task_scripts/<key>.json`` 与 ``data/scripts/<key>/metadata.json``。"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from .models import Capability, content_hash

DEFAULT_VERSION = "1.0.0"


def _service_dir() -> Path:
    return Path(__file__).resolve().parents[3]


def _metadata_and_source(script_key: str) -> tuple[dict[str, Any], Path] | None:
    from ...workflow_sentinels import resolve_library_script

    try:
        path = resolve_library_script(script_key)
    except ValueError:
        return None
    metadata_path = (
        path.with_name("metadata.json")
        if path.name == "main.py"
        else path.with_suffix(".json")
    )
    metadata: dict[str, Any] = {}
    if metadata_path.is_file():
        try:
            loaded = json.loads(metadata_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            loaded = {}
        if isinstance(loaded, dict):
            metadata = loaded
    return metadata, path


def _discover_keys() -> set[str]:
    root = _service_dir()
    keys = {path.parent.name for path in (root / "data/scripts").glob("*/main.py")}
    keys.update(
        path.stem
        for path in (root / "templates/task_scripts").glob("*.py")
        if not path.name.startswith("_")
    )
    return keys


def iter_script_capabilities() -> list[Capability]:
    items: list[Capability] = []
    for key in sorted(_discover_keys()):
        capability = script_capability(key)
        if capability is not None:
            items.append(capability)
    return items


def script_capability(script_key: str) -> Capability | None:
    loaded = _metadata_and_source(script_key)
    if loaded is None:
        return None
    metadata, path = loaded
    try:
        source_text = path.read_text(encoding="utf-8")
    except OSError:
        source_text = ""
    version = str(metadata.get("version") or DEFAULT_VERSION)
    watch_visible = metadata.get("watchVisible") is True
    internal = metadata.get("internal") is True
    digest = content_hash(script_key, version, json.dumps(metadata, sort_keys=True), source_text)
    outputs = metadata.get("outputs") if isinstance(metadata.get("outputs"), list) else []
    return Capability(
        key=f"script:{script_key}",
        kind="script",
        version=version,
        content_hash=digest,
        title={
            "zh": str(metadata.get("title") or script_key),
            "en": str(metadata.get("titleEn") or metadata.get("title") or script_key),
        },
        input_schema=metadata.get("paramsSchema")
        if isinstance(metadata.get("paramsSchema"), dict)
        else {"type": "object"},
        output_schema={"fields": list(outputs)},
        side_effect="read",
        permission="market:read",
        freshness="realtime",
        source="library" if path.name == "main.py" else "template",
        status="deprecated" if internal and not watch_visible else "active",
        exposure={"watch": watch_visible, "canvas": not internal},
        extra={
            "scriptKey": script_key,
            "internal": internal,
            "watchVisible": watch_visible,
        },
    )
