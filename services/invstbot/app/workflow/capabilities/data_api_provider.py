"""数据接口能力：OpenAPI 基线 × 请求策略；``side_effect`` 由方法与策略派生。"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from .. import fin_policy
from .models import Capability, content_hash

OPENAPI_BASELINE = (
    Path(__file__).resolve().parents[3] / "scripts" / "fin_data_openapi_baseline.json"
)
FIN_DATA_CATALOG = Path(__file__).resolve().parents[3] / "FIN_DATA_CATALOG.json"


def _inventory_hash() -> str:
    try:
        catalog = json.loads(FIN_DATA_CATALOG.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return "unknown"
    return str(catalog.get("inventory_hash") or "unknown")


def _openapi_paths() -> dict[str, dict[str, Any]]:
    try:
        raw = json.loads(OPENAPI_BASELINE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    paths = raw.get("paths") if isinstance(raw, dict) else None
    return paths if isinstance(paths, dict) else {}


def _side_effect(path: str, method: str) -> str:
    method = method.upper()
    if method == "GET":
        return "read"
    if fin_policy.fin_request_runnable_violation(path, method) is None:
        return "read"
    return "write"


def _allowlisted(path: str, method: str) -> bool:
    return fin_policy.fin_request_runnable_violation(path, method) is None


def iter_data_api_capabilities() -> list[Capability]:
    inventory = _inventory_hash()
    items: list[Capability] = []
    for path, record in sorted(_openapi_paths().items()):
        methods = record.get("methods") if isinstance(record, dict) else None
        if not isinstance(methods, list):
            continue
        summary = str(record.get("summary") or path)
        for method in methods:
            name = str(method).upper()
            if name not in {"GET", "POST"}:
                continue
            items.append(
                _data_api_capability(
                    path=path,
                    method=name,
                    title=summary,
                    inventory=inventory,
                    extra_note=record,
                )
            )
    from ..open_reads import DAILY_PATH, REALTIME_PATH, is_open_workflow_path
    from ...open_same_name import ROUTES

    open_paths = [DAILY_PATH, REALTIME_PATH]
    open_paths.extend(
        f"/v1/datasets/{route.dataset_id}/rows" for route in ROUTES.values()
    )
    for path in open_paths:
        if not is_open_workflow_path(path):
            continue
        items.append(
            _data_api_capability(
                path=path,
                method="GET",
                title=path,
                inventory=inventory,
                extra_note={"tags": ["open-financedb"]},
            )
        )
    return items


def data_api_capability(path: str, method: str = "GET") -> Capability | None:
    path = str(path or "")
    method = str(method or "GET").upper()
    if not path:
        return None
    record = _openapi_paths().get(path) or {}
    return _data_api_capability(
        path=path,
        method=method,
        title=str(record.get("summary") or path),
        inventory=_inventory_hash(),
        extra_note=record if isinstance(record, dict) else {},
    )


def _data_api_capability(
    *,
    path: str,
    method: str,
    title: str,
    inventory: str,
    extra_note: dict[str, Any],
) -> Capability:
    allowlisted = _allowlisted(path, method)
    side = _side_effect(path, method)
    digest = content_hash(path, method, inventory, title)
    version = f"1.0.0+{inventory}"
    return Capability(
        key=f"data_api:{method}:{path}",
        kind="data_api",
        version=version,
        content_hash=digest,
        title={"zh": title, "en": title},
        input_schema={"type": "object"},
        output_schema={"fields": []},
        side_effect=side,
        permission="market:read" if side == "read" else "market:write",
        freshness="T+0",
        source="fin-data",
        status="active" if allowlisted else "deprecated",
        exposure={"watch": False, "canvas": allowlisted},
        extra={
            "path": path,
            "method": method,
            "allowlisted": allowlisted,
            "inventory_hash": inventory,
            "tags": list(extra_note.get("tags") or []),
        },
    )
