"""成稿 Harness：提示词 + 材料 → writer → 程序校验 →（修复轮）→ humanizer。

这是 Phase 3「HarnessBinding」落地前的成稿层：输入是编译好的目标文本、成稿契约与
各材料节点拼好的文本投影；输出是通过 ``validate_workflow_report`` 的正文。LLM 运行时
（``run_agent_sync``）与自动化配置（``get_automation_config``）都从本模块引用，测试在
``app.workflow.harness`` 打桩即可。
"""

from __future__ import annotations

import asyncio
import json
import re
from collections.abc import Mapping
from html import unescape
from pathlib import Path
from typing import Any

from ..agent_runtime import run_agent_sync
from ..artifact_charts import CHART_OUTPUT_INSTRUCTIONS
from ..automation_config import get_automation_config
from ..automation_policy import AUTOMATION_CHILD_TOOLS, filter_executor_tools

SERVICE_DIR = Path(__file__).resolve().parent.parent.parent
DEFAULT_TOOL_TIMEOUT_SEC = 120.0
CANCELLED_MESSAGE = "工作流执行已取消"

# 新轨道的内部细节泄露检查：只禁强审计特征（子代理/轮次/harness/审计文件名等），
# 不禁「预算」「工具」「脚本」等正常业务词
# （旧轨 INTERNAL_MECHANISM_RE 过宽，误伤自由写作）。
WORKFLOW_INTERNAL_LEAK_RE = re.compile(
    r"主代理|子代理|[主子]\s*agent|编排|第\s*\d+\s*轮|证据核验|上下文压缩|"
    r"受信磁盘|确定性校验|最终化原因|维度代号|维度\s*[A-Z]\d?\b|"
    r"\b(?:token|checkpoint|blocking|harness|traceback|"
    r"child_\w+|read_run_file|automation_parent)\w*\b|"
    r"\bHTTP\s*\d{3}\b|\bERR[-_ ]?\d+\b|错误码|"
    r"\b[A-Z][A-Z0-9]*_\d+\b|\b[\w.-]+\.(?:json|jsonl)\b|"
    r"\bdata_plan\b|\b(?:data|kline|quotes|symbols|financials|research|news|"
    r"moneyflow|markets|plan)\.[a-z_][a-z0-9_]*\b|/api\b[\w{}/.\-]*"
)


def validate_workflow_report(content: str, contract: dict) -> str:
    """校验读者可见的正文（含 HTML），不改动旧轨 gate。"""
    text = str(content or "").strip()
    fenced = re.fullmatch(r"```(?:markdown|md|html)?\s*\n(.*?)\n```", text, re.DOTALL)
    if fenced:
        text = fenced.group(1).strip()
    if not text:
        raise ValueError("工作流未产出结论文档")
    has_schema = isinstance(contract.get("schema"), dict) and bool(contract.get("schema"))
    try:
        json.loads(text)
    except ValueError:
        pass
    else:
        if has_schema:
            return text
        raise ValueError("工作流产物不能是纯 JSON")
    visible = re.sub(
        r"<(script|style)\b[^>]*>.*?</\1\s*>", "", text, flags=re.IGNORECASE | re.DOTALL
    )
    visible = re.sub(r"<!--.*?-->", "", visible, flags=re.DOTALL)
    visible = unescape(re.sub(r"<[^>]*>", "", visible))
    if not re.search(r"[\u4e00-\u9fff]", visible):
        raise ValueError("工作流产物缺少中文正文")
    try:
        json.loads(visible)
    except ValueError:
        pass
    else:
        raise ValueError("工作流产物不能是 HTML 包装的纯 JSON")
    if contract["format"] == "html" and not re.search(
        r"<(?:html|body|article|section|div|p|h[1-6])\b", text, re.IGNORECASE
    ):
        raise ValueError("工作流产物不是 HTML 文档")
    if WORKFLOW_INTERNAL_LEAK_RE.search(visible):
        raise ValueError("工作流产物包含内部执行细节")
    if contract["format"] == "markdown" and re.match(
        r"(?:<!doctype\s+html|<html\b|<article\b|<body\b)", text, re.IGNORECASE
    ):
        raise ValueError("工作流产物应为 Markdown")
    return text


