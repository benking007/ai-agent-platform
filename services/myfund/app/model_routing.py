# -*- coding: utf-8 -*-
"""Single model-routing policy backed by the model table and seed config."""
from __future__ import annotations

import json
import logging
import re
from copy import deepcopy
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any, Mapping

logger = logging.getLogger(__name__)

_CONFIG_PATH = Path(__file__).resolve().parent.parent / "model_defaults.json"
_VISION_MARKER_RE = re.compile(
    r"\[图片附件[:：]|\.png\b|\.jpe?g\b|\.webp\b|!\[[^\]]*\]\s*[（(]",
    re.I,
)


class ModelRoutingConfigurationError(RuntimeError):
    """The routing/seed configuration is absent or malformed."""


@dataclass(frozen=True)
class ModelRoute:
    requested: str
    key: str
    backend: str
    explicit: bool
    has_vision: bool
    upgraded_for_vision: bool
    thinking_level: str | None = None
    step_reflect: bool = False


@lru_cache(maxsize=1)
def model_configuration() -> dict[str, Any]:
    try:
        payload = json.loads(_CONFIG_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ModelRoutingConfigurationError(
            f"模型配置读取失败: {_CONFIG_PATH}: {exc}"
        ) from exc
    if not isinstance(payload, dict) or not isinstance(payload.get("models"), list):
        raise ModelRoutingConfigurationError("模型配置必须包含 models 数组")
    routing = payload.get("routing")
    thinking = payload.get("thinking")
    if not isinstance(routing, dict) or not isinstance(thinking, dict):
        raise ModelRoutingConfigurationError("模型配置缺少 routing/thinking 对象")
    return payload


def default_model_catalog() -> tuple[dict[str, Any], ...]:
    return tuple(deepcopy(item) for item in model_configuration()["models"])


def thinking_policy() -> Mapping[str, Any]:
    return model_configuration()["thinking"]


def prompt_has_vision_marker(prompt: str) -> bool:
    return bool(_VISION_MARKER_RE.search(str(prompt or "")))


def _has_model_catalog(conn) -> bool:
    try:
        from .db import table_columns

        return "catalog" in (table_columns(conn, "model") or set())
    except Exception:  # noqa: BLE001 - 旧库/最小测试表没有 catalog
        return False


def model_lookup_order_sql(conn) -> str:
    """精确 key 优先；同 backend 时 MyFund 行优先于 MyBot，避免别名串台。"""

    prefer_myfund = ""
    if _has_model_catalog(conn):
        prefer_myfund = "CASE WHEN catalog = 'mybot' THEN 1 ELSE 0 END, "
    return (
        "ORDER BY CASE WHEN `key` = ? THEN 0 ELSE 1 END, "
        f"{prefer_myfund}is_default DESC, id"
    )


def myfund_default_where_sql(conn) -> str:
    """MyFund 默认行。MyBot catalog 的 is_default 不能当 MyFund 权威。"""

    clause = "enabled = 1 AND is_default = 1"
    if _has_model_catalog(conn):
        clause += " AND (catalog IS NULL OR catalog = '' OR catalog = 'myfund')"
    return clause


def _configured_model(reference: str) -> dict[str, Any] | None:
    wanted = str(reference or "").strip()
    if not wanted:
        return None
    try:
        from .db import get_conn

        with get_conn() as conn:
            row = conn.execute(
                "SELECT `key`, backend, thinking_level, step_reflect "
                "FROM model WHERE enabled = 1 AND (`key` = ? OR backend = ?) "
                f"{model_lookup_order_sql(conn)} LIMIT 1",
                (wanted, wanted, wanted),
            ).fetchone()
        if row is not None:
            return {
                "key": str(row["key"]),
                "backend": str(row["backend"]),
                "thinking_level": row["thinking_level"],
                "step_reflect": bool(row["step_reflect"]),
            }
    except Exception:  # noqa: BLE001 - startup/legacy tests may not have a table yet
        logger.debug("model routing table lookup unavailable", exc_info=True)
    lowered = wanted.lower()
    for item in default_model_catalog():
        references = {
            str(item.get("key") or "").lower(),
            str(item.get("backend") or "").lower(),
        }
        if lowered in references:
            return item
    return None


def normalize_model_reference(requested: str | None) -> str:
    raw = str(requested or "").strip()
    if not raw:
        return "auto"
    if raw.lower() == "auto":
        return "auto"
    configured = _configured_model(raw)
    return str(configured.get("key") or raw) if configured else raw


def is_enabled_model(reference: str) -> bool:
    wanted = str(reference or "").strip()
    if not wanted:
        return False
    try:
        from .db import get_conn

        with get_conn() as conn:
            row = conn.execute(
                "SELECT 1 FROM model WHERE enabled = 1 "
                "AND (`key` = ? OR backend = ?) LIMIT 1",
                (wanted, wanted),
            ).fetchone()
        return row is not None
    except Exception:  # noqa: BLE001 - pre-migration fallback comes from seed config
        return _configured_model(wanted) is not None


def resolve_default_backend(fallback: str | None = None) -> str:
    routing = model_configuration()["routing"]
    safe_fallback = str(
        fallback or routing.get("fallback_default_key") or ""
    ).strip()
    if not safe_fallback:
        raise ModelRoutingConfigurationError("routing.fallback_default_key 不能为空")
    try:
        from .db import get_conn

        with get_conn() as conn:
            row = conn.execute(
                "SELECT `key` AS model_key FROM model "
                f"WHERE {myfund_default_where_sql(conn)} "
                "ORDER BY sort_order, id LIMIT 1"
            ).fetchone()
        if row is not None and str(row["model_key"] or "").strip():
            return str(row["model_key"]).strip()
    except Exception:  # noqa: BLE001 - startup/legacy tests use configured seed fallback
        logger.warning("resolve default model failed; fallback=%s", safe_fallback)
    return safe_fallback


def resolve_model_route(
    requested: str | None,
    *,
    has_vision: bool = False,
    prompt: str = "",
) -> ModelRoute:
    normalized = normalize_model_reference(requested)
    multimodal = bool(has_vision or prompt_has_vision_marker(prompt))
    explicit = normalized != "auto"
    if explicit:
        key = normalized
    elif multimodal:
        vision_key = model_configuration()["routing"].get("vision_model_key")
        key = str(vision_key or "").strip()
        if not key:
            raise ModelRoutingConfigurationError("routing.vision_model_key 不能为空")
    else:
        key = resolve_default_backend()
    configured = _configured_model(key) or {}
    return ModelRoute(
        requested=normalized,
        key=str(configured.get("key") or key),
        backend=str(configured.get("backend") or key),
        explicit=explicit,
        has_vision=multimodal,
        upgraded_for_vision=bool(multimodal and not explicit),
        thinking_level=(
            str(configured["thinking_level"])
            if configured.get("thinking_level") is not None
            else None
        ),
        step_reflect=bool(configured.get("step_reflect", False)),
    )
