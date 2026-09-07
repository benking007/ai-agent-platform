"""DB-backed specialist subagent registry and runtime configuration resolver."""

from __future__ import annotations

import copy
import hashlib
import json
import logging
import math
import re
import threading
import time
from collections.abc import Mapping, Sequence
from typing import Any

from .automation_policy import (
    AUTOMATION_CHILD_DENIED_TOOLS,
    AUTOMATION_TOOL_GROUPS,
)
from .db import get_conn, table_columns

logger = logging.getLogger(__name__)

CACHE_TTL_SEC = 30.0
_CACHE_LOCK = threading.RLock()
_CACHE: tuple[float, list[dict[str, Any]]] | None = None

_NAME_RE = re.compile(r"^[a-z][a-z0-9_]{1,63}$")
_CONSTRAINT_FILE_RE = re.compile(r"^AGENTS\.[A-Za-z0-9_-]{1,96}\.md$")
_AUDIT_LEVELS = frozenset({"strict", "trace", "summary"})
_JSON_FIELDS = frozenset(
    {
        "tool_whitelist",
        "tool_groups_override",
        "token_quota",
        "fallback_policy",
        "params_schema",
    }
)
REGISTRY_CONFIG_FIELDS = (
    "name",
    "display_name",
    "description",
    "enabled",
    "agent_type",
    "model_alias",
    "constraint_file",
    "prompt_override",
    "tool_whitelist",
    "tool_groups_override",
    "readonly",
    "max_react_steps",
    "token_quota",
    "timeout_seconds",
    "audit_level",
    "fallback_policy",
    "params_schema",
)
_OPTIONAL_TEXT_FIELDS = frozenset({"model_alias", "constraint_file", "prompt_override"})
_GENERIC_DESCRIPTIONS = frozenset(
    {
        "处理金融问题",
        "处理金融任务",
        "金融助手",
        "金融分析助手",
        "执行金融分析",
    }
)


def _group_switches(*enabled: str) -> dict[str, bool]:
    selected = set(enabled)
    return {name: name in selected for name in AUTOMATION_TOOL_GROUPS}


