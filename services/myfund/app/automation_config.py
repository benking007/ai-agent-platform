# -*- coding: utf-8 -*-
"""DB-backed global configuration for the automation execution engine."""

from __future__ import annotations

import json
import logging
import threading
import time
from dataclasses import asdict, dataclass
from datetime import datetime
from typing import Any, Mapping

from . import config
from .db import _is_mysql_conn, get_conn

logger = logging.getLogger(__name__)

CACHE_TTL_SEC = 30.0
_CACHE_LOCK = threading.RLock()
_CACHE: tuple[float, "AutomationConfigDocument"] | None = None


def _tool_group_defaults() -> dict[str, bool]:
    from .automation_policy import AUTOMATION_TOOL_GROUPS

    return {name: True for name in AUTOMATION_TOOL_GROUPS}


@dataclass(frozen=True)
class AutomationEngineConfig:
    max_rounds: int
    wall_timeout_sec: float
    token_budget_input: int
    token_budget_output: int
    orchestrator_rounds: int
    child_timeout_soft: float
    child_timeout_hard: float
    final_reserve_sec: float
    child_count: int
    child_max_rounds: int
    llm_timeout_fallback_sec: float
    context_input_budget_chars: int
    context_output_reserve_chars: int
    context_hard_limit_chars: int
    compress_threshold_chars: int
    tool_result_file_threshold_chars: int
    cache_discount_percent: int
    retry_attempts: int
    default_model_alias: str | None
    tool_groups: dict[str, bool]

    @classmethod
    def defaults(cls) -> "AutomationEngineConfig":
        return cls(
            max_rounds=max(1, int(config.AUTOMATION_AGENT_MAX_ITER)),
            # The DB payload remains authoritative when present.  The code default is
            # intentionally independent of the legacy 600s environment fallback so a
            # missing row starts with the orchestrator's shared 800s wall clock while
            # an already persisted ``wall_timeout_sec=600`` remains untouched.
            wall_timeout_sec=800.0,
            token_budget_input=400_000,
            token_budget_output=24_000,
            orchestrator_rounds=3,
            child_timeout_soft=150.0,
            child_timeout_hard=180.0,
            final_reserve_sec=90.0,
            child_count=2,
            child_max_rounds=12,
            llm_timeout_fallback_sec=max(
                1.0, float(config.AUTOMATION_LLM_TIMEOUT_FALLBACK_SEC)
            ),
            context_input_budget_chars=max(1, int(config.AGENT_INPUT_BUDGET_CHARS)),
            context_output_reserve_chars=max(0, int(config.AGENT_OUTPUT_RESERVE_CHARS)),
            context_hard_limit_chars=max(1, int(config.AGENT_CONTEXT_CHAR_LIMIT)),
            compress_threshold_chars=80_000,
            tool_result_file_threshold_chars=2_000,
            cache_discount_percent=50,
            retry_attempts=max(1, int(config.AUTOMATION_RETRY_ATTEMPTS)),
            default_model_alias=None,
            tool_groups=_tool_group_defaults(),
        )

    @classmethod
    def from_payload(
        cls, payload: Mapping[str, Any] | None
    ) -> "AutomationEngineConfig":
        defaults = cls.defaults()
        values = asdict(defaults)
        raw = dict(payload or {})

        int_fields = {
            "max_rounds": (1, 1000),
            "token_budget_input": (50_000, 500_000),
            "token_budget_output": (8_000, 100_000),
            "orchestrator_rounds": (1, 3),
            "child_count": (1, 4),
            "child_max_rounds": (4, 100),
            "context_input_budget_chars": (1, 20_000_000),
            "context_output_reserve_chars": (0, 20_000_000),
            "context_hard_limit_chars": (1, 20_000_000),
            "compress_threshold_chars": (1, 20_000_000),
            "tool_result_file_threshold_chars": (1, 20_000_000),
            "cache_discount_percent": (0, 100),
            "retry_attempts": (1, 10),
        }
        for name, (minimum, maximum) in int_fields.items():
            if name not in raw:
                continue
            value = raw[name]
            if isinstance(value, bool):
                raise ValueError(f"{name} 必须是整数")
            try:
                parsed = int(value)
            except (TypeError, ValueError, OverflowError) as exc:
                raise ValueError(f"{name} 必须是整数") from exc
            if parsed < minimum or parsed > maximum:
                raise ValueError(f"{name} 必须在 {minimum}..{maximum} 之间")
            values[name] = parsed

        float_fields = {
            "wall_timeout_sec": (300.0, 1800.0),
            "child_timeout_soft": (30.0, 180.0),
            "child_timeout_hard": (45.0, 240.0),
            "final_reserve_sec": (60.0, 120.0),
            "llm_timeout_fallback_sec": (1.0, 3600.0),
        }
        for name, (minimum, maximum) in float_fields.items():
            if name not in raw:
                continue
            value = raw[name]
            if isinstance(value, bool):
                raise ValueError(f"{name} 必须是数字")
            try:
                parsed = float(value)
            except (TypeError, ValueError, OverflowError) as exc:
                raise ValueError(f"{name} 必须是数字") from exc
            if parsed < minimum or parsed > maximum:
                raise ValueError(f"{name} 必须在 {minimum:g}..{maximum:g} 之间")
            values[name] = parsed

        if "default_model_alias" in raw:
            alias = raw.get("default_model_alias")
            alias = str(alias).strip() if alias is not None else ""
            if len(alias) > 64:
                raise ValueError("default_model_alias 最长 64 字符")
            values["default_model_alias"] = alias or None

        if "tool_groups" in raw:
            groups = raw.get("tool_groups")
            if not isinstance(groups, Mapping):
                raise ValueError("tool_groups 必须是对象")
            known = _tool_group_defaults()
            unknown = sorted(set(groups) - set(known))
            if unknown:
                raise ValueError(f"未知工具组: {', '.join(unknown)}")
            for name, enabled in groups.items():
                if not isinstance(enabled, bool):
                    raise ValueError(f"tool_groups.{name} 必须是布尔值")
                known[str(name)] = enabled
            values["tool_groups"] = known

        hard_limit = int(values["context_hard_limit_chars"])
        reserve = int(values["context_output_reserve_chars"])
        input_budget = int(values["context_input_budget_chars"])
        if reserve >= hard_limit:
            raise ValueError(
                "context_output_reserve_chars 必须小于 context_hard_limit_chars"
            )
        if input_budget > hard_limit - reserve:
            raise ValueError(
                "context_input_budget_chars + context_output_reserve_chars "
                "不得超过 context_hard_limit_chars"
            )
        if int(values["compress_threshold_chars"]) > input_budget:
            raise ValueError(
                "compress_threshold_chars 不得超过 context_input_budget_chars"
            )
        child_soft = float(values["child_timeout_soft"])
        child_hard = float(values["child_timeout_hard"])
        final_reserve = float(values["final_reserve_sec"])
        wall_timeout = float(values["wall_timeout_sec"])
        if child_soft + 5 > child_hard:
            raise ValueError("child_timeout_soft + 5 必须小于等于 child_timeout_hard")
        if child_hard + final_reserve > wall_timeout:
            raise ValueError(
                "child_timeout_hard + final_reserve_sec 不得超过 wall_timeout_sec"
            )
        return cls(**values)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class AutomationConfigDocument:
    config: AutomationEngineConfig
    source: str
    updated_by: int | None = None
    updated_at: str | None = None
    storage_available: bool = True

    def to_dict(self) -> dict[str, Any]:
        return {
            "config": self.config.to_dict(),
            "source": self.source,
            "updated_by": self.updated_by,
            "updated_at": self.updated_at,
            "storage_available": self.storage_available,
        }


