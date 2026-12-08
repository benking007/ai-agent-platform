"""Library-backed workflow sentinels. No legacy task execution hooks."""

from __future__ import annotations

import asyncio
import hashlib
import json
import math
import operator
import re
import threading
import time
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

from . import config
from .script_fields import cache_fields, cached_fields, discover_fields, merge_outputs
from .watch_hours import watch_session
from .watch_messages import comparison_detail, format_watch_message
from .workflow import contract as _contract

# 类型集合与操作符取值来自 contracts/workflow-node-contract.json；NUMERIC_OPS 只补运算实现。
SENTINEL_TYPES = _contract.SENTINEL_TYPES
OPS = _contract.OPS
NUMERIC_OPS = {
    "eq": (operator.eq, "=="),
    "ne": (operator.ne, "!="),
    "gt": (operator.gt, ">"),
    "gte": (operator.ge, ">="),
    "lt": (operator.lt, "<"),
    "lte": (operator.le, "<="),
    "between": (lambda x, bounds: bounds[0] <= x <= bounds[1], "between"),
    "not_between": (lambda x, bounds: not bounds[0] <= x <= bounds[1], "not_between"),
}
RANGE_OPS = frozenset({"between", "not_between"})
if (
    frozenset(NUMERIC_OPS) - RANGE_OPS != _contract.COMPARE_FIELD_OPS
    or not RANGE_OPS <= OPS
):
    raise RuntimeError("NUMERIC_OPS 与契约 sentinel.compare_field_ops 不一致")
KEY_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,127}$")


class NoHit(Exception):
    """Successful silent terminal state, caught only by the workflow runner."""


def workflow_graph(definition: Any) -> dict | None:
    if isinstance(definition, str):
        try:
            definition = json.loads(definition)
        except ValueError:
            return None
    params = definition.get("params") if isinstance(definition, dict) else None
    graph = params.get("workflow") if isinstance(params, dict) else None
    from .workflow.lowering import lower_graph

    if not isinstance(graph, dict):
        return None
    try:
        return lower_graph(graph)
    except (ValueError, TypeError):
        # This reader also probes graph presence before save validation. Keep
        # invalid drafts visible so strict compilation reports the usual 422.
        return graph


