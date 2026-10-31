# -*- coding: utf-8 -*-
"""Agent 工具注册表核心。

本模块只持有注册表及其调用契约；具体工具 handler 仍由 ``agent_tools``
在 import 期注册，动态 MCP 工具则由各自桥接模块按需注入。
"""
from __future__ import annotations

import asyncio
import json
import sys
from collections.abc import Awaitable, Callable
from copy import deepcopy
from dataclasses import dataclass
from typing import Any

from . import config
from .fin_data_catalog import (
    catalog_runtime_metadata as _fin_data_catalog_runtime_metadata,
)


@dataclass
class ToolSpec:
    name: str
    description: str
    schema: dict
    handler: Callable[[dict], Awaitable[str]]
    icon: str = ""
    access: str = "read"
    external: bool = False
    credential_scope: str | None = None


TOOL_REGISTRY: dict[str, ToolSpec] = {}

# Verified 2026-09-10 against fin-data STRATEGY_QUERIES (39 keys).
FIN_DATA_PRESET_STRATEGY_COUNT = 39
FIN_DATA_QUERY_CONDITIONS_NOTE = (
    "调用 /api/v1/realtime/conditions 时 strategy 必须是 fin-data 预设策略 key"
    f"（{FIN_DATA_PRESET_STRATEGY_COUNT} 个，如 volume_ratio_range），"
    "不确定时不要自造策略名，改用 q=自然语言条件"
    "（fin-data 会自动翻译为海通条件并对方言外语义明确拒绝）。"
    "常见参数：/api/v1/composite/hk-stock-dossier 的 preset 仅 basic/minimal"
    "（full/complete 会归一成 basic），include 仅 fundamentals/ggt/quote/quote_5d"
    "（可用 all 表示全部，financial 会归一成 fundamentals）；"
    "/api/v1/kline/top 的 date 必须 YYYY-MM-DD（如 2026-09-16）、"
    "with_volume 必须整数 0 或 1（不要传 true/false）；"
    "/api/v1/composite/gold-factors 的 factor 只能单值："
    "gold_etf_entry/gold_smart_money/gold_crowding/gold_anchoring/"
    "gold_sge_premium/gold_gsr；"
    "/api/v1/findata/raw/p_get 必填 name（自选组合名，不是通用取数）；"
    "/api/v1/composite/watchlist-calendar 必填 codes（带 .SH/.SZ/.BJ/.HK 后缀）；"
    "/api/v1/findata/flow/top-list 必填 trade_date=YYYYMMDD；"
    "/api/v1/findata/stock/daily-basic 至少提供 ts_code / trade_date / start_date / end_date 之一；"
    "/api/v1/composite/industry-valuation 必须且只能提供 ind / keyword 之一。"
)

# 这些直连工具打到有参数契约的端点。openai_tools() 把同一份契约贴进模型看到的说明。
_TOOL_CONTRACT_PATHS: dict[str, tuple[str, ...]] = {
    "macro_pmi": ("/api/v1/findata/macro/pmi",),
    "rate_shibor": ("/api/v1/findata/rate/shibor",),
    "rate_lpr": ("/api/v1/findata/rate/lpr",),
    "rate_yc_cb": ("/api/v1/findata/rate/yc-cb",),
    "stock_daily_basic": ("/api/v1/findata/stock/daily-basic",),
    "flow_trade": ("/api/v1/findata/flow/top-list",),
    "hk_ggt": ("/api/v1/findata/hk/ggt/top10",),
}


# Capability metadata is part of the registration contract.  Unlisted tools
# are read-only by default; every state-changing or credentialed surface must
# opt in here or in its dynamic MCP registration call.
_TOOL_ACCESS_METADATA: dict[str, dict[str, Any]] = {
    "memory_save": {"access": "write", "credential_scope": "user"},
    "ask_user": {"access": "interaction"},
    "propose_task": {"access": "interaction"},
    "web_search": {"external": True},
    "web_fetch": {"external": True},
    "web_quote": {"external": True},
}