BUILTIN_SUBAGENTS: tuple[dict[str, Any], ...] = (
    {
        "name": "data_fetcher",
        "display_name": "多源数据采集员",
        "description": (
            "批量拉取多个标的的实时行情、历史行情、财务指标和运行快照；"
            "仅在主代理需要并行完成多标的、多口径结构化取数时使用。"
        ),
        "enabled": True,
        "agent_type": "executor",
        "model_alias": "flash",
        "constraint_file": None,
        "prompt_override": (
            "只负责结构化取数与口径标注，不做投资结论；缺失值必须明确标记。"
        ),
        "tool_whitelist": [],
        "tool_groups_override": _group_switches(
            "run_workspace", "market_quotes", "financials", "funds_etf"
        ),
        "readonly": True,
        "max_react_steps": 8,
        "token_quota": {"input_tokens": 24000, "output_tokens": 6000},
        "timeout_seconds": 120,
        "audit_level": "strict",
        "fallback_policy": {"on_source_failure": "mark_gap"},
        "params_schema": {
            "type": "object",
            "properties": {
                "symbols": {"type": "array", "items": {"type": "string"}},
                "metrics": {"type": "array", "items": {"type": "string"}},
                "date_range": {"type": "string"},
            },
            "required": ["symbols"],
            "additionalProperties": False,
            "examples": [{"symbols": ["600519.SH"], "metrics": ["quote"]}],
        },
    },
    {
        "name": "news_sentinel",
        "display_name": "新闻事件哨兵",
        "description": (
            "采集并核验指定标的的当日新闻、快讯、公告与公司事件；"
            "仅在事件驱动分析或空新闻结论需要内部源与公开 Web 双源回证时使用。"
        ),
        "enabled": True,
        "agent_type": "executor",
        "model_alias": "pro",
        "constraint_file": None,
        "prompt_override": (
            "内部新闻源优先，公开 Web 独立复核；不得把单一来源或未证实消息写成事实。"
        ),
        "tool_whitelist": [],
        "tool_groups_override": _group_switches(
            "run_workspace", "research_news", "general_data_web"
        ),
        "readonly": True,
        "max_react_steps": 8,
        "token_quota": {"input_tokens": 36000, "output_tokens": 8000},
        "timeout_seconds": 150,
        "audit_level": "strict",
        "fallback_policy": {"on_source_failure": "cross_check_then_mark_unverified"},
        "params_schema": {
            "type": "object",
            "properties": {
                "symbols": {"type": "array", "items": {"type": "string"}},
                "event_window": {"type": "string"},
                "keywords": {"type": "array", "items": {"type": "string"}},
            },
            "required": ["symbols"],
            "additionalProperties": False,
            "examples": [{"symbols": ["600519.SH"], "event_window": "today"}],
        },
    },
    {
        "name": "quant_analyst",
        "display_name": "量化指标分析员",
        "description": (
            "基于主代理已取得的数据文件完成指标加工、历史样本统计和数值一致性检查；"
            "不自行扩展新闻检索或未授权外部数据源。"
        ),
        "enabled": True,
        "agent_type": "executor",
        "model_alias": "pro",
        "constraint_file": None,
        "prompt_override": (
            "只基于传入数据和运行快照计算，逐项写明公式、样本区间与缺失口径。"
        ),
        "tool_whitelist": ["read_run_file", "read_snapshot_file"],
        "tool_groups_override": _group_switches("run_workspace"),
        "readonly": True,
        "max_react_steps": 8,
        "token_quota": {"input_tokens": 32000, "output_tokens": 10000},
        "timeout_seconds": 180,
        "audit_level": "strict",
        "fallback_policy": {"on_missing_input": "return_partial"},
        "params_schema": {
            "type": "object",
            "properties": {
                "dataset_refs": {"type": "array", "items": {"type": "string"}},
                "calculations": {"type": "array", "items": {"type": "string"}},
            },
            "required": ["dataset_refs", "calculations"],
            "additionalProperties": False,
            "examples": [
                {
                    "dataset_refs": ["inputs/sample.json"],
                    "calculations": ["20日波动率"],
                }
            ],
        },
    },
    {
        "name": "compliance_guard",
        "display_name": "合规风险核查员",
        "description": (
            "按明确规则核查持仓集中度、流动性、涨跌幅异动和数据缺口；"
            "仅在已有持仓或行情输入需要逐条风险红线判定与解释时使用。"
        ),
        "enabled": True,
        "agent_type": "executor",
        "model_alias": "flash",
        "constraint_file": None,
        "prompt_override": (
            "确定性规则优先；规则、阈值或持仓数据缺失时返回待核项，不推测合规结论。"
        ),
        "tool_whitelist": [],
        "tool_groups_override": _group_switches(
            "run_workspace", "market_quotes", "funds_etf", "catalog_watchlist"
        ),
        "readonly": True,
        "max_react_steps": 6,
        "token_quota": {"input_tokens": 20000, "output_tokens": 6000},
        "timeout_seconds": 120,
        "audit_level": "strict",
        "fallback_policy": {"on_missing_rule": "return_partial"},
        "params_schema": {
            "type": "object",
            "properties": {
                "position_refs": {"type": "array", "items": {"type": "string"}},
                "rules": {"type": "array", "items": {"type": "string"}},
            },
            "required": ["position_refs", "rules"],
            "additionalProperties": False,
            "examples": [
                {"position_refs": ["inputs/positions.json"], "rules": ["集中度"]}
            ],
        },
    },
    {
        "name": "data_verifier",
        "display_name": "独立数据复核员",
        "description": (
            "独立回证主代理或其他子代理产物中的数值、日期、来源定位与口径一致性；"
            "仅在已有结论需要第二来源复查或证据链验收时使用。"
        ),
        "enabled": True,
        "agent_type": "executor",
        "model_alias": "flash",
        "constraint_file": None,
        "prompt_override": (
            "逐条验证声明与证据定位；无法独立确认的声明必须标记未验证，不得补猜。"
        ),
        "tool_whitelist": [],
        "tool_groups_override": _group_switches(*AUTOMATION_TOOL_GROUPS),
        "readonly": True,
        "max_react_steps": 8,
        "token_quota": {"input_tokens": 28000, "output_tokens": 7000},
        "timeout_seconds": 150,
        "audit_level": "strict",
        "fallback_policy": {"on_conflict": "report_both_sources"},
        "params_schema": {
            "type": "object",
            "properties": {
                "claims": {"type": "array", "items": {"type": "string"}},
                "evidence_refs": {"type": "array", "items": {"type": "string"}},
            },
            "required": ["claims"],
            "additionalProperties": False,
            "examples": [{"claims": ["样例声明"], "evidence_refs": []}],
        },
    },
)


