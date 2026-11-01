# -*- coding: utf-8 -*-
"""DB-backed global configuration for the automation execution engine."""

from __future__ import annotations

import json
import logging
import math
import os
import threading
import time
from dataclasses import asdict, dataclass
from typing import Any, Mapping

from . import config
from .db import _is_mysql_conn, get_conn
from .time_semantics import format_utc_storage
from .validation_contracts import (
    validate_validation_contract,
    validation_contract_defaults,
)

logger = logging.getLogger(__name__)

CACHE_TTL_SEC = 30.0
_CACHE_LOCK = threading.RLock()
_CACHE: tuple[float, "AutomationConfigDocument"] | None = None


def _wave_profile_defaults() -> dict[str, dict[str, int]]:
    return {
        "focused": {
            "initial_child_count": 1,
            "max_waves": 2,
            "max_followup_children": 1,
        },
        "comprehensive": {
            "initial_child_count": 2,
            "max_waves": 3,
            "max_followup_children": 1,
        },
    }


def notification_config_defaults() -> dict[str, Any]:
    """Return the production-compatible notification delivery policy."""

    return {
        "max_attempts": 3,
        "backoff_seconds": 30.0,
        "cross_channel_fallback": False,
        "retry_poll_interval_sec": 15.0,
    }


def validate_notification_config(value: Any) -> dict[str, Any]:
    """Merge and validate a partial notification policy against safe defaults."""

    defaults = notification_config_defaults()
    if value is None:
        return defaults
    if not isinstance(value, Mapping):
        raise ValueError("notify 必须是对象")
    unknown = sorted(set(value) - set(defaults))
    if unknown:
        raise ValueError(f"notify 未知字段: {', '.join(unknown)}")

    if "max_attempts" in value:
        raw_attempts = value["max_attempts"]
        if isinstance(raw_attempts, bool):
            raise ValueError("notify.max_attempts 必须是整数")
        try:
            parsed_attempts = float(raw_attempts)
        except (TypeError, ValueError, OverflowError) as exc:
            raise ValueError("notify.max_attempts 必须是整数") from exc
        if not math.isfinite(parsed_attempts) or not parsed_attempts.is_integer():
            raise ValueError("notify.max_attempts 必须是整数")
        attempts = int(parsed_attempts)
        if attempts < 1 or attempts > 10:
            raise ValueError("notify.max_attempts 必须在 1..10 之间")
        defaults["max_attempts"] = attempts

    for name, minimum, maximum in (
        ("backoff_seconds", 0.0, 3600.0),
        ("retry_poll_interval_sec", 5.0, 300.0),
    ):
        if name not in value:
            continue
        raw_number = value[name]
        if isinstance(raw_number, bool):
            raise ValueError(f"notify.{name} 必须是数字")
        try:
            number = float(raw_number)
        except (TypeError, ValueError, OverflowError) as exc:
            raise ValueError(f"notify.{name} 必须是数字") from exc
        if not math.isfinite(number) or number < minimum or number > maximum:
            raise ValueError(
                f"notify.{name} 必须在 {minimum:g}..{maximum:g} 之间"
            )
        defaults[name] = number

    if "cross_channel_fallback" in value:
        enabled = value["cross_channel_fallback"]
        if not isinstance(enabled, bool):
            raise ValueError("notify.cross_channel_fallback 必须是布尔值")
        defaults["cross_channel_fallback"] = enabled
    return defaults


