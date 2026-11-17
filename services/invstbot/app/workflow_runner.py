"""工作流轨道的编排壳：装载任务 → 编译图 → 按拓扑波次执行 → 落盘 / 计费 / 收尾。

Phase 1-C 之后本模块只负责 I/O 副作用与 run 生命周期（DB run 行、运行工作区、trace、
计费、旧轨通知），节点行为在 ``app/workflow/nodes/``，阶段顺序由 ``app/workflow/schedule``
给出。文件末尾的「兼容导出」保留旧名字给既有调用方与测试，
新代码请直接从 ``app.workflow.*`` 导入。
"""

from __future__ import annotations

import asyncio
import json
import logging
import threading
import time
from dataclasses import asdict
from datetime import datetime
from pathlib import Path
from typing import Any

from .artifacts import write_artifact
from .automation_config import get_workflow_config
from .automation_trace import AutomationRunTraceWriter
from .html_report import prepare_persisted_report
from .run_workspace import (
    _update_manifest,
    create_run_workspace,
    write_run_report,
)
from .points import (
    InsufficientPointsError,
    ensure_points_for_run,
    get_balance,
    release_run_reservation,
)
from .validation_contracts import report_artifact_relpath
from .workflow import activation as _activation
from .workflow import contract as _contract
from .workflow import fin_policy as _fin_policy
from .workflow import graph as _graph
from .workflow import harness as _harness
from .workflow import kernel as _kernel
from .workflow import plan as _plan
from .workflow.nodes import data_api as _data_api
from .workflow.nodes import data_factor as _data_factor
from .workflow.nodes import notify as _notify
from .workflow.schedule import iter_runner_stages

logger = logging.getLogger(__name__)
SERVICE_DIR = Path(__file__).resolve().parent.parent


def _join_warning(*parts: str | None) -> str | None:
    texts = [str(part).strip() for part in parts if part and str(part).strip()]
    return "\n".join(texts) if texts else None