def validate_node(node: dict) -> None:
    kind, data = node["type"], node["data"]
    if kind not in SENTINEL_TYPES:
        return
    if len(node["id"]) > 128:
        raise ValueError("哨兵节点 id 最长 128 字符")
    allowed = {
        "data_script": {
            "scriptKey",
            "params",
            "timeoutSec",
            "note",
            "scriptLabel",
            "scriptLabelEn",
        },
        "gate": {
            "field",
            "op",
            "value",
            "value2",
            "compareField",
            "onMiss",
            "sourceNodeId",
        },
        "watch": {
            "scriptKey",
            "params",
            "intervalSec",
            "field",
            "op",
            "value",
            "value2",
            "compareField",
            "cooldownSec",
            "dailyLimit",
            "offHours",
            "action",
            "scriptLabel",
            "scriptLabelEn",
        },
    }[kind]
    if set(data) - allowed:
        raise ValueError(f"{kind} 节点配置含不支持字段（禁止内联代码）")
    if kind in {"data_script", "watch"}:
        if not isinstance(data.get("scriptKey"), str) or not KEY_RE.fullmatch(
            data["scriptKey"]
        ):
            raise ValueError(f"{kind} scriptKey 无效")
        if not isinstance(data.get("params"), dict):
            raise ValueError(f"{kind} params 必须是对象")
        try:
            json.dumps(data["params"], allow_nan=False)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"{kind} params 必须是 JSON 对象") from exc
    if kind in {"gate", "watch"}:
        if not isinstance(data.get("field"), str) or not re.fullmatch(
            r"[^.\s]+(?:\.[^.\s]+)*", data["field"]
        ):
            raise ValueError(f"{kind} field 必填且必须是有效路径")
        if "compareField" in data:
            if not isinstance(data["compareField"], str) or not re.fullmatch(
                r"[^.\s]+(?:\.[^.\s]+)*", data["compareField"]
            ):
                raise ValueError(f"{kind} compareField 必须是有效路径")
            if data.get("op") not in _contract.COMPARE_FIELD_OPS:
                raise ValueError(f"{kind} compareField 仅支持 gt/gte/lt/lte/eq/ne")
        elif data.get("op") not in OPS or (
            "value" not in data and data.get("op") != "truthy"
        ):
            raise ValueError(f"{kind} op/value 无效")
    if data.get("op") in RANGE_OPS:
        bounds = (data.get("value"), data.get("value2"))
        if any(type(v) not in (int, float) or not math.isfinite(v) for v in bounds):
            raise ValueError(f"{kind} value/value2 必须是有限数值")
        if bounds[0] > bounds[1]:
            raise ValueError(f"{kind} value 必须 ≤ value2")
    if "value" in data:
        try:
            json.dumps(data["value"], allow_nan=False)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"{kind} value 必须是 JSON 值") from exc
    if kind == "gate" and data.get("onMiss") != _contract.GATE_ON_MISS:
        raise ValueError("gate onMiss 必须为 silent")
    if (
        kind == "gate"
        and "sourceNodeId" in data
        and (
            not isinstance(data.get("sourceNodeId"), str)
            or not data["sourceNodeId"].strip()
        )
    ):
        raise ValueError("gate sourceNodeId 必须是节点 id")
    if kind == "watch" and data.get("action") not in _contract.WATCH_ACTIONS:
        raise ValueError("watch action 无效")
    if kind == "watch" and not isinstance(data.get("offHours", False), bool):
        raise ValueError("watch offHours 必须是布尔值")
    for key, minimum, default in [
        ("timeoutSec", 1, _contract.SCRIPT_DEFAULT_TIMEOUT_SEC),
        ("intervalSec", _contract.WATCH_MIN_INTERVAL_SEC, None),
        ("cooldownSec", 0, _contract.WATCH_DEFAULT_COOLDOWN_SEC),
        ("dailyLimit", 0, None),
    ]:
        if key not in allowed:
            continue
        if key == "dailyLimit":
            if key not in data:
                continue
            if (
                isinstance(data[key], bool)
                or not isinstance(data[key], int)
                or not 0 <= data[key] <= _contract.WATCH_DAILY_LIMIT_MAX
            ):
                raise ValueError("watch dailyLimit 必须是 0–100 的整数")
        val = data.get(key, default)
        if (
            isinstance(val, bool)
            or not isinstance(val, (int, float))
            or not math.isfinite(val)
            or val < minimum
        ):
            raise ValueError(f"{kind} {key} 必须 ≥ {minimum}")
    if "note" in data and not isinstance(data["note"], str):
        raise ValueError("data_script note 必须是文本")


def ordered_nodes(graph: dict) -> list[dict]:
    """哨兵执行顺序 = 图层唯一的 Kahn 拓扑序（``app.workflow.graph.topological_order``）。"""
    from .workflow.graph import topological_order

    nodes = {n["id"]: n for n in graph["nodes"]}
    adj: dict[str, list[str]] = {key: [] for key in nodes}
    for edge in graph["edges"]:
        adj[edge["source"]].append(edge["target"])
    return [nodes[key] for key in topological_order(nodes, adj)]


def nearest_script(graph: dict, node_id: str) -> str | None:
    nodes = {n["id"]: n for n in graph["nodes"]}
    queue, seen = [node_id], {node_id}
    while queue:
        parents = {e["source"] for e in graph["edges"] if e["target"] in queue} - seen
        matches = sorted(key for key in parents if nodes[key]["type"] == "data_script")
        if len(matches) > 1:
            raise ValueError("工作流连线无效：gate 最近上游 data_script 不唯一")
        if matches:
            return matches[0]
        seen.update(parents)
        queue = list(parents)
    return None


_MATERIAL_ANCESTOR_TYPES = frozenset({"data_script", "data_api", "data_factor"})


def nearest_material_ancestor(graph: dict, node_id: str) -> str | None:
    """Phase 3：gate 可回退到最近的材料/脚本祖先（同层不唯一则报错）。"""
    nodes = {n["id"]: n for n in graph["nodes"]}
    queue, seen = [node_id], {node_id}
    while queue:
        parents = {e["source"] for e in graph["edges"] if e["target"] in queue} - seen
        matches = sorted(
            key
            for key in parents
            if nodes.get(key, {}).get("type") in _MATERIAL_ANCESTOR_TYPES
        )
        if len(matches) > 1:
            raise ValueError("工作流连线无效：gate 最近上游材料不唯一")
        if matches:
            return matches[0]
        seen.update(parents)
        queue = list(parents)
    return None