def registry_schema_ready(conn) -> bool:
    return bool(table_columns(conn, "subagent_registry")) and bool(
        table_columns(conn, "subagent_registry_version")
    )


def _json_dump(value: Any) -> str:
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    )


def _json_load(value: Any, fallback: Any) -> Any:
    if isinstance(value, (dict, list)):
        return copy.deepcopy(value)
    if value is None or value == "":
        return copy.deepcopy(fallback)
    try:
        decoded = json.loads(
            value.decode("utf-8", errors="replace")
            if isinstance(value, (bytes, bytearray))
            else str(value)
        )
    except (TypeError, ValueError):
        return copy.deepcopy(fallback)
    return decoded


def _row_dict(row: Any) -> dict[str, Any]:
    if isinstance(row, dict):
        return dict(row)
    keys = row.keys() if hasattr(row, "keys") else []
    return {key: row[key] for key in keys}


def _bounded_mapping(value: Any, field: str, *, max_chars: int = 16000) -> dict:
    if not isinstance(value, Mapping):
        raise TypeError(f"{field} 必须是 JSON 对象")
    result = copy.deepcopy(dict(value))
    if len(_json_dump(result)) > max_chars:
        raise ValueError(f"{field} 内容过长")
    return result


def _normalize_params_schema(value: Any) -> dict | None:
    if value is None:
        return None
    schema = _bounded_mapping(value, "params_schema")
    if schema.get("type", "object") != "object":
        raise ValueError("params_schema.type 仅支持 object")
    properties = schema.get("properties", {})
    if not isinstance(properties, Mapping):
        raise TypeError("params_schema.properties 必须是对象")
    required = schema.get("required", [])
    if not isinstance(required, list) or any(not isinstance(v, str) for v in required):
        raise ValueError("params_schema.required 必须是字符串数组")
    missing = sorted(set(required) - set(properties))
    if missing:
        raise ValueError(f"params_schema.required 未声明属性: {', '.join(missing)}")
    return schema