def run_workflow_task(
    task_id: int,
    trigger: str,
    extra_prompt: str | None = None,
    user_id: int | None = None,
    run_id: int | None = None,
    started: datetime | None = None,
    cancel_event: threading.Event | None = None,
    watch_node_id: str | None = None,
) -> dict[str, Any]:
    """装载最新定义、执行、落盘、通知并收尾一次 run。"""
    from .automation_runner import (
        INSUFFICIENT_POINTS_STATUS,
        _finalize_run_safely,
        _insert_run,
        _load_task,
        _notify_run_result,
        _now_local,
        _now_text,
        _user_cancel_requested,
        automation_artifact_stem,
        charge_automation_run,
        notify_insufficient_points_run,
        resolve_automation_backend,
    )
    from .scripts_runner import notify_enabled
    from .workflow_sentinels import NoHit

    started = started or _now_local()
    uid = int(user_id or 0)
    task = None
    root = trace = None
    output_path = output_name = error = warning = None
    content = None
    notify_nodes: list[dict] = []
    usage, tool_names, llm_round_ms = {}, [], []
    kernel: _kernel.WorkflowKernel | None = None
    activation = None
    status, stage = "failed", "load"
    send_conclusion = True
    reserve_ref: str | None = None
    points_block: InsufficientPointsError | None = None
    try:
        task = _load_task(task_id)
        if task is None:
            raise ValueError("任务不存在")
        uid = int(task["user_id"])
        reserve_ref = f"workflow-task:{int(task_id)}"
        # 1213/1205 由 ensure_points_for_run 整段重放（最多 3 次）；此处不要只重试一条 SQL。
        ensure_points_for_run(
            uid,
            "workflow",
            resolve_automation_backend(),
            hint={"task_id": int(task_id)},
            reserve=True,
            ref_id=reserve_ref,
        )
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
        # 图校验失败也要留下审计目录。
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
        plan = _plan.compile_workflow(definition)
        objective, contract = plan.objective, plan.contract
        notify_nodes = plan.specs("notify")
        eligible, activation = _activation.workflow_activation(
            definition, trigger, watch_node_id
        )
        trace.record_event({"kind": "workflow_activation", **activation})
        root = create_run_workspace(uid, task_id, run_id, output_contract=contract)
        if extra_prompt:
            objective += f"\n\n补充要求：{extra_prompt}"
        cancel = cancel_event or threading.Event()
        deadline = time.monotonic() + settings.workflow_wall_timeout_sec
        kernel = _kernel.WorkflowKernel(
            plan,
            _kernel.RunContext(
                user_id=uid,
                task_id=task_id,
                run_id=run_id,
                run_root=root,
                trace=trace,
                settings=settings,
                cancel_event=cancel,
                deadline=deadline,
                task_name=task.get("name") or "",
            ),
        )
        stage = "sentinel"
        backend = resolve_automation_backend()
        rendered = None
        for step in iter_runner_stages(plan, trigger=trigger):
            if step.kind == "notify":
                continue
            stage = step.stage_name
            if step.kind == "sentinels":
                kernel.run_sentinels(eligible=eligible, definition=definition)
                if trigger == "watch":
                    kernel.attach_watch_event(watch_node_id)
            elif step.kind == "material" and step.node_type:
                kernel.collect_material_type(
                    step.node_type, objective, active=step.active
                )
            elif step.kind == "render":
                rendered = kernel.render(
                    objective, backend=backend, trigger=trigger
                )
                content, warning = rendered.content, rendered.warning
                usage, tool_names, llm_round_ms = (
                    rendered.usage,
                    rendered.tool_names,
                    rendered.llm_round_ms,
                )
        if rendered is None:
            raise RuntimeError("工作流未进入成稿阶段")
        stage = "persist"
        content = _harness.validate_workflow_report(content, contract)
        persisted = prepare_persisted_report(
            content, contract, title=task.get("name") or "分析报告"
        )
        write_run_report(root, persisted)
        artifact = write_artifact(
            uid,
            automation_artifact_stem(task.get("name") or "任务"),
            persisted,
            Path(report_artifact_relpath(contract)).suffix.lstrip("."),
            task_id=task_id,
            run_id=run_id,
        )
        output_path, output_name = str(artifact["path"]), str(artifact["name"])
        _update_manifest(root, lambda manifest: manifest.update(artifact_copy=artifact))
        material_gaps = kernel.blocking_data_failures() if kernel is not None else []
        if material_gaps:
            send_conclusion = False
            warning = _join_warning(
                warning, "材料缺失：" + "；".join(material_gaps)
            )
        status = "partial" if warning or material_gaps else "completed"
        try:
            charge_automation_run(
                user_id=uid,
                run_id=run_id,
                model_key=backend,
                usage=usage,
                prompt=objective,
                answer=content,
            )
        except Exception as exc:
            logger.exception("workflow billing failed run_id=%s", run_id)
            warning = _join_warning(warning, f"计费失败，待补扣：{exc}")
            status = "partial"
        else:
            if get_balance(uid) < 0:
                warning = _join_warning(warning, "已超支入账")
        if notify_nodes and content and send_conclusion:
            stage = "notify"
            notify_warning = kernel.notify(
                task=task,
                content=content,
                output_path=output_path,
                analysis_content=rendered.analysis_content,
            )
            if notify_warning:
                warning = _join_warning(warning, notify_warning)
                status = "partial"
    except NoHit:
        status = "no_hit"
    except InsufficientPointsError as exc:
        status = INSUFFICIENT_POINTS_STATUS
        stage = INSUFFICIENT_POINTS_STATUS
        error = str(exc)
        points_block = exc
        send_conclusion = False
        logger.info(
            "workflow run blocked insufficient points task_id=%s user_id=%s error=%s",
            task_id,
            uid,
            exc,
        )
    except (Exception, asyncio.CancelledError) as exc:
        status = "failed"
        error = str(exc) or "工作流执行已取消"
        logger.warning(
            "workflow failed run_id=%s stage=%s: %s",
            run_id,
            stage,
            error,
            exc_info=True,
        )
    finally:
        if reserve_ref:
            release_run_reservation(reserve_ref)
        # 既有 DB CHECK / 调度 / 通知契约用 success 表示完成。
        storage_status = "success" if status == "completed" else status
        sentinel = kernel.sentinel if kernel is not None else {"results": []}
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
            outcome_status=storage_status
            if status in {"completed", "partial"}
            else None,
        )
        if sentinel["results"] or activation is not None:
            from .db import get_conn

            # 对外的节点结果列表保持原样；run 级激活摘要只加一次。
            stored_results = [dict(result) for result in sentinel["results"]]
            if activation is not None:
                if not stored_results:
                    stored_results.append({"kind": "workflow_activation"})
                stored_results[0]["activation"] = activation
            with get_conn() as conn:
                conn.execute(
                    "UPDATE automation_run SET sentinel_results = ? WHERE id = ?",
                    (json.dumps(stored_results, ensure_ascii=False), run_id),
                )
        if _user_cancel_requested(task_id):
            status = storage_status = "failed"
            error = "用户终止"
            output_path = output_name = None
        node_results: list[dict[str, Any]] = []
        if kernel is not None:
            # 未跑到的节点补 skipped，让 manifest / 前端拿到每个节点的本次结论。
            kernel.finalize_missing(stage=stage, status=status)
            node_results = kernel.node_results_json()
        if root:
            try:
                _update_manifest(
                    root,
                    lambda manifest: manifest.update(
                        status=status,
                        error=error,
                        usage=usage,
                        sentinel_results=sentinel["results"],
                        node_results=node_results,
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
        if points_block is not None and task is not None:
            try:
                notify_insufficient_points_run(
                    task, run_id, points_block, when=started
                )
            except Exception:
                logger.exception(
                    "workflow insufficient-points notification failed run_id=%s",
                    run_id,
                )
        elif (
            status != "no_hit"
            and task
            and notify_enabled(task, None)
            and not notify_nodes
            and send_conclusion
        ):
            try:
                _notify_run_result(
                    task,
                    storage_status,
                    run_id,
                    output_path,
                    output_name,
                    error,
                    warning=warning,
                    outcome_status=storage_status
                    if status in {"completed", "partial"}
                    else None,
                )
            except Exception:
                logger.exception("workflow notification failed run_id=%s", run_id)
    return {
        "skipped": False,
        "run_id": run_id,
        "status": status,
        "storage_status": storage_status,
        "sentinel_results": sentinel["results"],
        "node_results": node_results,
        "output_path": output_path,
        "output_name": output_name,
        "error": error,
        "warning": warning,
        "manifest_path": str(root / "manifest.json") if root else None,
    }


# --------------------------------------------------------------------------- 兼容导出
# 下面的名字是抽取前 workflow_runner 的公开面，供 automation.py / workflow_signals.py /
# automation_runner.py 与既有测试继续 import。打桩请指向定义模块（app.workflow.*）。
parse_workflow = _plan.parse_workflow
compile_workflow = _plan.compile_workflow
has_data_branch = _activation.has_data_branch
workflow_activation = _activation.workflow_activation
render_workflow_report = _harness.render_workflow_report
validate_workflow_report = _harness.validate_workflow_report
WORKFLOW_INTERNAL_LEAK_RE = _harness.WORKFLOW_INTERNAL_LEAK_RE
_output_instructions = _harness.output_instructions
UNSUPPORTED_NODES = _graph.UNSUPPORTED_NODES
_ALLOWED_WORKFLOW_TYPES = _contract.ALLOWED_NODE_TYPES
_WORKFLOW_EDGE_ERROR = _graph.EDGE_ERROR
_NOTIFY_CHANNELS = _contract.NOTIFY_CHANNELS
_FIN_DATA_PREFIX = _fin_policy.PATH_PREFIX
_FIN_PATH_SEGMENT_RE = _fin_policy.SEGMENT_RE
_FIN_DENY_SEGMENTS = _fin_policy.DENY_SEGMENTS
_FIN_POST_ALLOW_EXACT = _fin_policy.POST_ALLOW_EXACT
_FIN_POST_ALLOW_PREFIXES = _fin_policy.POST_ALLOW_PREFIXES
fin_path_has_traversal = _fin_policy.fin_path_has_traversal
fin_request_policy_error = _fin_policy.fin_request_policy_error
_FIN_PATH_TRAVERSAL_ERROR = _data_api.TRAVERSAL_ERROR
_DEFAULT_TOOL_TIMEOUT_SEC = _kernel.DEFAULT_TOOL_TIMEOUT_SEC
_FACTOR_MATERIAL_PREFIX = _data_factor.MATERIAL_PREFIX
_FACTOR_SYSTEM_EXTRA = _data_factor.SYSTEM_EXTRA
_FACTOR_ALL_FAILED = _data_factor.ALL_FAILED
_FACTOR_NO_TS_CODE = _data_factor.NO_TS_CODE
_SCREEN_EXECUTE_PATH = _data_factor.SCREEN_EXECUTE_PATH
_factor_target_kind = _data_factor.factor_target_kind
_is_screen_factor = _data_factor.is_screen_factor
_normalize_screen_condition = _data_factor.normalize_screen_condition
_normalize_screen_value = _data_factor.normalize_screen_value
_resolve_screen_window = _data_factor.resolve_screen_window
_screen_condition_summary = _data_factor.screen_condition_summary
_collect_factor_materials = _data_factor.collect_materials
_DATA_API_MATERIAL_PREFIX = _data_api.MATERIAL_PREFIX
_DATA_API_SYSTEM_EXTRA = _data_api.SYSTEM_EXTRA
_DATA_API_ALL_FAILED = _data_api.ALL_FAILED
_collect_data_api_materials = _data_api.collect_materials
_data_api_missing_params = _data_api.missing_params
_infer_data_api_params = _data_api.infer_params
_safe_fin_path = _data_api.safe_fin_path
_send_workflow_node_notifications = _notify.send_notifications
