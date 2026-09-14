"""Prompt/output graphs execute directly, independently of automation planning."""

from __future__ import annotations

import asyncio
import json
import logging
import re
import threading
import time
from dataclasses import asdict
from datetime import datetime
from html import unescape
from pathlib import Path
from typing import Any

from .agent_runtime import run_agent_sync
from .artifacts import write_artifact
from .automation_config import get_automation_config, get_workflow_config
from .automation_policy import AUTOMATION_CHILD_TOOLS, filter_executor_tools
from .automation_trace import AutomationRunTraceWriter
from .run_workspace import (
    _update_manifest,
    create_run_workspace,
    write_run_report,
)
from .validation_contracts import report_artifact_relpath

logger = logging.getLogger(__name__)
SERVICE_DIR = Path(__file__).resolve().parent.parent
UNSUPPORTED_NODES = "工作流首期仅支持 提示词/输出 节点"

# 新轨道的内部细节泄露检查：只禁强审计特征（子代理/轮次/harness/审计文件名等），
# 不禁「预算」「工具」「脚本」等正常业务词（旧轨 INTERNAL_MECHANISM_RE 过宽，误伤自由写作）。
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


def parse_workflow(definition: dict) -> tuple[str, dict]:
    """Validate the v1 prompt → output graph; never use the serialized prompt."""
    params = definition.get("params") or {}
    graph = params.get("workflow") if isinstance(params, dict) else None
    if not isinstance(graph, dict) or graph.get("version") != 1:
        raise ValueError("工作流图缺失或版本无效")
    if graph.get("mode") != "workflow":
        raise ValueError("工作流 mode 必须为 workflow")
    nodes, edges = graph.get("nodes"), graph.get("edges")
    if not isinstance(nodes, list) or not nodes or not isinstance(edges, list):
        raise ValueError("工作流 nodes/edges 无效")
    by_id: dict[str, dict] = {}
    for node in nodes:
        if not isinstance(node, dict):
            raise TypeError("工作流节点无效")
        if node.get("type") not in {"prompt", "output"}:
            raise ValueError(UNSUPPORTED_NODES)
        node_id = node.get("id")
        if not isinstance(node_id, str) or not node_id.strip() or node_id in by_id:
            raise ValueError("工作流节点 id 缺失或重复")
        if not isinstance(node.get("data"), dict):
            raise TypeError("工作流节点 data 必须是对象")
        by_id[node_id] = node
    prompts = [node for node in nodes if node["type"] == "prompt"]
    outputs = [node for node in nodes if node["type"] == "output"]
    if not prompts or len(outputs) != 1:
        raise ValueError("工作流需要提示词节点和且仅有一个输出节点")
    connected: set[str] = set()
    edge_ids: set[str] = set()
    for edge in edges:
        if not isinstance(edge, dict):
            raise TypeError("工作流连线无效")
        source, target, edge_id = edge.get("source"), edge.get("target"), edge.get("id")
        if not all(isinstance(v, str) and v for v in (source, target, edge_id)):
            raise ValueError("工作流连线 id/source/target 缺失")
        if edge_id in edge_ids or source in connected:
            raise ValueError("工作流连线重复")
        if (
            source not in by_id
            or by_id[source]["type"] != "prompt"
            or target != outputs[0]["id"]
        ):
            raise ValueError("工作流连线仅支持 提示词 → 输出，不能有环或悬空引用")
        connected.add(source)
        edge_ids.add(edge_id)
    if connected != {node["id"] for node in prompts}:
        raise ValueError("所有提示词节点必须连接到输出节点")
    texts = [node["data"].get("text") for node in prompts]
    if any(not isinstance(text, str) or not text.strip() for text in texts):
        raise ValueError("提示词节点正文不能为空")
    output = outputs[0]["data"]
    historical = definition.get("output_contract") or {}
    if not isinstance(historical, dict):
        historical = {}
    fmt = output.get("format", historical.get("format", "markdown"))
    if fmt not in {"markdown", "html"}:
        raise ValueError("工作流输出 format 仅支持 markdown/html")
    instructions = output.get("supplement", historical.get("instructions", ""))
    if not isinstance(instructions, str):
        raise TypeError("工作流输出补充要求必须是文本")
    return "\n\n".join(text.strip() for text in texts), {
        "artifact_type": "report",
        "format": fmt,
        "instructions": instructions,
    }