def normalize_subagent_config(payload: Mapping[str, Any]) -> dict[str, Any]:
    """Validate and normalize one complete registry configuration."""
    values = dict(payload)
    unknown = sorted(set(values) - set(REGISTRY_CONFIG_FIELDS))
    if unknown:
        raise ValueError(f"未知字段: {', '.join(unknown)}")

    name = str(values.get("name") or "").strip()
    if not _NAME_RE.fullmatch(name):
        raise ValueError("name 必须是 2-64 位小写 snake_case 标识")
    display_name = str(values.get("display_name") or "").strip()
    if not display_name or len(display_name) > 128:
        raise ValueError("display_name 长度必须在 1..128 之间")
    description = " ".join(str(values.get("description") or "").split())
    if len(description) < 12 or len(description) > 512:
        raise ValueError("description 长度必须在 12..512 之间")
    compact_description = re.sub(r"[\s，。；、,.!?！？]", "", description)
    if compact_description in _GENERIC_DESCRIPTIONS:
        raise ValueError("description 过于宽泛，请写明职责、输入和适用场景")

    for field_name, default in (("enabled", True), ("readonly", True)):
        raw = values.get(field_name, default)
        if not isinstance(raw, bool):
            raise TypeError(f"{field_name} 必须是布尔值")
        values[field_name] = raw

    agent_type = str(values.get("agent_type") or "executor").strip()
    if agent_type != "executor":
        raise ValueError("Phase A 仅支持 agent_type=executor")

    normalized: dict[str, Any] = {
        "name": name,
        "display_name": display_name,
        "description": description,
        "enabled": values["enabled"],
        "agent_type": agent_type,
    }
    for field_name in _OPTIONAL_TEXT_FIELDS:
        raw = values.get(field_name)
        text = str(raw).strip() if raw is not None else ""
        limit = (
            30000
            if field_name == "prompt_override"
            else (255 if field_name == "constraint_file" else 64)
        )
        if len(text) > limit:
            raise ValueError(f"{field_name} 最长 {limit} 字符")
        normalized[field_name] = text or None
    constraint = normalized["constraint_file"]
    if constraint and not _CONSTRAINT_FILE_RE.fullmatch(constraint):
        raise ValueError("constraint_file 必须是安全的 AGENTS.<name>.md 文件名")

    whitelist = values.get("tool_whitelist", [])
    if not isinstance(whitelist, list) or any(
        not isinstance(v, str) for v in whitelist
    ):
        raise ValueError("tool_whitelist 必须是字符串数组")
    known_tools = {
        tool for members in AUTOMATION_TOOL_GROUPS.values() for tool in members
    }
    unknown_tools = sorted(set(whitelist) - known_tools)
    if unknown_tools:
        raise ValueError(f"未知或非只读工具: {', '.join(unknown_tools)}")
    normalized["tool_whitelist"] = list(dict.fromkeys(whitelist))

    overrides = values.get("tool_groups_override")
    if overrides is not None:
        overrides = _bounded_mapping(overrides, "tool_groups_override", max_chars=4000)
        unknown_groups = sorted(set(overrides) - set(AUTOMATION_TOOL_GROUPS))
        if unknown_groups:
            raise ValueError(f"未知工具组: {', '.join(unknown_groups)}")
        for key, enabled in overrides.items():
            if not isinstance(enabled, bool):
                raise TypeError(f"tool_groups_override.{key} 必须是布尔值")
        overrides = {str(key): value for key, value in overrides.items()}
    normalized["tool_groups_override"] = overrides
    normalized["readonly"] = values["readonly"]

    integer_specs = (
        ("max_react_steps", 8, 1, 100),
        ("timeout_seconds", 120, 1, 3600),
    )
    for field_name, default, minimum, maximum in integer_specs:
        raw = values.get(field_name, default)
        if isinstance(raw, bool):
            raise TypeError(f"{field_name} 必须是整数")
        try:
            number = int(raw)
        except (TypeError, ValueError, OverflowError) as exc:
            raise ValueError(f"{field_name} 必须是整数") from exc
        if number < minimum or number > maximum:
            raise ValueError(f"{field_name} 必须在 {minimum}..{maximum} 之间")
        normalized[field_name] = number

    quota = values.get("token_quota")
    if quota is not None:
        quota = _bounded_mapping(quota, "token_quota", max_chars=2000)
        unknown_quota = sorted(set(quota) - {"input_tokens", "output_tokens"})
        if unknown_quota:
            raise ValueError(f"token_quota 未知字段: {', '.join(unknown_quota)}")
        if not quota:
            raise ValueError("token_quota 不能为空对象；不覆盖时请传 null")
        for key, raw in quota.items():
            if isinstance(raw, bool):
                raise TypeError(f"token_quota.{key} 必须是正整数")
            try:
                number = int(raw)
            except (TypeError, ValueError, OverflowError) as exc:
                raise ValueError(f"token_quota.{key} 必须是正整数") from exc
            if number < 1 or number > 2_000_000:
                raise ValueError(f"token_quota.{key} 必须在 1..2000000 之间")
            quota[key] = number
    normalized["token_quota"] = quota

    audit_level = str(values.get("audit_level") or "strict").strip().lower()
    if audit_level not in _AUDIT_LEVELS:
        raise ValueError("audit_level 仅支持 strict/trace/summary")
    normalized["audit_level"] = audit_level
    normalized["fallback_policy"] = (
        _bounded_mapping(values["fallback_policy"], "fallback_policy")
        if values.get("fallback_policy") is not None
        else None
    )
    normalized["params_schema"] = _normalize_params_schema(values.get("params_schema"))
    return normalized