def ensure_automation_config_table(conn) -> None:
    """Create the optional singleton table without requiring ALTER privileges."""
    if _is_mysql_conn(conn):
        conn.execute(
            "CREATE TABLE IF NOT EXISTS automation_config ("
            "id TINYINT UNSIGNED NOT NULL, payload JSON NOT NULL, "
            "updated_by BIGINT NULL, updated_at DATETIME NOT NULL, "
            "PRIMARY KEY (id)"
            ") ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci"
        )
        return
    conn.execute(
        "CREATE TABLE IF NOT EXISTS automation_config ("
        "id INTEGER PRIMARY KEY CHECK (id = 1), "
        "payload TEXT NOT NULL, updated_by INTEGER NULL, updated_at TEXT NOT NULL)"
    )


def _decode_payload(raw: Any) -> dict[str, Any]:
    if isinstance(raw, Mapping):
        return dict(raw)
    if isinstance(raw, (bytes, bytearray)):
        raw = raw.decode("utf-8", errors="replace")
    data = json.loads(str(raw or "{}"))
    if not isinstance(data, dict):
        raise ValueError("automation_config.payload 必须是 JSON 对象")
    return data


def _load_document() -> AutomationConfigDocument:
    defaults = AutomationEngineConfig.defaults()
    try:
        with get_conn() as conn:
            row = conn.execute(
                "SELECT payload, updated_by, updated_at "
                "FROM automation_config WHERE id = 1"
            ).fetchone()
        if row is None:
            return AutomationConfigDocument(defaults, "defaults")
        settings = AutomationEngineConfig.from_payload(_decode_payload(row["payload"]))
        updated_by = row["updated_by"]
        return AutomationConfigDocument(
            settings,
            "db",
            int(updated_by) if updated_by is not None else None,
            str(row["updated_at"]) if row["updated_at"] is not None else None,
        )
    except Exception:  # noqa: BLE001 - optional table must not stop automation
        logger.warning(
            "automation_config read failed; using production-aligned safe defaults "
            "token_budget_input=%s child_timeout_soft=%ss child_timeout_hard=%ss",
            defaults.token_budget_input,
            f"{defaults.child_timeout_soft:g}",
            f"{defaults.child_timeout_hard:g}",
            exc_info=True,
        )
        return AutomationConfigDocument(
            defaults,
            "defaults",
            storage_available=False,
        )