def validate_workflow_report(content: str, contract: dict) -> str:
    """Validate reader prose including HTML, without changing the legacy gate."""
    text = str(content or "").strip()
    fenced = re.fullmatch(r"```(?:markdown|md|html)?\s*\n(.*?)\n```", text, re.DOTALL)
    if fenced:
        text = fenced.group(1).strip()
    if not text:
        raise ValueError("工作流未产出结论文档")
    try:
        json.loads(text)
    except ValueError:
        pass
    else:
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


def _output_instructions(contract: dict) -> str:
    format_instructions = (
        "必须输出完整 HTML 文档：使用 <html><body> 包裹（或 <article>/<section> 结构），"
        "标题用 <h1>/<h2>/<h3>，段落用 <p>，列表用 <ul>/<ol>/<li>，表格用 <table>；"
        "禁止输出 Markdown 语法（# 标题、**加粗**、- 列表）；"
        "系统会用程序校验标签，非 HTML 将被判失败并要求重写。"
        if contract["format"] == "html"
        else "必须输出完整 Markdown 文档：使用 # 标题、**加粗**、- 列表；"
        "禁止输出 HTML 标签包裹；系统会用程序校验格式，"
        "非 Markdown 将被判失败并要求重写。"
    )
    return (
        f"输出格式：{contract['format']}。直接输出完整结论文档，"
        f"不加代码围栏、不加 JSON 包装或过程说明。{format_instructions}\n"
        f"补充要求：{contract['instructions']}"
    )


def render_workflow_report(objective, contract, *, context, backend, settings, trace):
    """One direct writer followed by a tool-free humanizer, sharing one allowance."""
    from .agent_tool_registry import TOOL_REGISTRY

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
    for stage in ("writer", "humanizer"):
        if context["_cancel_event"].is_set():
            raise asyncio.CancelledError("工作流执行已取消")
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
                objective
                if stage == "writer"
                else f"按去 AI 味规则编辑以下成稿，保留格式、事实、来源和风险。\n\n{draft}",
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
                system_extra=_output_instructions(contract)
                + ("\n\n" + humanizer if stage == "humanizer" else ""),
                on_event=trace.record_event,
            )
            for key in usage:
                usage[key] += int(result.usage.get(key) or 0)
            tool_names.extend(result.tool_calls)
            llm_round_ms.extend(result.llm_round_ms)
            if context["_cancel_event"].is_set():
                raise asyncio.CancelledError("工作流执行已取消")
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
                        + objective,
                        role="executor",
                        mode="workflow",
                        max_iter=1,
                        max_tokens=12_000,
                        tools_allowlist=[],
                        context=context,
                        system_extra=_output_instructions(contract),
                        on_event=trace.record_event,
                    )
                    for key in usage:
                        usage[key] += int(result.usage.get(key) or 0)
                    tool_names.extend(result.tool_calls)
                    llm_round_ms.extend(result.llm_round_ms)
                    if context["_cancel_event"].is_set():
                        raise asyncio.CancelledError("工作流执行已取消")
                    if result.error:
                        raise ValueError(result.error)
                    repaired = str(result.answer or "").strip()
                    if not repaired:
                        raise ValueError(
                            f"修复轮未产出有效文档（{result.finish_reason}）"
                        )
                    draft = validate_workflow_report(repaired, contract)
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
            # A publishable draft can be partial, never completed without humanization.
            draft = validate_workflow_report(draft, contract)
            warning = f"成稿编辑未完成：{exc}"
    return draft, warning, usage, tool_names, llm_round_ms


