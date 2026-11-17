"""DB-backed gates for ordinary invest chat jobs.

This namespace is intentionally independent from ``automation_config``.  A gate
snapshot is resolved once when a chat job is submitted, with the precedence:
explicit environment/process override > DB singleton > config.py default.
"""

from __future__ import annotations

import json
import logging
import math
import os
from collections.abc import Mapping
from dataclasses import asdict, dataclass
from typing import Any

from . import config
from .db import _is_mysql_conn, get_conn
from .time_semantics import format_utc_storage

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class _FieldSpec:
    kind: type
    minimum: int | float
    maximum: int | float
    default_attr: str
    process_attr: str
    env_name: str


FIELD_SPECS: dict[str, _FieldSpec] = {
    "max_concurrent_jobs": _FieldSpec(
        int,
        1,
        50,
        "CHAT_MAX_CONCURRENT_JOBS_DEFAULT",
        "CHAT_MAX_CONCURRENT_JOBS",
        "MYFUND_CHAT_MAX_CONCURRENT_JOBS",
    ),
    "main_wall_timeout_sec": _FieldSpec(
        float,
        60,
        3600,
        "CHAT_AGENT_TIMEOUT_SEC_DEFAULT",
        "CHAT_AGENT_TIMEOUT_SEC",
        "MYFUND_CHAT_AGENT_TIMEOUT_SEC",
    ),
    "finalization_timeout_sec": _FieldSpec(
        float,
        0,
        900,
        "CHAT_FINALIZATION_TIMEOUT_SEC_DEFAULT",
        "CHAT_FINALIZATION_TIMEOUT_SEC",
        "MYFUND_CHAT_FINALIZATION_TIMEOUT_SEC",
    ),
    "tool_timeout_sec": _FieldSpec(
        float,
        10,
        600,
        "CHAT_TOOL_TIMEOUT_SEC_DEFAULT",
        "CHAT_TOOL_TIMEOUT_SEC",
        "MYFUND_CHAT_TOOL_TIMEOUT_SEC",
    ),
    "max_rounds": _FieldSpec(
        int,
        10,
        500,
        "CHAT_MAX_ITER_DEFAULT",
        "CHAT_MAX_ITER",
        "MYFUND_CHAT_MAX_ITER",
    ),
    "llm_error_400_max_attempts": _FieldSpec(
        int,
        0,
        10,
        "CHAT_RETRY_MAX_DEFAULT",
        "CHAT_RETRY_MAX",
        "MYFUND_CHAT_RETRY_MAX",
    ),
    "tool_failure_streak_limit": _FieldSpec(
        int,
        1,
        20,
        "CHAT_TOOL_FAILURE_STREAK_LIMIT_DEFAULT",
        "CHAT_TOOL_FAILURE_STREAK_LIMIT",
        "MYFUND_CHAT_TOOL_FAILURE_STREAK_LIMIT",
    ),
    "orchestration_input_budget_tokens": _FieldSpec(
        int,
        50_000,
        2_000_000,
        "CHAT_ORCHESTRATION_INPUT_BUDGET_TOKENS_DEFAULT",
        "CHAT_ORCHESTRATION_INPUT_BUDGET_TOKENS",
        "MYFUND_CHAT_ORCHESTRATION_INPUT_BUDGET_TOKENS",
    ),
    "orchestration_output_budget_tokens": _FieldSpec(
        int,
        8_000,
        200_000,
        "CHAT_ORCHESTRATION_OUTPUT_BUDGET_TOKENS_DEFAULT",
        "CHAT_ORCHESTRATION_OUTPUT_BUDGET_TOKENS",
        "MYFUND_CHAT_ORCHESTRATION_OUTPUT_BUDGET_TOKENS",
    ),
    "orchestration_planner_input_reserve_tokens": _FieldSpec(
        int,
        0,
        500_000,
        "CHAT_ORCHESTRATION_PLANNER_INPUT_RESERVE_TOKENS_DEFAULT",
        "CHAT_ORCHESTRATION_PLANNER_INPUT_RESERVE_TOKENS",
        "MYFUND_CHAT_ORCHESTRATION_PLANNER_INPUT_RESERVE_TOKENS",
    ),
    "orchestration_planner_output_reserve_tokens": _FieldSpec(
        int,
        0,
        100_000,
        "CHAT_ORCHESTRATION_PLANNER_OUTPUT_RESERVE_TOKENS_DEFAULT",
        "CHAT_ORCHESTRATION_PLANNER_OUTPUT_RESERVE_TOKENS",
        "MYFUND_CHAT_ORCHESTRATION_PLANNER_OUTPUT_RESERVE_TOKENS",
    ),
    "orchestration_final_input_reserve_tokens": _FieldSpec(
        int,
        0,
        1_000_000,
        "CHAT_ORCHESTRATION_FINAL_INPUT_RESERVE_TOKENS_DEFAULT",
        "CHAT_ORCHESTRATION_FINAL_INPUT_RESERVE_TOKENS",
        "MYFUND_CHAT_ORCHESTRATION_FINAL_INPUT_RESERVE_TOKENS",
    ),
    "orchestration_final_output_reserve_tokens": _FieldSpec(
        int,
        0,
        100_000,
        "CHAT_ORCHESTRATION_FINAL_OUTPUT_RESERVE_TOKENS_DEFAULT",
        "CHAT_ORCHESTRATION_FINAL_OUTPUT_RESERVE_TOKENS",
        "MYFUND_CHAT_ORCHESTRATION_FINAL_OUTPUT_RESERVE_TOKENS",
    ),
    "orchestration_planner_timeout_sec": _FieldSpec(
        float,
        1,
        300,
        "CHAT_ORCHESTRATION_PLANNER_TIMEOUT_SEC_DEFAULT",
        "CHAT_ORCHESTRATION_PLANNER_TIMEOUT_SEC",
        "MYFUND_CHAT_ORCHESTRATION_PLANNER_TIMEOUT_SEC",
    ),
    "orchestration_child_timeout_soft_sec": _FieldSpec(
        float,
        10,
        600,
        "CHAT_ORCHESTRATION_CHILD_TIMEOUT_SOFT_SEC_DEFAULT",
        "CHAT_ORCHESTRATION_CHILD_TIMEOUT_SOFT_SEC",
        "MYFUND_CHAT_ORCHESTRATION_CHILD_TIMEOUT_SOFT_SEC",
    ),
    "orchestration_child_timeout_hard_sec": _FieldSpec(
        float,
        10,
        900,
        "CHAT_ORCHESTRATION_CHILD_TIMEOUT_HARD_SEC_DEFAULT",
        "CHAT_ORCHESTRATION_CHILD_TIMEOUT_HARD_SEC",
        "MYFUND_CHAT_ORCHESTRATION_CHILD_TIMEOUT_HARD_SEC",
    ),
    "orchestration_child_max_rounds": _FieldSpec(
        int,
        1,
        50,
        "CHAT_ORCHESTRATION_CHILD_MAX_ROUNDS_DEFAULT",
        "CHAT_ORCHESTRATION_CHILD_MAX_ROUNDS",
        "MYFUND_CHAT_ORCHESTRATION_CHILD_MAX_ROUNDS",
    ),
    "orchestration_required_coverage_threshold": _FieldSpec(
        float,
        0,
        1,
        "CHAT_ORCHESTRATION_REQUIRED_COVERAGE_THRESHOLD_DEFAULT",
        "CHAT_ORCHESTRATION_REQUIRED_COVERAGE_THRESHOLD",
        "MYFUND_CHAT_ORCHESTRATION_REQUIRED_COVERAGE_THRESHOLD",
    ),
    "orchestration_guide_accountability_threshold": _FieldSpec(
        float,
        0,
        1,
        "CHAT_ORCHESTRATION_GUIDE_ACCOUNTABILITY_THRESHOLD_DEFAULT",
        "CHAT_ORCHESTRATION_GUIDE_ACCOUNTABILITY_THRESHOLD",
        "MYFUND_CHAT_ORCHESTRATION_GUIDE_ACCOUNTABILITY_THRESHOLD",
    ),
    "orchestration_request_coverage_threshold": _FieldSpec(
        float,
        0,
        1,
        "CHAT_ORCHESTRATION_REQUEST_COVERAGE_THRESHOLD_DEFAULT",
        "CHAT_ORCHESTRATION_REQUEST_COVERAGE_THRESHOLD",
        "MYFUND_CHAT_ORCHESTRATION_REQUEST_COVERAGE_THRESHOLD",
    ),
    "humanizer_enabled": _FieldSpec(
        int,
        0,
        1,
        "CHAT_HUMANIZER_ENABLED_DEFAULT",
        "CHAT_HUMANIZER_ENABLED",
        "MYFUND_CHAT_HUMANIZER_ENABLED",
    ),
    "humanizer_timeout_sec": _FieldSpec(
        float,
        10,
        900,
        "CHAT_HUMANIZER_TIMEOUT_SEC_DEFAULT",
        "CHAT_HUMANIZER_TIMEOUT_SEC",
        "MYFUND_CHAT_HUMANIZER_TIMEOUT_SEC",
    ),
    "humanizer_max_output_tokens": _FieldSpec(
        int,
        1_024,
        64_000,
        "CHAT_HUMANIZER_MAX_OUTPUT_TOKENS_DEFAULT",
        "CHAT_HUMANIZER_MAX_OUTPUT_TOKENS",
        "MYFUND_CHAT_HUMANIZER_MAX_OUTPUT_TOKENS",
    ),
}