def output_instructions(contract: dict) -> str:
    format_instructions = (
        "必须输出完整 HTML 文档："
        "使用 <html><body> 包裹（或 <article>/<section> 结构），"
        "标题用 <h1>/<h2>/<h3>，段落用 <p>，列表用 <ul>/<ol>/<li>，表格用 <table>；"
        "除下述 chart 图表块外，禁止输出 Markdown 语法（# 标题、**加粗**、- 列表）；"
        "系统会用程序校验标签，非 HTML 将被判失败并要求重写。"
        if contract["format"] == "html"
        else "必须输出完整 Markdown 文档：使用 # 标题、**加粗**、- 列表；"
        "禁止输出 HTML 标签包裹；系统会用程序校验格式，"
        "非 Markdown 将被判失败并要求重写。"
    )
    return (
        f"输出格式：{contract['format']}。直接输出完整结论文档，"
        f"不用代码围栏包裹整篇文档、不加 JSON 包装或过程说明。{format_instructions}\n"
        f"补充要求：{contract['instructions']}\n\n{CHART_OUTPUT_INSTRUCTIONS}"
    )


def build_agent_context(
    *,
    user_id: int,
    task_id: int,
    run_id: int | None,
    run_root: Path | str,
    trace: Any,
    cancel_event: Any,
    deadline: float,
    contract: dict,
    settings: Any,
    tool_timeout_sec: float = DEFAULT_TOOL_TIMEOUT_SEC,
) -> dict[str, Any]:
    """成稿子代理的运行上下文；``_automation_config.tool_groups`` 只接受受信配置的 Mapping。"""
    context: dict[str, Any] = {
        "user_id": user_id,
        "task_id": task_id,
        "run_id": run_id,
        "run_workspace": str(run_root),
        "_run_workspace": str(run_root),
        "_trace_tool_call": trace.record_tool_call,
        "_cancel_event": cancel_event,
        "_hard_deadline_monotonic": deadline,
        "_tool_timeout_sec": tool_timeout_sec,
        "_workflow_runtime": True,
        "_workflow_wrapup_window_sec": settings.workflow_wrapup_window_sec,
        "_workflow_final_instruction": (
            output_instructions(contract)
            + "。立即停止一切工具调用，直接输出完整结论文档；"
            "不得写计划、不得描述过程或下一步动作。"
        ),
        "_automation_config": {
            "compress_threshold_chars": 30_000,
            "context_hard_limit_chars": 400_000,
            "context_output_reserve_chars": 64_000,
            "context_input_budget_chars": 336_000,
        },
    }
    tool_groups = getattr(get_automation_config(), "tool_groups", None)
    if isinstance(tool_groups, Mapping):
        # 工具注册表绑定要求来自受信运行配置的 dict。
        context["_automation_config"]["tool_groups"] = dict(tool_groups)
    return context


def compose_writer_inputs(
    objective: str,
    contract: dict,
    materials: list[tuple[str, str, str]],
) -> tuple[str, str]:
    """材料按 (表头, 正文, 系统补充) 依次前置到目标前；返回 (writer 目标, writer 系统提示)。"""
    writer_objective = objective
    writer_system = output_instructions(contract)
    chunks: list[str] = []
    extras: list[str] = []
    for prefix, text, extra in materials:
        if not text:
            continue
        chunks.append(prefix + "\n" + text)
        extras.append(extra)
    if chunks:
        writer_objective = "\n\n".join(chunks) + "\n\n" + objective
        writer_system = writer_system + "\n" + "\n".join(extras)
    return writer_objective, writer_system