def _comparable_material(payload: Any, field: str) -> Any:
    """材料 payload 可能包一层 ``data``（与脚本 stdout 同形）；字段已在顶层则不拆。"""
    if not isinstance(payload, dict):
        return payload
    first = field.split(".", 1)[0] if field else ""
    if first and first in payload:
        return payload
    nested = payload.get("data")
    return nested if isinstance(nested, dict) else payload


def resolve_gate_source(graph: dict, node: dict) -> str | None:
    explicit = (node.get("data") or {}).get("sourceNodeId")
    if isinstance(explicit, str) and explicit.strip():
        return explicit.strip()
    return nearest_script(graph, node["id"]) or nearest_material_ancestor(
        graph, node["id"]
    )


def resolve_library_script(script_key: str) -> Path:
    if not KEY_RE.fullmatch(script_key):
        raise ValueError("scriptKey 无效")
    root = config.SERVICE_DIR / "data" / "scripts"
    path = root / script_key / "main.py"
    # Symlinks cannot escape either approved root.
    if path.exists():
        if not path.resolve().is_relative_to(root.resolve()):
            raise ValueError("脚本路径越界")
        return path
    root = config.SERVICE_DIR / "templates" / "task_scripts"
    path = root / f"{script_key}.py"
    if not path.resolve().is_relative_to(root.resolve()):
        raise ValueError("脚本路径越界")
    return path


def script_library() -> list[dict]:
    root = config.SERVICE_DIR
    discovered = cached_fields()
    keys = {p.parent.name for p in (root / "data/scripts").glob("*/main.py")}
    keys.update(p.stem for p in (root / "templates/task_scripts").glob("*.py"))
    items = []
    for key in sorted(keys):
        try:
            path = resolve_library_script(key)
            metadata_path = (
                path.with_name("metadata.json")
                if path.name == "main.py"
                else path.with_suffix(".json")
            )
            metadata = (
                json.loads(metadata_path.read_text()) if metadata_path.is_file() else {}
            )
            items.append(
                {
                    "scriptKey": key,
                    "title": metadata.get("title") or "",
                    "titleEn": metadata.get("titleEn") or "",
                    "description": metadata.get("description")
                    or f"脚本库引用：{key}（未提供参数说明）",
                    "descriptionEn": metadata.get("descriptionEn") or "",
                    "paramsSchema": metadata.get("paramsSchema", {"type": "object"}),
                    "source": "library" if path.name == "main.py" else "template",
                    "internal": metadata.get("internal", False) is True,
                    "watchVisible": metadata.get("watchVisible") is True,
                    "outputs": [
                        {**field, "labelEn": field.get("labelEn") or ""}
                        for field in merge_outputs(
                            metadata.get("outputs"), discovered.get(key, [])
                        )
                    ],
                    "metadataMissing": not metadata.get("paramsSchema")
                    and not metadata.get("outputs"),
                }
            )
        except (OSError, ValueError, TypeError, AttributeError):
            continue
    return items


def _decimal_reading(value: Any) -> Decimal:
    """Parse a reading without turning a decimal string into float."""
    if isinstance(value, bool) or value is None:
        raise TypeError("boolean is not a numeric reading")
    if isinstance(value, int):
        return Decimal(value)
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError("non-finite reading")
        return Decimal(str(value))
    if isinstance(value, str):
        text = value.strip().replace(",", "")
        if text.endswith(("%", "％")):
            text = text[:-1].strip()
        if not text:
            raise ValueError("empty reading")
        number = Decimal(text)
        if not number.is_finite():
            raise ValueError("non-finite reading")
        return number
    raise TypeError("not a numeric reading")


def _optional_decimal(value: Any) -> Decimal | None:
    try:
        return _decimal_reading(value)
    except (TypeError, ValueError, InvalidOperation, ArithmeticError):
        return None