ORCHESTRATION_FIELD_NAMES = frozenset(
    name for name in FIELD_SPECS if name.startswith("orchestration_")
)


def _coerce_value(name: str, value: Any) -> int | float:
    spec = FIELD_SPECS[name]
    if isinstance(value, bool):
        raise TypeError(f"{name} 必须是数字")
    try:
        if spec.kind is int:
            number = float(value)
            if not math.isfinite(number) or not number.is_integer():
                raise ValueError
            parsed: int | float = int(number)
        else:
            parsed = float(value)
            if not math.isfinite(parsed):
                raise ValueError
    except (TypeError, ValueError, OverflowError) as exc:
        kind = "整数" if spec.kind is int else "数字"
        raise ValueError(f"{name} 必须是{kind}") from exc
    if parsed < spec.minimum or parsed > spec.maximum:
        raise ValueError(f"{name} 必须在 {spec.minimum:g}..{spec.maximum:g} 之间")
    return parsed


@dataclass(frozen=True)
class ChatGateConfig:
    max_concurrent_jobs: int
    main_wall_timeout_sec: float
    finalization_timeout_sec: float
    tool_timeout_sec: float
    max_rounds: int
    llm_error_400_max_attempts: int
    tool_failure_streak_limit: int
    orchestration_input_budget_tokens: int
    orchestration_output_budget_tokens: int
    orchestration_planner_input_reserve_tokens: int
    orchestration_planner_output_reserve_tokens: int
    orchestration_final_input_reserve_tokens: int
    orchestration_final_output_reserve_tokens: int
    orchestration_planner_timeout_sec: float
    orchestration_child_timeout_soft_sec: float
    orchestration_child_timeout_hard_sec: float
    orchestration_child_max_rounds: int
    orchestration_required_coverage_threshold: float
    orchestration_guide_accountability_threshold: float
    orchestration_request_coverage_threshold: float
    humanizer_enabled: int
    humanizer_timeout_sec: float
    humanizer_max_output_tokens: int

    @classmethod
    def defaults(cls) -> ChatGateConfig:
        values = {
            name: _coerce_value(name, getattr(config, spec.default_attr))
            for name, spec in FIELD_SPECS.items()
        }
        return cls(**values)

    @classmethod
    def from_payload(
        cls,
        payload: Mapping[str, Any] | None,
        *,
        base: ChatGateConfig | None = None,
    ) -> ChatGateConfig:
        values = (base or cls.defaults()).to_dict()
        raw = dict(payload or {})
        unknown = sorted(set(raw) - set(FIELD_SPECS))
        if unknown:
            raise ValueError(f"未知门控配置项: {', '.join(unknown)}")
        for name, value in raw.items():
            values[name] = _coerce_value(name, value)
        if (
            int(values["orchestration_planner_input_reserve_tokens"])
            + int(values["orchestration_final_input_reserve_tokens"])
            >= int(values["orchestration_input_budget_tokens"])
        ):
            raise ValueError("chat 编排输入预留合计必须小于输入 token 预算")
        if (
            int(values["orchestration_planner_output_reserve_tokens"])
            + int(values["orchestration_final_output_reserve_tokens"])
            >= int(values["orchestration_output_budget_tokens"])
        ):
            raise ValueError("chat 编排输出预留合计必须小于输出 token 预算")
        if (
            float(values["orchestration_child_timeout_soft_sec"])
            > float(values["orchestration_child_timeout_hard_sec"])
        ):
            raise ValueError("chat child soft timeout 不得大于 hard timeout")
        return cls(**values)

    def to_dict(self) -> dict[str, int | float]:
        return asdict(self)