def _agent_tools_compat_attr(name: str, default: Any) -> Any:
    """Resolve façade overrides so legacy ``app.agent_tools`` patch paths work."""

    facade = sys.modules.get(f"{__package__}.agent_tools")
    if facade is None:
        return default
    return getattr(facade, name, default)


def _runtime_catalog_tool_contract(spec: ToolSpec) -> tuple[str, dict]:
    """Render catalogue-backed tool help from current generated metadata."""

    schema = deepcopy(spec.schema.get("parameters") or spec.schema)
    if spec.name not in {"data_index_search", "fin_data_catalog", "fin_data_query"}:
        return spec.description, schema
    metadata_provider = _agent_tools_compat_attr(
        "_fin_data_catalog_runtime_metadata",
        _fin_data_catalog_runtime_metadata,
    )
    try:
        metadata = metadata_provider()
    except (OSError, TypeError, ValueError, json.JSONDecodeError):
        return spec.description, schema
    asset_labels = "、".join(
        str(item.get("label") or item.get("name"))
        for item in metadata["registered_assets"]
    )
    example = metadata["endpoint_example"]
    example_text = json.dumps(example, ensure_ascii=False, separators=(",", ":"))
    if spec.name == "data_index_search":
        maximum = metadata["data_index_search_max_items"]
        schema["properties"]["limit"]["maximum"] = maximum
        schema["properties"]["limit"]["description"] = (
            f"返回条数；上限 {maximum}，未提供时由 handler 使用默认值"
        )
        description = (
            "本地金融数据语义索引检索；按用途、标签、参数和路径动态发现安全 GET 端点。"
            f"当前目录含 {metadata['semantic_paths']} 条语义端点，单次最多返回 {maximum} 条；"
            f"asset registry 当前登记对象为 {asset_labels or '无'}。"
        )
    elif spec.name == "fin_data_catalog":
        description = (
            "fin-data 轻量只读端点目录。"
            f"当前版本 {metadata['version']}，可查询 GET "
            f"{metadata['queryable_get_paths']} 条，单次响应预算 "
            f"{metadata['catalog_response_max_bytes']} 字节。"
            "无参数返回概览，按 group 或 keyword 展开；目录返回的 GET path 才可交给通用查询。"
        )
    else:
        schema["properties"]["path"]["description"] = (
            "fin-data 目录返回的精确 GET path；当前目录示例："
            + str(example.get("path") or "目录暂未提供示例")
        )
        schema["properties"]["params"]["description"] = (
            "查询参数 JSON 对象字符串；当前目录示例：" + example_text
        )
        description = (
            "fin-data 通用只读查询；仅接受当前目录/OpenAPI 成员中的 GET。"
            "先用专用工具，覆盖不到时先检索目录并照目录返回的 path/params 调用。"
            + FIN_DATA_QUERY_CONDITIONS_NOTE
        )
    return description, schema


def _attach_model_param_contract(
    name: str, description: str, parameters: dict
) -> tuple[str, dict]:
    """把 fin_data_param_contract 贴到模型收到的 description 和 params schema。"""
    from .fin_data_param_contract import (
        contracted_endpoint_paths,
        model_visible_param_contract,
    )

    if name == "fin_data_query":
        paths: tuple[str, ...] = contracted_endpoint_paths()
    else:
        paths = _TOOL_CONTRACT_PATHS.get(name) or ()
    if not paths:
        return description, parameters
    text = model_visible_param_contract(paths)
    if not text:
        return description, parameters
    if text not in description:
        description = f"{description} {text}"
    props = parameters.get("properties") if isinstance(parameters, dict) else None
    if isinstance(props, dict):
        for key in ("params", "fields"):
            prop = props.get(key)
            if not isinstance(prop, dict):
                continue
            current = str(prop.get("description") or "")
            if text not in current:
                prop["description"] = f"{current} {text}".strip()
    return description, parameters


def _schedule_dynamic_mcp_tools() -> None:
    from .agent_tools_ifund_mcp import _schedule_ifund_mcp
    from .agent_tools_user_data_mcp import _schedule_user_data_mcp

    user_data_scheduler = _agent_tools_compat_attr(
        "_schedule_user_data_mcp",
        _schedule_user_data_mcp,
    )
    ifund_scheduler = _agent_tools_compat_attr(
        "_schedule_ifund_mcp",
        _schedule_ifund_mcp,
    )
    user_data_scheduler()
    ifund_scheduler()