def validate_model_alias(conn, model_alias: str | None) -> None:
    if not model_alias:
        return
    row = conn.execute(
        "SELECT id FROM model WHERE `key` = ? AND enabled = 1 LIMIT 1",
        (model_alias,),
    ).fetchone()
    if row is None:
        raise ValueError("model_alias 不存在或未启用")


def encode_registry_values(config_value: Mapping[str, Any]) -> list[Any]:
    values: list[Any] = []
    for name in REGISTRY_CONFIG_FIELDS:
        value = config_value.get(name)
        if name in _JSON_FIELDS and value is not None:
            value = _json_dump(value)
        elif name in {"enabled", "readonly"}:
            value = 1 if value else 0
        values.append(value)
    return values


def decode_registry_row(row: Any, *, source: str = "db") -> dict[str, Any]:
    raw = _row_dict(row)
    for name in _JSON_FIELDS:
        fallback = [] if name == "tool_whitelist" else None
        raw[name] = _json_load(raw.get(name), fallback)
    raw["enabled"] = bool(raw.get("enabled"))
    raw["readonly"] = bool(raw.get("readonly"))
    raw["version"] = int(raw.get("version") or 0)
    raw["source"] = source
    return raw


def snapshot_config(row_or_config: Mapping[str, Any]) -> dict[str, Any]:
    return {
        name: copy.deepcopy(row_or_config.get(name)) for name in REGISTRY_CONFIG_FIELDS
    }


def record_registry_version(
    conn,
    row: Any,
    *,
    created_by: str,
    change_note: str,
) -> dict[str, Any]:
    decoded = decode_registry_row(row)
    snapshot = snapshot_config(decoded)
    encoded = _json_dump(snapshot)
    digest = hashlib.sha256(encoded.encode("utf-8")).hexdigest()
    cursor = conn.execute(
        "INSERT INTO subagent_registry_version "
        "(subagent_id, version, snapshot_json, content_hash, created_by, change_note) "
        "VALUES (?, ?, ?, ?, ?, ?)",
        (
            int(decoded["id"]),
            int(decoded["version"]),
            encoded,
            digest,
            str(created_by or "system")[:64],
            str(change_note or "")[:2048],
        ),
    )
    saved = conn.execute(
        "SELECT * FROM subagent_registry_version WHERE id = ?",
        (cursor.lastrowid,),
    ).fetchone()
    return decode_version_row(saved, current_version=int(decoded["version"]))


def decode_version_row(
    row: Any, *, current_version: int | None = None
) -> dict[str, Any]:
    raw = _row_dict(row)
    raw["version"] = int(raw.get("version") or 0)
    if "snapshot_json" in raw:
        raw["snapshot"] = _json_load(raw.pop("snapshot_json"), {})
    if current_version is not None:
        raw["is_current"] = raw["version"] == int(current_version)
    return raw


def verified_version_snapshot(row: Any) -> dict[str, Any]:
    raw = _row_dict(row)
    snapshot = _json_load(raw.get("snapshot_json"), {})
    if not isinstance(snapshot, Mapping):
        raise TypeError("历史版本快照损坏")
    digest = hashlib.sha256(_json_dump(snapshot).encode("utf-8")).hexdigest()
    if digest != str(raw.get("content_hash") or ""):
        raise ValueError("历史版本快照完整性校验失败")
    return dict(snapshot)