@dataclass(frozen=True)
class ChatGateConfigDocument:
    config: ChatGateConfig
    sources: dict[str, str]
    updated_by: int | None = None
    updated_at: str | None = None
    storage_available: bool = True

    def to_dict(self) -> dict[str, Any]:
        source_values = set(self.sources.values())
        source = next(iter(source_values)) if len(source_values) == 1 else "mixed"
        return {
            "config": self.config.to_dict(),
            "sources": dict(self.sources),
            "source": source,
            "updated_by": self.updated_by,
            "updated_at": self.updated_at,
            "storage_available": self.storage_available,
            "overridden_fields": [
                name
                for name, item_source in self.sources.items()
                if item_source in {"env", "process"}
            ],
            "effect": {
                "db_updates": "next_chat_job",
                "environment_updates": "service_restart",
                "running_jobs_unchanged": True,
            },
        }


def ensure_chat_gate_config_tables(conn) -> None:
    """Create the isolated singleton and append-only per-field audit tables."""
    if _is_mysql_conn(conn):
        conn.execute(
            "CREATE TABLE IF NOT EXISTS chat_gate_config ("
            "id TINYINT UNSIGNED NOT NULL, payload JSON NOT NULL, "
            "updated_by BIGINT NULL, updated_at DATETIME NOT NULL, "
            "PRIMARY KEY (id)"
            ") ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci"
        )
        conn.execute(
            "CREATE TABLE IF NOT EXISTS chat_gate_config_audit ("
            "id BIGINT NOT NULL AUTO_INCREMENT, config_key VARCHAR(64) NOT NULL, "
            "old_value VARCHAR(64) NOT NULL, new_value VARCHAR(64) NOT NULL, "
            "changed_by BIGINT NOT NULL, changed_at DATETIME NOT NULL, "
            "PRIMARY KEY (id), "
            "KEY idx_chat_gate_audit_key_time (config_key, changed_at)"
            ") ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci"
        )
        return
    conn.execute(
        "CREATE TABLE IF NOT EXISTS chat_gate_config ("
        "id INTEGER PRIMARY KEY CHECK (id = 1), "
        "payload TEXT NOT NULL, updated_by INTEGER NULL, updated_at TEXT NOT NULL)"
    )
    conn.execute(
        "CREATE TABLE IF NOT EXISTS chat_gate_config_audit ("
        "id INTEGER PRIMARY KEY AUTOINCREMENT, config_key TEXT NOT NULL, "
        "old_value TEXT NOT NULL, new_value TEXT NOT NULL, "
        "changed_by INTEGER NOT NULL, changed_at TEXT NOT NULL)"
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_chat_gate_audit_key_time "
        "ON chat_gate_config_audit(config_key, changed_at)"
    )