CORE_PARAMETER_FIELDS = frozenset(
    {
        "stall_similarity",
        "feasibility_history_percentile",
        "feasibility_single_tokens_per_unit",
        "feasibility_single_duration_ms_per_unit",
        "feasibility_delegated_tokens_per_unit",
        "feasibility_delegated_duration_ms_per_unit",
        "feasibility_delegated_base_tokens",
        "feasibility_delegated_base_duration_ms",
        "feasibility_max_single_units",
        "quality_warn_below",
        "quality_observe_below",
        "quality_to_outcome",
        "child_cap",
        "concurrency_cap",
        "wave_profile",
        "news_request_stale_days",
        "validation_contract",
        "notify",
    }
)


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
    stall_similarity: float
    feasibility_history_percentile: float
    feasibility_single_tokens_per_unit: int
    feasibility_single_duration_ms_per_unit: int
    feasibility_delegated_tokens_per_unit: int
    feasibility_delegated_duration_ms_per_unit: int
    feasibility_delegated_base_tokens: int
    feasibility_delegated_base_duration_ms: int
    feasibility_max_single_units: int
    quality_warn_below: int
    quality_observe_below: int
    quality_to_outcome: bool
    child_cap: int
    concurrency_cap: int
    wave_profile: dict[str, dict[str, int]]
    news_request_stale_days: int
    default_model_alias: str | None
    tool_groups: dict[str, bool]
    validation_contract: dict[str, Any]
    notify: dict[str, Any]

    @classmethod
    def defaults(cls) -> "AutomationEngineConfig":
        return cls(
            max_rounds=max(1, int(config.AUTOMATION_AGENT_MAX_ITER)),
            # The DB payload remains authoritative when present.  The code default is
            # intentionally independent of the legacy 600s environment fallback so a
            # missing row starts with the orchestrator's shared 800s wall clock while
            # an already persisted ``wall_timeout_sec=600`` remains untouched.
            wall_timeout_sec=800.0,
            token_budget_input=450_000,
            token_budget_output=24_000,
            orchestrator_rounds=1,
            child_timeout_soft=150.0,
            child_timeout_hard=180.0,
            final_reserve_sec=90.0,
            child_count=2,
            child_max_rounds=14,
            llm_timeout_fallback_sec=max(
                1.0, float(config.AUTOMATION_LLM_TIMEOUT_FALLBACK_SEC)
            ),
            context_input_budget_chars=max(1, int(config.AGENT_INPUT_BUDGET_CHARS)),
            context_output_reserve_chars=max(0, int(config.AGENT_OUTPUT_RESERVE_CHARS)),
            context_hard_limit_chars=max(1, int(config.AGENT_CONTEXT_CHAR_LIMIT)),
            compress_threshold_chars=80_000,
            tool_result_file_threshold_chars=2_000,
            cache_discount_percent=95,
            retry_attempts=max(1, int(config.AUTOMATION_RETRY_ATTEMPTS)),
            stall_similarity=0.9,
            feasibility_history_percentile=0.75,
            feasibility_single_tokens_per_unit=7_500,
            feasibility_single_duration_ms_per_unit=9_000,
            feasibility_delegated_tokens_per_unit=9_000,
            feasibility_delegated_duration_ms_per_unit=10_000,
            feasibility_delegated_base_tokens=12_000,
            feasibility_delegated_base_duration_ms=18_000,
            feasibility_max_single_units=8,
            quality_warn_below=55,
            quality_observe_below=65,
            quality_to_outcome=True,
            child_cap=2,
            concurrency_cap=2,
            wave_profile=_wave_profile_defaults(),
            news_request_stale_days=0,
            default_model_alias=None,
            tool_groups=_tool_group_defaults(),
            validation_contract=validation_contract_defaults(),
            notify=notification_config_defaults(),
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
            "feasibility_single_tokens_per_unit": (1, 1_000_000),
            "feasibility_single_duration_ms_per_unit": (1, 3_600_000),
            "feasibility_delegated_tokens_per_unit": (1, 1_000_000),
            "feasibility_delegated_duration_ms_per_unit": (1, 3_600_000),
            "feasibility_delegated_base_tokens": (0, 1_000_000),
            "feasibility_delegated_base_duration_ms": (0, 3_600_000),
            "feasibility_max_single_units": (1, 100),
            "quality_warn_below": (0, 100),
            "quality_observe_below": (0, 100),
            "child_cap": (1, 8),
            "concurrency_cap": (1, 8),
            "news_request_stale_days": (0, 30),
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
            "stall_similarity": (0.0, 1.0),
            "feasibility_history_percentile": (0.0, 1.0),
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
            if not math.isfinite(parsed) or parsed < minimum or parsed > maximum:
                raise ValueError(f"{name} 必须在 {minimum:g}..{maximum:g} 之间")
            values[name] = parsed

        if "quality_to_outcome" in raw:
            enabled = raw["quality_to_outcome"]
            if not isinstance(enabled, bool):
                raise ValueError("quality_to_outcome 必须是布尔值")
            values["quality_to_outcome"] = enabled

        if "wave_profile" in raw:
            profile = raw["wave_profile"]
            if not isinstance(profile, Mapping):
                raise ValueError("wave_profile 必须是对象")
            unknown_depths = sorted(set(profile) - {"focused", "comprehensive"})
            if unknown_depths:
                raise ValueError(f"wave_profile 未知深度: {', '.join(unknown_depths)}")
            normalized_profile = _wave_profile_defaults()
            for depth, raw_policy in profile.items():
                if not isinstance(raw_policy, Mapping):
                    raise ValueError(f"wave_profile.{depth} 必须是对象")
                unknown_keys = sorted(
                    set(raw_policy)
                    - {"initial_child_count", "max_waves", "max_followup_children"}
                )
                if unknown_keys:
                    raise ValueError(
                        f"wave_profile.{depth} 未知字段: {', '.join(unknown_keys)}"
                    )
                for key, raw_value in raw_policy.items():
                    if isinstance(raw_value, bool):
                        raise ValueError(f"wave_profile.{depth}.{key} 必须是整数")
                    try:
                        parsed = int(raw_value)
                    except (TypeError, ValueError, OverflowError) as exc:
                        raise ValueError(
                            f"wave_profile.{depth}.{key} 必须是整数"
                        ) from exc
                    minimum = 0 if key == "max_followup_children" else 1
                    maximum = 8 if key != "max_waves" else 10
                    if parsed < minimum or parsed > maximum:
                        raise ValueError(
                            f"wave_profile.{depth}.{key} 必须在 {minimum}..{maximum} 之间"
                        )
                    normalized_profile[str(depth)][str(key)] = parsed
            values["wave_profile"] = normalized_profile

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

        if "validation_contract" in raw:
            values["validation_contract"] = validate_validation_contract(
                raw.get("validation_contract")
            )

        if "notify" in raw:
            values["notify"] = validate_notification_config(raw.get("notify"))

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
        if int(values["quality_warn_below"]) > int(values["quality_observe_below"]):
            raise ValueError("quality_warn_below 不得大于 quality_observe_below")
        child_cap = int(values["child_cap"])
        if int(values["concurrency_cap"]) > child_cap:
            raise ValueError("concurrency_cap 不得大于 child_cap")
        for depth, policy in values["wave_profile"].items():
            if int(policy["initial_child_count"]) > child_cap:
                raise ValueError(
                    f"wave_profile.{depth}.initial_child_count 不得大于 child_cap"
                )
            if int(policy["max_followup_children"]) > child_cap:
                raise ValueError(
                    f"wave_profile.{depth}.max_followup_children 不得大于 child_cap"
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
        payload = _decode_payload(row["payload"])
        missing = sorted(CORE_PARAMETER_FIELDS - set(payload))
        if missing:
            logger.warning(
                "automation_config missing core parameter fields; using legacy defaults: %s",
                ", ".join(missing),
            )
        settings = AutomationEngineConfig.from_payload(payload)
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


@dataclass(frozen=True)
class WorkflowConfig:
    """Independent workflow allowance; never feeds the legacy budget splitter."""

    workflow_input_tokens: int = 300_000
    workflow_output_tokens: int = 30_000
    workflow_max_rounds: int = 14
    workflow_wall_timeout_sec: int = 800
    workflow_wrapup_window_sec: int = 300


def get_workflow_config() -> WorkflowConfig:
    values = asdict(WorkflowConfig())
    for key, default in values.items():
        raw = os.environ.get(f"MYFUND_{key.upper()}", str(default))
        try:
            value = int(raw)
        except ValueError as exc:
            raise ValueError(f"{key} 必须是正整数") from exc
        if value <= 0:
            raise ValueError(f"{key} 必须是正整数")
        values[key] = value
    return WorkflowConfig(**values)


def save_automation_config(
    payload: Mapping[str, Any], *, updated_by: int | None
) -> AutomationConfigDocument:
    settings = AutomationEngineConfig.from_payload(payload)
    encoded = json.dumps(settings.to_dict(), ensure_ascii=False, separators=(",", ":"))
    updated_at = format_utc_storage()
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