def _compare_fields(data: Any, spec: dict) -> tuple[bool, bool, str]:
    field, op, other = spec["field"], spec["op"], spec["compareField"]
    prefix = f"{field} {op} {other}："
    suffix = "；compareField 优先，已忽略 value" if "value" in spec else ""
    raw = []
    for path in (field, other):
        current = data
        for part in path.split("."):
            if not isinstance(current, dict) or part not in current:
                return False, False, f"{prefix}读数缺失（{path} 缺失）{suffix}"
            current = current[part]
        if current is None or (isinstance(current, str) and not current.strip()):
            return False, False, f"{prefix}读数缺失（{path} 为空）{suffix}"
        raw.append(current)
    try:
        if any(isinstance(item, str) for item in raw):
            numbers = [_decimal_reading(item) for item in raw]
        else:
            numbers = []
            for current in raw:
                if isinstance(current, bool):
                    raise TypeError("boolean is not a numeric reading")
                number = float(current)
                if not math.isfinite(number):
                    raise ValueError("non-finite reading")
                numbers.append(number)
    except (TypeError, ValueError, InvalidOperation, OverflowError, ArithmeticError):
        return False, False, f"{prefix}读数无效（不可转为有限数值）{suffix}"
    fn, symbol = NUMERIC_OPS[op]
    hit = fn(*numbers)
    left, right = (str(number).removesuffix(".0") for number in numbers)
    return (
        True,
        hit,
        f"{prefix}{'命中' if hit else '未命中'}（{left} {symbol} {right}）{suffix}",
    )


def coerce_number_like(value: Any) -> int | float:
    """Parse finite numeric constants; percent suffixes keep the reading's scale."""
    if isinstance(value, bool):
        raise TypeError("boolean is not a numeric constant")
    if isinstance(value, int):
        return value
    if isinstance(value, str):
        value = value.strip().replace(",", "")
        if value.endswith(("%", "％")):
            value = value[:-1].strip()
        try:
            return int(value)
        except ValueError:
            value = float(value)
    if not isinstance(value, float) or not math.isfinite(value):
        raise ValueError("expected a finite numeric constant")
    return value


def compare(data: Any, spec: dict) -> tuple[bool, bool, str]:
    if "compareField" in spec:
        return _compare_fields(data, spec)
    current = data
    for part in spec["field"].split("."):
        if not isinstance(current, dict) or part not in current:
            return False, False, f"字段 {spec['field']} 缺失，无法判定"
        current = current[part]
    expected = spec.get("value")
    expected_text = repr(expected)
    try:
        op = spec["op"]
        if op == "truthy":
            hit = bool(current)
        elif op in RANGE_OPS and isinstance(current, str):
            cur = _optional_decimal(current)
            lo = _optional_decimal(spec.get("value"))
            hi = _optional_decimal(spec.get("value2"))
            if cur is None or lo is None or hi is None or lo > hi:
                return False, False, "区间读数或边界无效，无法判定"
            hit = NUMERIC_OPS[op][0](cur, (lo, hi))
            expected_text = f"[{spec.get('value')}, {spec.get('value2')}]"
        elif op in RANGE_OPS:
            bounds = (spec.get("value"), spec.get("value2"))
            if (
                any(
                    type(v) not in (int, float) or not math.isfinite(v)
                    for v in (*bounds, current)
                )
                or bounds[0] > bounds[1]
            ):
                return False, False, "区间读数或边界无效，无法判定"
            hit = NUMERIC_OPS[op][0](current, bounds)
            expected_text = f"[{bounds[0]}, {bounds[1]}]"
        elif op == "contains":
            hit = spec["value"] in current
        else:
            fn = {
                "eq": operator.eq,
                "ne": operator.ne,
                "gt": operator.gt,
                "gte": operator.ge,
                "lt": operator.lt,
                "lte": operator.le,
            }[op]
            if isinstance(current, str) and op in {"gt", "gte", "lt", "lte"}:
                cur = _decimal_reading(current)
                expected_num = _decimal_reading(expected)
                hit = fn(cur, expected_num)
                expected_text = str(expected_num)
            elif isinstance(current, str) and op in {"eq", "ne"}:
                cur = _optional_decimal(current)
                expected_num = _optional_decimal(expected)
                if cur is not None and expected_num is not None:
                    hit = fn(cur, expected_num)
                    expected_text = str(expected_num)
                else:
                    hit = fn(current, expected)
            elif isinstance(current, (int, float)) and not isinstance(current, bool):
                try:
                    expected = coerce_number_like(expected)
                except (TypeError, ValueError, OverflowError):
                    return (
                        False,
                        False,
                        f"字段 {spec['field']} 的期望值 {expected!r} 不是有效数字，无法判定",
                    )
                expected_text = repr(expected).removesuffix(".0")
                hit = fn(current, expected)
            else:
                hit = fn(current, expected)
    except (TypeError, ValueError, InvalidOperation, ArithmeticError):
        return False, False, f"字段 {spec['field']} 类型不匹配，无法判定"
    return (
        True,
        bool(hit),
        f"{spec['field']} {op} {expected_text}：{'命中' if hit else '未命中'}（读数 {str(current)[:200]}）",
    )