def openai_tools() -> list[dict]:
    """openai chat.completions tools= 数组（P2b 使用）。"""

    _schedule_dynamic_mcp_tools()
    out = []
    for spec in list(TOOL_REGISTRY.values()):
        description, parameters = _runtime_catalog_tool_contract(spec)
        description, parameters = _attach_model_param_contract(
            spec.name, description, parameters
        )
        out.append(
            {
                "type": "function",
                "function": {
                    "name": spec.name,
                    "description": description,
                    "parameters": parameters,
                },
            }
        )
    return out


async def invoke_tool(
    name: str,
    arguments: dict | None = None,
    *,
    context: dict | None = None,
) -> str:
    """按名称调用工具；缺工具 / 异常一律返回友好文本，不抛给上层。

    context.user_id 会写入 args['_user_id']，供 memory_* / watchlist_* 读取；其它 handler 忽略。
    """

    from .skill_service import authorize_tool

    if not authorize_tool(name, context):
        return json.dumps({"ok": False, "code": "context_denied", "error": "工具授权拒绝: 当前 Bot 未获准使用此能力"}, ensure_ascii=False)
    spec = TOOL_REGISTRY.get(name)
    if spec is None:
        return f"未知工具: {name}"
    context_binder = _agent_tools_compat_attr(
        "bind_tool_context_args",
        bind_tool_context_args,
    )
    args = context_binder(name, arguments, context)
    runtime_config = _agent_tools_compat_attr("config", config)
    try:
        return await asyncio.wait_for(
            spec.handler(args),
            timeout=max(0.1, float(runtime_config.CHAT_TOOL_TIMEOUT_SEC)),
        )
    except asyncio.TimeoutError:
        return f"工具执行超时（{runtime_config.CHAT_TOOL_TIMEOUT_SEC:g}s）"
    except NotImplementedError as exc:
        return str(exc) or f"TODO: {name} 将在 P2b 接入数据源，当前未实现。"
    except Exception as exc:  # noqa: BLE001 - 工具层不得把异常冒泡给 runtime
        return f"工具执行失败: {exc}"