def run_workflow_task(
    task_id: int,
    trigger: str,
    extra_prompt: str | None = None,
    user_id: int | None = None,
    run_id: int | None = None,
    started: datetime | None = None,
    cancel_event: threading.Event | None = None,
) -> dict[str, Any]:
    """Load the latest definition, render, persist, notify and finalize the run."""
    from .automation_runner import (
        _finalize_run_safely,
        _insert_run,
        _load_task,
        _notify_run_result,
        _now_local,
        _now_text,
        automation_artifact_stem,
        charge_automation_run,
        resolve_automation_backend,
    )
    from .scripts_runner import notify_enabled

    started = started or _now_local()
    uid = int(user_id or 0)
    task = None
    root = trace = None
    output_path = output_name = error = warning = None
    usage, tool_names, llm_round_ms = {}, [], []
    status, stage = "failed", "load"
    try:
        task = _load_task(task_id)
        if task is None:
            raise ValueError("任务不存在")
        uid = int(task["user_id"])
        if run_id is None:
            run_id = _insert_run(
                task_id=task_id,
                user_id=uid,
                status="running",
                trigger=trigger,
                started_at=_now_text(started),
                finished_at=None,
                output_path=None,
                output_name=None,
                error=None,
                task_name=task.get("name"),
            )
        definition = task.get("definition") or {}
        if isinstance(definition, str):
            definition = json.loads(definition)
        stage = "graph"
        settings = get_workflow_config()
        # Create an audit directory even when graph validation fails.
        root = create_run_workspace(
            uid,
            task_id,
            run_id,
            task_definition=definition,
            config_snapshot=asdict(settings),
        )
        trace = AutomationRunTraceWriter(
            run_root=root,
            user_id=uid,
            task_id=task_id,
            run_id=run_id,
            trace_id=f"workflow-{run_id}",
        )
        trace.record_start({"track": "workflow"})
        objective, contract = parse_workflow(definition)
        root = create_run_workspace(
            uid,
            task_id,
            run_id,
            output_contract=contract,
        )
        if extra_prompt:
            objective += f"\n\n补充要求：{extra_prompt}"
        backend = resolve_automation_backend()
        context = {
            "user_id": uid,
            "task_id": task_id,
            "run_id": run_id,
            "run_workspace": str(root),
            "_run_workspace": str(root),
            "_trace_tool_call": trace.record_tool_call,
            "_cancel_event": cancel_event or threading.Event(),
            "_hard_deadline_monotonic": time.monotonic()
            + settings.workflow_wall_timeout_sec,
            "_tool_timeout_sec": 120.0,
            "_workflow_runtime": True,
            "_workflow_wrapup_window_sec": settings.workflow_wrapup_window_sec,
            "_workflow_final_instruction": (
                _output_instructions(contract)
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
        stage = "render"
        content, warning, usage, tool_names, llm_round_ms = render_workflow_report(
            objective,
            contract,
            context=context,
            backend=backend,
            settings=settings,
            trace=trace,
        )
        if context["_cancel_event"].is_set():
            raise asyncio.CancelledError("工作流执行已取消")
        stage = "persist"
        content = validate_workflow_report(content, contract)
        write_run_report(root, content)
        artifact = write_artifact(
            uid,
            automation_artifact_stem(task.get("name") or "任务"),
            content,
            Path(report_artifact_relpath(contract)).suffix.lstrip("."),
            task_id=task_id,
            run_id=run_id,
        )
        output_path, output_name = str(artifact["path"]), str(artifact["name"])
        _update_manifest(root, lambda manifest: manifest.update(artifact_copy=artifact))
        status = "partial" if warning else "completed"
        try:
            charge_automation_run(
                user_id=uid,
                run_id=run_id,
                model_key=backend,
                usage=usage,
                prompt=objective,
                answer=content,
            )
        except Exception:
            logger.exception("workflow billing failed run_id=%s", run_id)
    except (Exception, asyncio.CancelledError) as exc:
        error = str(exc) or "工作流执行已取消"
        logger.warning(
            "workflow failed run_id=%s stage=%s: %s",
            run_id,
            stage,
            error,
            exc_info=True,
        )
    finally:
        # Existing DB CHECK / scheduler / notification contracts use success.
        storage_status = "success" if status == "completed" else status
        run_id = _finalize_run_safely(
            run_id,
            task_id=task_id,
            user_id=uid,
            status=storage_status,
            trigger=trigger,
            started_at=_now_text(started),
            finished_at=_now_text(),
            output_path=output_path,
            output_name=output_name,
            error=error,
            task_name=(task or {}).get("name"),
            warning=warning,
            track="workflow",
            stage_failed=stage if error else None,
            tool_names=tool_names,
            llm_round_ms=llm_round_ms,
            usage_breakdown={"workflow": usage},
            final_action=status,
            outcome_status=storage_status if status != "failed" else None,
        )
        if root:
            try:
                _update_manifest(
                    root,
                    lambda manifest: manifest.update(
                        status=status, error=error, usage=usage
                    ),
                )
            except Exception:
                logger.exception(
                    "workflow manifest finalization failed run_id=%s", run_id
                )
        if trace:
            trace.record_event(
                {"kind": "workflow_finished", "status": status, "error": error}
            )
        if task and notify_enabled(task, None):
            try:
                _notify_run_result(
                    task,
                    storage_status,
                    run_id,
                    output_path,
                    output_name,
                    error,
                    warning=warning,
                    outcome_status=storage_status if status != "failed" else None,
                )
            except Exception:
                logger.exception("workflow notification failed run_id=%s", run_id)
    return {
        "skipped": False,
        "run_id": run_id,
        "status": status,
        "storage_status": storage_status,
        "output_path": output_path,
        "output_name": output_name,
        "error": error,
        "warning": warning,
        "manifest_path": str(root / "manifest.json") if root else None,
    }