def _decode_payload(raw: Any) -> dict[str, Any]:
    if isinstance(raw, Mapping):
        return dict(raw)
    if isinstance(raw, (bytes, bytearray)):
        raw = raw.decode("utf-8", errors="replace")
    data = json.loads(str(raw or "{}"))
    if not isinstance(data, dict):
        raise TypeError("chat_gate_config.payload 必须是 JSON 对象")
    return data


def _read_db_document(
    conn,
) -> tuple[ChatGateConfig, int | None, str | None, frozenset[str] | None]:
    row = conn.execute(
        "SELECT payload, updated_by, updated_at FROM chat_gate_config WHERE id = 1"
    ).fetchone()
    if row is None:
        return ChatGateConfig.defaults(), None, None, None
    payload = _decode_payload(row["payload"])
    missing = sorted(ORCHESTRATION_FIELD_NAMES - set(payload))
    if missing:
        logger.warning(
            "chat_gate_config missing orchestration fields; using legacy defaults: %s",
            ", ".join(missing),
        )
    values = ChatGateConfig.from_payload(payload)
    updated_by = row["updated_by"]
    return (
        values,
        int(updated_by) if updated_by is not None else None,
        str(row["updated_at"]) if row["updated_at"] is not None else None,
        frozenset(payload),
    )