def bind_tool_context_args(
    name: str,
    arguments: dict | None,
    context: dict | None,
) -> dict:
    """Drop model-supplied private keys, then overlay trusted runtime context."""

    source = arguments if isinstance(arguments, dict) else {}
    ctx = context if isinstance(context, dict) else {}
    # Policy-bearing keys are trusted-context-only.  Other legacy private keys
    # remain available to context-free internal callers, but a real runtime
    # context still replaces the entire private namespace.
    policy_private = {
        "_agent_role",
        "_automation_tool_groups",
        "_automation_config",
        "_turn_trusted",
        "_user_turn",
        "_turn_origin",
        "_schedule_wake",
        "_peer_message",
        "_schedule_requeue",
        "_research_model_context",
        "_research_findings_context",
        "_research_state_context",
        "_research_evidence_context",
    }
    args = {
        str(key): value
        for key, value in source.items()
        if (
            not str(key).startswith("_")
            or (not ctx and str(key) not in policy_private)
        )
    }
    if ctx.get("user_id") is not None:
        args["_user_id"] = ctx["user_id"]
    if ctx.get("bot_id") is not None:
        try:
            args["_bot_id"] = int(ctx["bot_id"])
        except (TypeError, ValueError):
            pass
    if ctx.get("task_id") is not None:
        args["_task_id"] = ctx["task_id"]
    if ctx.get("run_id") is not None:
        args["_run_id"] = ctx["run_id"]
    agent_run = ctx.get("_agent_run")
    if isinstance(agent_run, dict):
        if agent_run.get("trace_id"):
            args["_trace_id"] = agent_run["trace_id"]
        if agent_run.get("surface"):
            args["_surface"] = agent_run["surface"]
    if not args.get("_surface") and ctx.get("surface"):
        args["_surface"] = str(ctx.get("surface") or "").strip()
    if ctx.get("_run_workspace"):
        args["_run_workspace"] = ctx["_run_workspace"]
    if ctx.get("_orchestration_context"):
        args["_orchestration_context"] = True
    if any(
        key in ctx
        for key in (
            "user_turn",
            "turn_origin",
            "schedule_wake",
            "peer_message",
            "schedule_requeue",
        )
    ):
        from .mybot_task_gate import describe_turn

        origin = ctx.get("turn_origin")
        if origin is None:
            origin = "message"
        view = describe_turn(
            origin=str(origin),
            schedule_wake=bool(ctx.get("schedule_wake")),
            peer_message=bool(ctx.get("peer_message")),
            schedule_requeue=bool(ctx.get("schedule_requeue")),
        )
        args["_turn_trusted"] = True
        args["_user_turn"] = view.user_message
        args["_turn_origin"] = view.origin
        args["_schedule_wake"] = view.schedule_wake
        args["_peer_message"] = view.peer_message
        args["_schedule_requeue"] = view.schedule_requeue
    role = str(ctx.get("_agent_role") or "").strip().lower()
    if role:
        args["_agent_role"] = role
    if role in {"automation_child", "automation_parent", "executor"}:
        automation_config = ctx.get("_automation_config")
        if isinstance(automation_config, dict):
            tool_groups = automation_config.get("tool_groups")
            if isinstance(tool_groups, dict):
                args["_automation_tool_groups"] = dict(tool_groups)
    if (
        name == "read_child_result"
        and ctx.get("_parent_run_workspace")
        and role != "automation_child"
    ):
        args["_parent_run_workspace"] = ctx["_parent_run_workspace"]
    if name == "dispatch_subagent" and ctx:
        # The model cannot supply this private reference: all model-provided
        # underscore keys were removed above.  The handler receives the live
        # parent context so budget, identity and trace sinks stay correlated.
        args["_dispatch_context"] = ctx
    if name == "dispatch_to_expert" and ctx:
        args["_dispatch_context"] = ctx
        paths = ctx.get("_image_paths")
        if isinstance(paths, list):
            args["_image_paths"] = [
                str(item).strip() for item in paths if str(item).strip()
            ]
    if name == "research_calculate_model" and ctx.get("_mybot_research"):
        # The only reference comes from the caller, never from model arguments.
        args["_research_model_context"] = ctx
    if name == "research_record_findings" and ctx.get("_mybot_research"):
        args["_research_findings_context"] = ctx
    if name == "research_state_read" and ctx.get("_mybot_research"):
        args["_research_state_context"] = ctx
    if name == "research_evidence_read" and ctx.get("_mybot_research"):
        args["_research_evidence_context"] = ctx
    return args


def _schema(properties: dict, required: list[str] | None = None) -> dict:
    params: dict[str, Any] = {
        "type": "object",
        "properties": properties,
        "additionalProperties": False,
    }
    if required:
        params["required"] = required
    return {"type": "function", "parameters": params}


def _reg(
    name: str,
    description: str,
    schema: dict,
    handler: Callable[[dict], Awaitable[str]],
    icon: str = "",
    *,
    access: str | None = None,
    external: bool | None = None,
    credential_scope: str | None = None,
) -> None:
    metadata_by_name = _agent_tools_compat_attr(
        "_TOOL_ACCESS_METADATA",
        _TOOL_ACCESS_METADATA,
    )
    metadata = metadata_by_name.get(name, {})
    resolved_access = str(access or metadata.get("access") or "read")
    if resolved_access not in {"read", "write", "interaction"}:
        raise ValueError(f"invalid tool access metadata: {name}={resolved_access}")
    TOOL_REGISTRY[name] = ToolSpec(
        name=name,
        description=description,
        schema=schema,
        handler=handler,
        icon=icon,
        access=resolved_access,
        external=bool(metadata.get("external") if external is None else external),
        credential_scope=(
            credential_scope
            if credential_scope is not None
            else metadata.get("credential_scope")
        ),
    )