def seed_builtin_subagents(conn) -> int:
    """Insert the five built-ins only when the registry table is empty."""
    if not registry_schema_ready(conn):
        return 0
    row = conn.execute("SELECT COUNT(*) AS n FROM subagent_registry").fetchone()
    if row is not None and int(row["n"] or 0) != 0:
        return 0
    columns = ", ".join(REGISTRY_CONFIG_FIELDS)
    placeholders = ", ".join("?" for _ in REGISTRY_CONFIG_FIELDS)
    inserted = 0
    conn.execute("SAVEPOINT subagent_seed")
    try:
        for raw in BUILTIN_SUBAGENTS:
            config_value = normalize_subagent_config(raw)
            cursor = conn.execute(
                f"INSERT INTO subagent_registry ({columns}, version) "
                f"VALUES ({placeholders}, 1)",
                encode_registry_values(config_value),
            )
            saved = conn.execute(
                "SELECT * FROM subagent_registry WHERE id = ?", (cursor.lastrowid,)
            ).fetchone()
            record_registry_version(
                conn,
                saved,
                created_by="system:seed",
                change_note="内置种子",
            )
            inserted += 1
    except Exception:
        conn.execute("ROLLBACK TO SAVEPOINT subagent_seed")
        conn.execute("RELEASE SAVEPOINT subagent_seed")
        raise
    conn.execute("RELEASE SAVEPOINT subagent_seed")
    invalidate_subagent_registry_cache()
    return inserted


def invalidate_subagent_registry_cache() -> None:
    global _CACHE
    with _CACHE_LOCK:
        _CACHE = None


def _fallback_configs() -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for index, raw in enumerate(BUILTIN_SUBAGENTS, start=1):
        item = normalize_subagent_config(raw)
        item.update(
            {
                "id": -index,
                "version": 1,
                "created_at": None,
                "updated_at": None,
                "source": "builtin_fallback",
                "storage_available": False,
            }
        )
        rows.append(item)
    return rows


def _load_registry() -> list[dict[str, Any]]:
    try:
        with get_conn() as conn:
            rows = conn.execute(
                "SELECT * FROM subagent_registry ORDER BY id"
            ).fetchall()
    except Exception:  # registry must not break existing execution
        logger.warning(
            "subagent registry read failed; using builtin fallback", exc_info=True
        )
        return _fallback_configs()
    if not rows:
        logger.warning("subagent registry empty; using builtin fallback")
        return _fallback_configs()
    result: list[dict[str, Any]] = []
    for row in rows:
        decoded = decode_registry_row(row)
        try:
            normalized = normalize_subagent_config(snapshot_config(decoded))
        except (TypeError, ValueError):
            logger.warning(
                "invalid subagent registry row skipped name=%s",
                decoded.get("name"),
                exc_info=True,
            )
            continue
        decoded.update(normalized)
        decoded["storage_available"] = True
        result.append(decoded)
    return result


def _registry(*, force: bool = False) -> list[dict[str, Any]]:
    global _CACHE
    now = time.monotonic()
    with _CACHE_LOCK:
        if not force and _CACHE is not None and _CACHE[0] > now:
            return copy.deepcopy(_CACHE[1])
        rows = _load_registry()
        _CACHE = (now + CACHE_TTL_SEC, rows)
        return copy.deepcopy(rows)


def get_enabled_subagents(*, force: bool = False) -> list[dict[str, Any]]:
    """Hot-readable runtime API consumed by Phase B dispatch."""
    return [row for row in _registry(force=force) if row.get("enabled")]


def get_subagent(
    name: str, *, include_disabled: bool = False, force: bool = False
) -> dict[str, Any] | None:
    normalized_name = str(name or "").strip().lower()
    for row in _registry(force=force):
        if row.get("name") != normalized_name:
            continue
        if row.get("enabled") or include_disabled:
            return row
        return None
    return None