def _resolve_process_overrides(
    values: dict[str, int | float], sources: dict[str, str]
) -> None:
    for name, spec in FIELD_SPECS.items():
        if spec.env_name in os.environ:
            try:
                values[name] = _coerce_value(name, os.environ[spec.env_name])
                sources[name] = "env"
                continue
            except (TypeError, ValueError):
                logger.warning(
                    "invalid %s runtime value; using imported process value",
                    spec.env_name,
                    exc_info=True,
                )
        process_value = _coerce_value(name, getattr(config, spec.process_attr))
        default_value = _coerce_value(name, getattr(config, spec.default_attr))
        if process_value != default_value:
            values[name] = process_value
            sources[name] = "process"


def get_chat_gate_config_document() -> ChatGateConfigDocument:
    """Resolve one uncached snapshot so each new submission sees the latest DB row."""
    defaults = ChatGateConfig.defaults()
    values = defaults.to_dict()
    sources = {name: "default" for name in FIELD_SPECS}
    updated_by = None
    updated_at = None
    storage_available = True
    try:
        with get_conn() as conn:
            db_values, updated_by, updated_at, stored_fields = _read_db_document(conn)
        if stored_fields is not None:
            values.update(db_values.to_dict())
            sources = {
                name: "db" if name in stored_fields else "default"
                for name in FIELD_SPECS
            }
    except Exception:
        logger.warning(
            "chat gate config read failed; using env/default values", exc_info=True
        )
        storage_available = False

    _resolve_process_overrides(values, sources)
    return ChatGateConfigDocument(
        config=ChatGateConfig(**values),
        sources=sources,
        updated_by=updated_by,
        updated_at=updated_at,
        storage_available=storage_available,
    )


def get_chat_gate_config() -> ChatGateConfig:
    return get_chat_gate_config_document().config


def _audit_value(value: float) -> str:
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value)


def save_chat_gate_config(
    payload: Mapping[str, Any], *, updated_by: int
) -> ChatGateConfigDocument:
    """Merge a partial PUT into DB values and audit every changed field."""
    raw = dict(payload or {})
    if not raw:
        raise ValueError("至少提供一个门控配置项")
    # Validate scalar shape before opening the write transaction. Cross-field
    # constraints must use the persisted document as their base because PUT is
    # intentionally partial.
    unknown = sorted(set(raw) - set(FIELD_SPECS))
    if unknown:
        raise ValueError(f"未知门控配置项: {', '.join(unknown)}")
    for name, value in raw.items():
        _coerce_value(name, value)
    changed_at = format_utc_storage()
    with get_conn() as conn:
        ensure_chat_gate_config_tables(conn)
        current, _old_by, _old_at, stored_fields = _read_db_document(conn)
        updated = ChatGateConfig.from_payload(raw, base=current)
        encoded = json.dumps(
            updated.to_dict(), ensure_ascii=False, separators=(",", ":")
        )
        if stored_fields is not None:
            conn.execute(
                "UPDATE chat_gate_config SET payload = ?, updated_by = ?, updated_at = ? "
                "WHERE id = 1",
                (encoded, int(updated_by), changed_at),
            )
        else:
            conn.execute(
                "INSERT INTO chat_gate_config (id, payload, updated_by, updated_at) "
                "VALUES (1, ?, ?, ?)",
                (encoded, int(updated_by), changed_at),
            )
        before = current.to_dict()
        after = updated.to_dict()
        audit_rows = [
            (
                name,
                _audit_value(before[name]),
                _audit_value(after[name]),
                int(updated_by),
                changed_at,
            )
            for name in FIELD_SPECS
            if before[name] != after[name]
        ]
        if audit_rows:
            conn.executemany(
                "INSERT INTO chat_gate_config_audit "
                "(config_key, old_value, new_value, changed_by, changed_at) "
                "VALUES (?, ?, ?, ?, ?)",
                audit_rows,
            )
    return get_chat_gate_config_document()