def task_owner_id(task_id: int) -> int | None:
    """任务归属人；查不到（或表不存在）返回 None。"""
    from .db import get_conn

    try:
        with get_conn() as conn:
            row = conn.execute(
                "SELECT user_id FROM automation_task WHERE id = ?", (int(task_id),)
            ).fetchone()
    except Exception:  # noqa: BLE001 - 无表/无库时按未知归属处理
        return None
    return int(row["user_id"]) if row is not None else None


def scoped_script_params(params: Any, user_id: int | None) -> dict:
    """脚本参数里的 user_id 只能是任务归属人，不接受节点配置里手填的值。

    fetch_multi / fetch_watchlist_funds 等模板脚本用 params.user_id 直查自选表；
    与 legacy 轨道 ``params["user_id"] = uid`` 对齐，归属未知时干脆不给 user_id。
    """
    scoped = dict(params) if isinstance(params, dict) else {}
    if user_id is None:
        scoped.pop("user_id", None)
    else:
        scoped["user_id"] = int(user_id)
    return scoped


def execute_script(
    node: dict,
    task_id: int,
    cancel: threading.Event,
    deadline: float,
    user_id: int | None = None,
) -> dict:
    from .scripts_runner import run_script

    data = node["data"]
    try:
        path = resolve_library_script(data["scriptKey"])
        if not path.is_file():
            return {"ok": False, "error": "脚本缺失"}
        remaining = deadline - time.monotonic()
        if remaining < 1:
            return {"ok": False, "error": "脚本超时：哨兵预算耗尽"}
        return run_script(
            path,
            {
                "task_id": task_id,
                "_workflow_params": scoped_script_params(data["params"], user_id),
                "_runtime_timeout_sec": min(data.get("timeoutSec", 60), remaining),
                "_runtime_deadline": deadline,
                "_cancel_event": cancel,
            },
        )
    except Exception as exc:  # noqa: BLE001 - a script failure degrades to material
        return {"ok": False, "error": str(exc)}