def resolve_subagent_tools(
    config_value: Mapping[str, Any],
    *,
    global_groups: Mapping[str, Any] | None = None,
) -> list[str]:
    global_switches = {name: True for name in AUTOMATION_TOOL_GROUPS}
    if global_groups is not None:
        for name, enabled in global_groups.items():
            if name in global_switches:
                global_switches[name] = enabled is not False
    switches = dict(global_switches)
    overrides = config_value.get("tool_groups_override")
    if isinstance(overrides, Mapping):
        for name, enabled in overrides.items():
            if name in switches:
                # A specialist may narrow the globally enabled surface, but it
                # may never turn a globally disabled group back on.
                switches[name] = global_switches[name] and enabled is not False
    tools = list(
        dict.fromkeys(
            tool
            for group, members in AUTOMATION_TOOL_GROUPS.items()
            if switches[group]
            for tool in members
        )
    )
    whitelist = config_value.get("tool_whitelist")
    if isinstance(whitelist, Sequence) and not isinstance(whitelist, (str, bytes)):
        selected = {str(tool) for tool in whitelist}
        if selected:
            tools = [tool for tool in tools if tool in selected]
    if config_value.get("readonly", True):
        tools = [tool for tool in tools if tool not in AUTOMATION_CHILD_DENIED_TOOLS]
    return tools


def _matches_json_type(value: Any, expected: str) -> bool:
    if expected == "string":
        return isinstance(value, str)
    if expected == "array":
        return isinstance(value, list)
    if expected == "object":
        return isinstance(value, Mapping)
    if expected == "integer":
        return isinstance(value, int) and not isinstance(value, bool)
    if expected == "number":
        return (
            isinstance(value, (int, float))
            and not isinstance(value, bool)
            and math.isfinite(float(value))
        )
    if expected == "boolean":
        return isinstance(value, bool)
    if expected == "null":
        return value is None
    return True


def _validate_json_value(value: Any, schema: Mapping[str, Any], path: str) -> None:
    expected = schema.get("type")
    expected_types = expected if isinstance(expected, list) else [expected]
    if expected and not any(
        _matches_json_type(value, str(item)) for item in expected_types
    ):
        raise ValueError(f"参数 {path} 类型不符合 schema")
    enum_values = schema.get("enum")
    if isinstance(enum_values, list) and value not in enum_values:
        raise ValueError(f"参数 {path} 不在允许值内")
    if isinstance(value, str):
        minimum = schema.get("minLength")
        maximum = schema.get("maxLength")
        if isinstance(minimum, int) and len(value) < minimum:
            raise ValueError(f"参数 {path} 长度小于 {minimum}")
        if isinstance(maximum, int) and len(value) > maximum:
            raise ValueError(f"参数 {path} 长度大于 {maximum}")
    if isinstance(value, list):
        minimum = schema.get("minItems")
        maximum = schema.get("maxItems")
        if isinstance(minimum, int) and len(value) < minimum:
            raise ValueError(f"参数 {path} 条目少于 {minimum}")
        if isinstance(maximum, int) and len(value) > maximum:
            raise ValueError(f"参数 {path} 条目多于 {maximum}")
        item_schema = schema.get("items")
        if isinstance(item_schema, Mapping):
            for index, item in enumerate(value):
                _validate_json_value(item, item_schema, f"{path}[{index}]")
    if isinstance(value, Mapping):
        properties = schema.get("properties")
        properties = properties if isinstance(properties, Mapping) else {}
        required = schema.get("required")
        required = required if isinstance(required, list) else []
        missing = [str(key) for key in required if key not in value]
        if missing:
            raise ValueError(f"参数 {path} 缺少必填字段: {', '.join(missing)}")
        if schema.get("additionalProperties") is False:
            unknown = sorted(str(key) for key in set(value) - set(properties))
            if unknown:
                raise ValueError(f"参数 {path} 含未知字段: {', '.join(unknown)}")
        for key, item in value.items():
            declaration = properties.get(key)
            if isinstance(declaration, Mapping):
                _validate_json_value(item, declaration, f"{path}.{key}")