def invalidate_automation_config_cache() -> None:
    global _CACHE
    with _CACHE_LOCK:
        _CACHE = None


def get_automation_config_document(*, force: bool = False) -> AutomationConfigDocument:
    global _CACHE
    now = time.monotonic()
    with _CACHE_LOCK:
        if not force and _CACHE is not None and _CACHE[0] > now:
            return _CACHE[1]
        document = _load_document()
        _CACHE = (now + CACHE_TTL_SEC, document)
        return document


def get_automation_config(*, force: bool = False) -> AutomationEngineConfig:
    return get_automation_config_document(force=force).config


def save_automation_config(
    payload: Mapping[str, Any], *, updated_by: int | None
) -> AutomationConfigDocument:
    settings = AutomationEngineConfig.from_payload(payload)
    encoded = json.dumps(settings.to_dict(), ensure_ascii=False, separators=(",", ":"))
    updated_at = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    with get_conn() as conn:
        ensure_automation_config_table(conn)
        exists = conn.execute(
            "SELECT id FROM automation_config WHERE id = 1"
        ).fetchone()
        if exists is None:
            conn.execute(
                "INSERT INTO automation_config (id, payload, updated_by, updated_at) "
                "VALUES (1, ?, ?, ?)",
                (encoded, updated_by, updated_at),
            )
        else:
            conn.execute(
                "UPDATE automation_config SET payload = ?, updated_by = ?, "
                "updated_at = ? WHERE id = 1",
                (encoded, updated_by, updated_at),
            )
    invalidate_automation_config_cache()
    return get_automation_config_document(force=True)