def evaluate_sentinels(
    definition: dict,
    task_id: int,
    *,
    cancel_event=None,
    deadline=None,
    eligible: set[str] | None = None,
    bypass_watch_hours: bool = False,
    task_name: str = "",
    user_id: int | None = None,
    material_payloads: dict | None = None,
) -> dict:
    graph = workflow_graph(definition)
    if graph is None:
        return {"hit": True, "results": [], "materials": None, "scriptFields": {}}
    if user_id is None:
        user_id = task_owner_id(task_id)
    cancel = cancel_event or threading.Event()
    deadline = deadline or time.monotonic() + 180
    outputs, results, materials = {}, [], []
    script_fields = {}
    nodes_by_id = {node["id"]: node for node in graph["nodes"]}
    payloads = material_payloads or {}
    proceed = True
    for node in ordered_nodes(graph):
        kind, key = node["type"], node["id"]
        if kind not in SENTINEL_TYPES:
            continue
        if eligible is not None and key not in eligible:
            results.append(
                {
                    "nodeId": key,
                    "ok": True,
                    "skipped": True,
                    "reason": "未激活（触发源不匹配）",
                    "durationMs": 0,
                }
            )
            continue
        if cancel.is_set():
            raise asyncio.CancelledError("工作流执行已取消")
        started = time.monotonic()
        extra = {}
        if not proceed:
            results.append(
                {
                    "nodeId": key,
                    "ok": True,
                    "hit": False,
                    "reason": "上游未命中，已跳过",
                    "durationMs": 0,
                }
            )
            continue
        if (
            kind == "watch"
            and not bypass_watch_hours
            and not node["data"].get("offHours", False)
        ):
            allowed, reason = watch_session(node["data"]["params"])
            if not allowed:
                results.append(
                    {
                        "nodeId": key,
                        "ok": True,
                        "hit": False,
                        "reason": reason,
                        "durationMs": 0,
                    }
                )
                proceed = False
                continue
        if kind == "gate":
            source_id = resolve_gate_source(graph, node)
            source_node = nodes_by_id.get(source_id or "")
            source_type = (source_node or {}).get("type")
            if source_type == "data_script":
                source = outputs.get(source_id, {})
                if not source.get("ok"):
                    ok, hit, reason = False, False, "上游脚本材料失败，无法判定"
                else:
                    ok, hit, reason = compare(source.get("data"), node["data"])
                    source_spec = source_node["data"]
                    extra["detail"] = comparison_detail(
                        source.get("data"),
                        node["data"],
                        source_spec["scriptKey"],
                        source_spec["params"],
                    )
            elif source_id in payloads:
                payload = _comparable_material(
                    payloads[source_id],
                    str((node.get("data") or {}).get("field") or ""),
                )
                ok, hit, reason = compare(payload, node["data"])
                extra["detail"] = comparison_detail(
                    payload, node["data"], source_type or "", {}
                )
            else:
                ok, hit, reason = (
                    False,
                    False,
                    "上游脚本材料失败，无法判定"
                    if source_type in {None, "data_script"}
                    else "上游材料尚未就绪，无法判定",
                )
            proceed = hit
        else:
            result = execute_script(node, task_id, cancel, deadline, user_id)
            outputs[key] = result
            ok = result.get("ok") is True
            if ok:
                script_fields[key] = discover_fields(result.get("data"))
                cache_fields(node["data"]["scriptKey"], script_fields[key])
            hit, reason = (
                None,
                "材料已取得"
                if ok
                else f"脚本材料失败：{result.get('error', '返回无效')}",
            )
            materials.append(
                f"{key}："
                + (json.dumps(result.get("data"), ensure_ascii=False) if ok else reason)
            )
            if kind == "watch":
                if ok:
                    extra["data"] = result.get("data")
                    ok, hit, reason = compare(result.get("data"), node["data"])
                    extra["detail"] = comparison_detail(
                        result.get("data"),
                        node["data"],
                        node["data"]["scriptKey"],
                        node["data"]["params"],
                    )
                    if node["data"]["op"] in RANGE_OPS:
                        # The legacy notification formatter only supports binary ops.
                        # Round 1 chains always trigger the existing prompt harness.
                        detail = extra["detail"]
                        detail["value2"] = node["data"]["value2"]
                        bounds = (
                            f"{detail['value']} ~ {detail['value2']} {detail['unit']}"
                        )
                        verb = "介于" if node["data"]["op"] == "between" else "不介于"
                        extra["notificationText"] = (
                            f"【{'监控命中' if hit else '监控未命中'}】{task_name}\n"
                            f"指标：{detail['label']}\n条件：{verb} {bounds}\n"
                            f"当前：{detail['current']} {detail['unit']}"
                        )
                    else:
                        extra["notificationText"] = format_watch_message(
                            task_name, node["data"], extra["detail"], hit=hit
                        )
                else:
                    hit = False
                proceed = bool(hit)
        results.append(
            {
                "nodeId": key,
                "ok": ok,
                "hit": hit,
                "reason": reason,
                "durationMs": round((time.monotonic() - started) * 1000, 3),
                **extra,
            }
        )
    return {
        "hit": proceed,
        "results": results,
        "materials": "\n".join(materials) or None,
        "scriptFields": script_fields,
    }


def signal_key(node: dict) -> str:
    # Preserve legacy constant-condition keys; ignored values do not affect cooldown.
    keys = ["scriptKey", "params", "field", "op", "value"]
    if "compareField" in node["data"]:
        keys[-1] = "compareField"
    elif node["data"].get("op") in RANGE_OPS:
        keys.append("value2")
    return hashlib.sha256(
        json.dumps(
            {key: node["data"].get(key) for key in keys},
            sort_keys=True,
            ensure_ascii=False,
            separators=(",", ":"),
        ).encode()
    ).hexdigest()