def validate_subagent_params(
    params: Mapping[str, Any] | None,
    schema: Mapping[str, Any] | None,
) -> dict[str, Any]:
    normalized = dict(params or {})
    if not schema:
        return normalized
    _validate_json_value(normalized, schema, "params")
    return normalized


def suggest_subagents(task: str, *, top_k: int = 3) -> list[dict[str, Any]]:
    """Return enabled registry entries ranked by lightweight task relevance.

    This is advisory only: callers still decide whether to dispatch.  The
    scorer deliberately stays dependency-free and hot-reads the registry.
    """

    text = re.sub(r"\s+", " ", str(task or "").strip().lower())
    if not text:
        return []
    latin = set(re.findall(r"[a-z0-9_]{2,}", text))
    cjk = "".join(re.findall(r"[\u4e00-\u9fff]", text))
    grams = {cjk[index : index + 2] for index in range(max(0, len(cjk) - 1))}
    scored: list[tuple[int, str, dict[str, Any]]] = []
    for config_value in get_enabled_subagents():
        haystack = " ".join(
            str(config_value.get(key) or "").lower()
            for key in ("name", "display_name", "description")
        )
        hay_latin = set(re.findall(r"[a-z0-9_]{2,}", haystack))
        hay_cjk = "".join(re.findall(r"[\u4e00-\u9fff]", haystack))
        hay_grams = {
            hay_cjk[index : index + 2] for index in range(max(0, len(hay_cjk) - 1))
        }
        name = str(config_value.get("name") or "")
        display_name = str(config_value.get("display_name") or "")
        score = 4 * len(latin & hay_latin) + len(grams & hay_grams)
        if name and name.lower() in text:
            score += 20
        if display_name and display_name.lower() in text:
            score += 20
        if score <= 0:
            continue
        scored.append((score, name, config_value))
    scored.sort(key=lambda item: (-item[0], item[1]))
    return [
        {
            "name": item.get("name"),
            "display_name": item.get("display_name"),
            "description": item.get("description"),
            "model_alias": item.get("model_alias"),
            "relevance_score": score,
        }
        for score, _name, item in scored[: max(1, min(10, int(top_k)))]
    ]


def fixed_sample_params(schema: Mapping[str, Any] | None) -> dict[str, Any]:
    if not schema:
        return {"sample": "registry-dry-run"}
    examples = schema.get("examples")
    if isinstance(examples, list) and examples and isinstance(examples[0], Mapping):
        return dict(examples[0])
    properties = schema.get("properties") or {}
    sample: dict[str, Any] = {}
    for key in schema.get("required") or []:
        declaration = properties.get(key) or {}
        if "example" in declaration:
            sample[key] = declaration["example"]
            continue
        expected = declaration.get("type")
        sample[key] = {
            "array": [],
            "object": {},
            "integer": 1,
            "number": 1.0,
            "boolean": True,
        }.get(expected, "sample")
    return sample


def assemble_subagent_preview(
    config_value: Mapping[str, Any],
    *,
    params: Mapping[str, Any] | None = None,
    global_groups: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    sample = (
        dict(params)
        if isinstance(params, Mapping)
        else fixed_sample_params(config_value.get("params_schema"))
    )
    validated = validate_subagent_params(sample, config_value.get("params_schema"))
    return {
        "status": "config_valid",
        "execution": "preview_only",
        "phase_b_required": True,
        "subagent": config_value.get("name"),
        "agent_type": config_value.get("agent_type"),
        "model_alias": config_value.get("model_alias"),
        "readonly": bool(config_value.get("readonly", True)),
        "max_react_steps": int(config_value.get("max_react_steps") or 8),
        "timeout_seconds": int(config_value.get("timeout_seconds") or 120),
        "token_quota": copy.deepcopy(config_value.get("token_quota")),
        "audit_level": config_value.get("audit_level"),
        "constraint_file": config_value.get("constraint_file"),
        "prompt_override": config_value.get("prompt_override"),
        "tools": resolve_subagent_tools(config_value, global_groups=global_groups),
        "params": validated,
    }