def render_workflow_report(
    objective,
    contract,
    *,
    context,
    backend,
    settings,
    trace,
    factor_material=None,
    api_material=None,
    materials: list[tuple[str, str, str]] | None = None,
):
    """一轮直接 writer 加一轮无工具 humanizer，共用同一份独立预算。

    ``materials`` 是 (表头, 正文, 系统补充) 的有序列表（由 kernel 按材料节点类型装配）；
    ``factor_material`` / ``api_material`` 是旧签名，仍按因子 → 数据接口的顺序前置。
    """
    from ..agent_tool_registry import TOOL_REGISTRY
    from .nodes import data_api as _data_api
    from .nodes import data_factor as _data_factor

    tools = filter_executor_tools(
        AUTOMATION_CHILD_TOOLS, get_automation_config().tool_groups
    )
    tools = [
        name
        for name in tools
        if name in TOOL_REGISTRY and TOOL_REGISTRY[name].access == "read"
    ]
    usage = {"input_tokens": 0, "output_tokens": 0, "cached_input_tokens": 0}
    tool_names, llm_round_ms = [], []
    warning = None
    draft = None
    humanizer = (SERVICE_DIR / "skills/humanizer-zh/SKILL.md").read_text(
        encoding="utf-8"
    )
    if materials is None:
        materials = [
            (
                _data_factor.MATERIAL_PREFIX,
                factor_material or "",
                _data_factor.SYSTEM_EXTRA,
            ),
            (_data_api.MATERIAL_PREFIX, api_material or "", _data_api.SYSTEM_EXTRA),
        ]
    writer_objective, writer_system = compose_writer_inputs(
        objective, contract, materials
    )
    for stage in ("writer", "humanizer"):
        if context["_cancel_event"].is_set():
            raise asyncio.CancelledError(CANCELLED_MESSAGE)
        remaining = {
            "input_tokens": settings.workflow_input_tokens - usage["input_tokens"],
            "output_tokens": settings.workflow_output_tokens - usage["output_tokens"],
        }
        trace.record_event({"kind": "workflow_stage", "stage": stage})
        try:
            if stage == "writer" and min(remaining.values()) <= 0:
                raise ValueError("工作流独立预算已耗尽")
            if stage == "humanizer" and remaining["input_tokens"] <= 0:
                raise ValueError("工作流独立预算已耗尽")
            result = run_agent_sync(
                backend,
                writer_objective
                if stage == "writer"
                else (
                    "按去 AI 味规则编辑以下成稿，保留格式、事实、来源和风险。"
                    f"\n\n{draft}"
                ),
                role="executor",
                mode="workflow",
                max_iter=settings.workflow_max_rounds if stage == "writer" else 1,
                max_tokens=(
                    8_192
                    if stage == "humanizer"
                    else min(remaining["output_tokens"], 12_000)
                ),
                tools_allowlist=tools if stage == "writer" else [],
                context=context,
                system_extra=writer_system
                if stage == "writer"
                else output_instructions(contract) + "\n\n" + humanizer,
                on_event=trace.record_event,
            )
            for key in usage:
                usage[key] += int(result.usage.get(key) or 0)
            tool_names.extend(result.tool_calls)
            llm_round_ms.extend(result.llm_round_ms)
            if context["_cancel_event"].is_set():
                raise asyncio.CancelledError(CANCELLED_MESSAGE)
            if stage == "writer":
                draft = str(result.answer or "").strip()
                repair_hint = ""
                if result.error:
                    raise ValueError(result.error)
                if not draft:
                    repair_hint = f"上一轮未产出有效文档（{result.finish_reason}）。"
                elif result.finish_reason not in {"stop", "completed"}:
                    repair_hint = f"上一轮未正常结束（{result.finish_reason}）。"
                if draft:
                    try:
                        draft = validate_workflow_report(draft, contract)
                    except ValueError as exc:
                        repair_hint = f"上一稿未通过程序校验：{exc}。"
                if repair_hint:
                    # 修复轮是独立上下文（input 仅 system+objective），
                    # 不占用 writer 剩余预算，给固定保底额度，保证救援路径不被饿死。
                    result = run_agent_sync(
                        backend,
                        repair_hint
                        + "必须按输出格式要求重新输出完整结论文档。\n\n"
                        + writer_objective,
                        role="executor",
                        mode="workflow",
                        max_iter=1,
                        max_tokens=12_000,
                        tools_allowlist=[],
                        context=context,
                        system_extra=writer_system,
                        on_event=trace.record_event,
                    )
                    for key in usage:
                        usage[key] += int(result.usage.get(key) or 0)
                    tool_names.extend(result.tool_calls)
                    llm_round_ms.extend(result.llm_round_ms)
                    if context["_cancel_event"].is_set():
                        raise asyncio.CancelledError(CANCELLED_MESSAGE)
                    if result.error:
                        raise ValueError(result.error)
                    repaired = str(result.answer or "").strip()
                    if not repaired:
                        raise ValueError(
                            f"修复轮未产出有效文档（{result.finish_reason}）"
                        )
                    draft = validate_workflow_report(repaired, contract)
                context["_workflow_analysis_content"] = draft
            else:
                if result.error or (
                    result.finish_reason not in {"stop", "completed"}
                    and not str(result.answer or "").strip()
                ):
                    raise ValueError(
                        result.error or f"成稿未正常结束：{result.finish_reason}"
                    )
                draft = validate_workflow_report(result.answer, contract)
        except Exception as exc:
            if stage != "humanizer" or draft is None:
                raise
            # 可发布的成稿可以是「未完成编辑」的部分稿，但绝不能没有校验就发布。
            draft = validate_workflow_report(draft, contract)
            warning = f"成稿编辑未完成：{exc}"
    return draft, warning, usage, tool_names, llm_round_ms
