"""工作流内核：按拓扑波次执行 ``WorkflowPlan``，产出结构化 ``NodeResult``。

v1 图（材料不作为哨兵上游）塌缩后的波次等于抽取前的四段
（哨兵 → 材料 → 成稿 → 通知）；材料→gate 的新图会把材料波插到
依赖它的哨兵之前。``workflow_runner`` 按 ``iter_runner_stages`` 调用本模块。

- 每个节点在每次 run 都留下一条 ``NodeResult``（status / duration / reason / rendered /
  payload / capability stamp），随 ``workflow_node`` trace 事件即时写入 events.jsonl，并在 run 结束时整体
  落到 manifest.json 的 ``node_results``（ADR-0003）。``automation_run.sentinel_results``
  的 DB 契约不变，仍由哨兵阶段原样产出。
- 材料节点按契约 ``category == material`` 自动纳入，不再在编排壳里点名因子 / 数据接口。

I/O 副作用（DB run 行、产物落盘、计费、旧轨通知）留在 ``workflow_runner.run_workflow_task``。
"""

from __future__ import annotations

import asyncio
import json
import logging
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from . import harness as _harness
from .capabilities import capability_stamp, resolve_node_capability
from .nodes import HANDLERS, MaterialOutcome, material_types
from .nodes import notify as _notify_node
from .plan import NodePlan, WorkflowPlan

logger = logging.getLogger(__name__)

DEFAULT_TOOL_TIMEOUT_SEC = 120.0
PAYLOAD_JSON_LIMIT = 4000
STATUS_OK = "ok"
STATUS_FAILED = "failed"
STATUS_SKIPPED = "skipped"
STAGE_SENTINEL = "sentinel"
STAGE_MATERIAL = "material"
STAGE_HARNESS = "harness"
STAGE_NOTIFY = "notify"
STAGE_UNREACHED = "unreached"
HANDLER_NO_OUTCOME = "材料节点未返回结果"
NOT_REACHED_REASON = "未执行：run 在 {stage} 阶段结束（{status}）"
# 哨兵阶段先于材料阶段，脚本材料按旧文案追加在数据接口材料之后。
SENTINEL_MATERIAL_HEADER = "脚本优先采纳材料：\n"


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def _bounded_payload(
    payload: Any, limit: int = PAYLOAD_JSON_LIMIT
) -> tuple[Any, str | None]:
    """结构化 payload 进 node_results 前受大小上限约束；超限只留说明。"""
    if payload is None:
        return None, None
    try:
        text = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    except (TypeError, ValueError):
        return None, "payload 不可序列化"
    if len(text) > limit:
        return None, f"payload 超过 {limit} 字符（{len(text)}），已省略"
    return payload, None


@dataclass
class NodeResult:
    node_id: str
    type: str
    stage: str
    status: str
    duration_ms: float = 0.0
    reason: str = ""
    rendered: str | None = None
    payload: Any = None
    payload_omitted: str | None = None
    as_of: str | None = None
    produced_at: str = field(default_factory=_now_iso)
    extra: dict[str, Any] = field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        record: dict[str, Any] = {
            "node_id": self.node_id,
            "type": self.type,
            "stage": self.stage,
            "status": self.status,
            "duration_ms": self.duration_ms,
            "reason": self.reason,
            "rendered": self.rendered,
            "payload": self.payload,
            "as_of": self.as_of,
            "produced_at": self.produced_at,
        }
        if self.payload_omitted:
            record["payload_omitted"] = self.payload_omitted
        record.update(self.extra)
        return record


@dataclass
class RunContext:
    """一次 run 的运行期环境；由编排壳装配，内核只读。"""

    user_id: int
    task_id: int
    run_id: int | None
    run_root: Path
    trace: Any
    settings: Any
    cancel_event: threading.Event
    deadline: float
    task_name: str = ""
    tool_timeout_sec: float = DEFAULT_TOOL_TIMEOUT_SEC

    def remaining_sec(self) -> float:
        return max(0.001, self.deadline - time.monotonic())


@dataclass
class HarnessOutcome:
    content: str
    warning: str | None
    usage: dict[str, int]
    tool_names: list[str]
    llm_round_ms: list[float]
    analysis_content: str | None


class WorkflowKernel:
    """阶段执行器：每个阶段一个方法，编排壳按固定顺序调用。"""

    def __init__(self, plan: WorkflowPlan, ctx: RunContext) -> None:
        self.plan = plan
        self.ctx = ctx
        self.node_results: list[NodeResult] = []
        self.sentinel: dict[str, Any] = {"hit": True, "results": [], "materials": None}
        # 材料类型 → 拼好的文本投影（None 表示该类型没有节点或未激活）。
        self.materials: dict[str, str | None] = {}
        self.agent_context: dict[str, Any] | None = None

    # ------------------------------------------------------------ 记录

    def record(self, result: NodeResult) -> NodeResult:
        if "capability" not in result.extra:
            stamp = self._capability_stamp(result.node_id)
            if stamp:
                result.extra["capability"] = stamp
        self.node_results.append(result)
        try:
            self.ctx.trace.record_event({"kind": "workflow_node", **result.as_dict()})
        except Exception:
            logger.exception(
                "workflow_node trace failed node_id=%s run_id=%s",
                result.node_id,
                self.ctx.run_id,
            )
        return result

    def node_results_json(self) -> list[dict[str, Any]]:
        return [result.as_dict() for result in self.node_results]

    def finalize_missing(self, *, stage: str, status: str) -> list[NodeResult]:
        """run 收尾：没留下任何结果的节点补一条 ``skipped``，保证每个节点每次 run 至少一条。

        哨兵未命中、图校验后失败、成稿失败等都会让后续阶段整体不执行；补记的
        ``reason`` 说明 run 停在了哪个阶段，方便前端按节点着色而不必反推。
        """
        seen = {result.node_id for result in self.node_results}
        added: list[NodeResult] = []
        for plan in self.plan.nodes:
            if plan.node_id in seen:
                continue
            added.append(
                self.record(
                    NodeResult(
                        node_id=plan.node_id,
                        type=plan.type,
                        stage=STAGE_UNREACHED,
                        status=STATUS_SKIPPED,
                        reason=NOT_REACHED_REASON.format(stage=stage, status=status),
                    )
                )
            )
        return added

    def _capability_stamp(self, node_id: str) -> str | None:
        plan = next((item for item in self.plan.nodes if item.node_id == node_id), None)
        if plan is None:
            return None
        return capability_stamp(resolve_node_capability(plan.type, plan.spec))

    def material_payloads(self) -> dict[str, Any]:
        return {
            result.node_id: result.payload
            for result in self.node_results
            if result.stage == STAGE_MATERIAL
            and result.status == STATUS_OK
            and result.payload is not None
        }

    def material_records(self) -> dict[str, dict[str, Any]]:
        records: dict[str, dict[str, Any]] = {}
        for result in self.node_results:
            records[result.node_id] = {
                "rendered": result.rendered,
                "payload": result.payload,
            }
        return records

    def blocking_data_failures(self) -> list[str]:
        """材料或脚本取数失败，禁止把本次 run 写成 completed / 发结论型通知。"""
        reasons: list[str] = []
        for result in self.node_results:
            if result.status != STATUS_FAILED:
                continue
            if result.stage == STAGE_MATERIAL or result.type == "data_script":
                reasons.append(result.reason or f"{result.type}:{result.node_id}")
        from ..gap_alert import dedupe_gap_texts

        return dedupe_gap_texts(reasons)

    def material_as_of(self) -> str | None:
        for result in self.node_results:
            stamp = str(result.as_of or "").strip()
            if stamp:
                return stamp
        return None

    # ------------------------------------------------------------ 哨兵阶段

    def run_sentinels(
        self, *, eligible: set[str] | None, definition: dict
    ) -> dict[str, Any]:
        """执行脚本 / gate / watch；未命中抛 ``NoHit``。``sentinel_results`` 形状不变。"""
        from ..workflow_sentinels import NoHit, evaluate_sentinels

        self.sentinel = evaluate_sentinels(
            definition,
            self.ctx.task_id,
            cancel_event=self.ctx.cancel_event,
            deadline=self.ctx.deadline,
            user_id=self.ctx.user_id,
            eligible=eligible,
            task_name=self.ctx.task_name,
            material_payloads=self.material_payloads(),
        )
        types = {plan.node_id: plan.type for plan in self.plan.nodes}
        for result in self.sentinel["results"]:
            self.ctx.trace.record_event({"kind": "workflow_sentinel", **result})
            node_id = str(result.get("nodeId") or "")
            payload, omitted = _bounded_payload(
                result.get("detail") or result.get("data")
            )
            if result.get("skipped"):
                status = STATUS_SKIPPED
            elif result.get("ok") is False:
                status = STATUS_FAILED
            else:
                status = STATUS_OK
            self.record(
                NodeResult(
                    node_id=node_id,
                    type=types.get(node_id, "sentinel"),
                    stage=STAGE_SENTINEL,
                    status=status,
                    duration_ms=float(result.get("durationMs") or 0),
                    reason=str(result.get("reason") or ""),
                    payload=payload,
                    payload_omitted=omitted,
                    extra={"hit": result.get("hit")},
                )
            )
        if not self.sentinel["hit"]:
            raise NoHit()
        return self.sentinel

    def attach_watch_event(self, watch_node_id: str | None) -> None:
        """watch 触发：把命中事件的明细与通知文案并入脚本材料（与抽取前一致）。"""
        event = next(
            r for r in self.sentinel["results"] if r["nodeId"] == watch_node_id
        )
        self.sentinel["materials"] = "\n".join(
            filter(
                None,
                [
                    self.sentinel["materials"],
                    json.dumps(event.get("detail"), ensure_ascii=False),
                    event.get("notificationText"),
                ],
            )
        )

    # ------------------------------------------------------------ 材料阶段

    def collect_material_type(
        self, node_type: str, objective: str, *, active: bool = True
    ) -> str | None:
        """一类材料节点的取数与文本投影；``active=False``（watch 触发）整类记为跳过。

        取数跑在 ``_run_sync_with_timeout`` 里，role_key 沿用旧值，保证墙钟与取消语义不变。
        """
        from ..automation_runner import _run_sync_with_timeout

        plans = self.plan.of_type(node_type)
        if not active:
            for plan in plans:
                self.record(
                    NodeResult(
                        node_id=plan.node_id,
                        type=node_type,
                        stage=STAGE_MATERIAL,
                        status=STATUS_SKIPPED,
                        reason="未激活（触发源不匹配）",
                    )
                )
            self.materials[node_type] = None
            return None
        handler = HANDLERS[node_type]
        specs = [plan.spec for plan in plans]
        outcomes: list[MaterialOutcome] = _run_sync_with_timeout(
            lambda: handler.collect(
                specs,
                objective,
                cancel_event=self.ctx.cancel_event,
                deadline=self.ctx.deadline,
                tool_timeout_sec=self.ctx.tool_timeout_sec,
            ),
            context={"_cancel_event": self.ctx.cancel_event},
            timeout_sec=self.ctx.remaining_sec(),
            role_key=MATERIAL_ROLE_KEYS.get(node_type, f"workflow-{node_type}"),
        )
        self._record_material_outcomes(node_type, plans, outcomes)
        text = handler.join(outcomes) if outcomes else None
        self.materials[node_type] = text
        return text

    def collect_materials(
        self, objective: str, *, active: bool = True
    ) -> dict[str, str | None]:
        """按 ``material_types()`` 顺序逐类取数；返回 {类型: 文本投影}。"""
        for node_type in material_types():
            self.collect_material_type(node_type, objective, active=active)
        return self.materials

    def _record_material_outcomes(
        self, node_type: str, plans: list[NodePlan], outcomes: list[MaterialOutcome]
    ) -> None:
        """按位置把 outcome 记到节点上；handler 少给的节点记失败，多给的忽略（材料层只降级不阻断）。"""
        outcomes = list(outcomes or [])
        if len(outcomes) != len(plans):
            logger.warning(
                "material handler %s returned %d outcomes for %d nodes run_id=%s",
                node_type,
                len(outcomes),
                len(plans),
                self.ctx.run_id,
            )
        for index, plan in enumerate(plans):
            if index >= len(outcomes):
                self.record(
                    NodeResult(
                        node_id=plan.node_id,
                        type=node_type,
                        stage=STAGE_MATERIAL,
                        status=STATUS_FAILED,
                        reason=HANDLER_NO_OUTCOME,
                    )
                )
                continue
            outcome = outcomes[index]
            payload, omitted = _bounded_payload(outcome.payload)
            extra: dict[str, Any] = {}
            if outcome.merged_into is not None and 0 <= outcome.merged_into < len(
                plans
            ):
                extra["merged_into"] = plans[outcome.merged_into].node_id
            if outcome.inferred:
                extra["inferred"] = dict(outcome.inferred)
            if outcome.path:
                extra["path"] = outcome.path
            self.record(
                NodeResult(
                    node_id=plan.node_id,
                    type=node_type,
                    stage=STAGE_MATERIAL,
                    status=STATUS_OK if outcome.ok else STATUS_FAILED,
                    duration_ms=outcome.duration_ms,
                    reason=outcome.reason,
                    rendered=outcome.line,
                    payload=payload,
                    payload_omitted=omitted,
                    as_of=outcome.as_of,
                    extra=extra,
                )
            )

    def harness_materials(self) -> list[tuple[str, str, str]]:
        """按材料类型顺序装配 (表头, 正文, 系统补充)；脚本材料追加到最后一类之后。"""
        items: list[tuple[str, str, str]] = []
        types = material_types()
        sentinel_text = self.sentinel.get("materials") or ""
        for node_type in types:
            handler = HANDLERS[node_type]
            text = self.materials.get(node_type) or ""
            if node_type == types[-1] and sentinel_text:
                text = "\n".join(
                    filter(None, [text, SENTINEL_MATERIAL_HEADER + sentinel_text])
                )
            items.append((handler.material_prefix, text, handler.material_system_extra))
        if not types and sentinel_text:
            items.append(("", SENTINEL_MATERIAL_HEADER + sentinel_text, ""))
        return self._apply_material_budget(items)

    def _apply_material_budget(
        self, items: list[tuple[str, str, str]]
    ) -> list[tuple[str, str, str]]:
        from . import binding as _binding

        policy = {}
        for plan in self.plan.of_type("prompt"):
            if isinstance(plan.spec.get("materials_policy"), dict):
                policy = plan.spec["materials_policy"]
                break
        if not policy:
            return items
        max_chars = int(policy.get("max_tokens") or policy.get("max_chars") or 0)
        if max_chars <= 0:
            return items
        truncate = str(policy.get("truncate") or "tail")
        budgeted: list[tuple[str, str, str]] = []
        for prefix, text, extra in items:
            clipped, meta = _binding.apply_material_budget(
                text, max_chars=max_chars, truncate=truncate
            )
            if meta:
                try:
                    self.ctx.trace.record_event(
                        {
                            "kind": "workflow_material_budget",
                            "prefix": prefix[:40],
                            **meta,
                        }
                    )
                except Exception:
                    logger.exception("material budget trace failed run_id=%s", self.ctx.run_id)
            budgeted.append((prefix, clipped, extra))
        return budgeted

    # ------------------------------------------------------------ 成稿阶段

    def resolve_runtime_objective(self, fallback: str, *, trigger: str) -> tuple[str, str | None]:
        """有 branch 时只取命中路径的提示词；有 template 时做绑定替换。"""
        from . import binding as _binding
        from .nodes.branch import select_prompt_id

        selected_id = None
        branches = self.plan.of_type("branch")
        prompt_by_id = {plan.node_id: plan for plan in self.plan.of_type("prompt")}
        if branches:
            selected_id = select_prompt_id(branches[0].spec, trigger=trigger)
        vars_map = self._graph_vars()
        materials = self.material_records()

        def render_spec(spec: dict[str, Any]) -> str:
            template = spec.get("template")
            if isinstance(template, str) and template.strip():
                return _binding.render_template(
                    template, materials=materials, vars=vars_map
                ).strip()
            return str(spec.get("text") or "").strip()

        if selected_id and selected_id in prompt_by_id:
            body = render_spec(prompt_by_id[selected_id].spec)
            return (body or fallback, selected_id)
        if any(plan.spec.get("template") for plan in self.plan.of_type("prompt")):
            bodies = [
                render_spec(plan.spec)
                for plan in self.plan.of_type("prompt")
                if render_spec(plan.spec)
            ]
            return ("\n\n".join(bodies) or fallback, selected_id)
        return fallback, selected_id

    def _graph_vars(self) -> dict[str, Any]:
        raw = self.plan.graph.raw if self.plan.graph else {}
        declared = raw.get("inputs") if isinstance(raw, dict) else {}
        values: dict[str, Any] = {}
        if isinstance(declared, dict):
            for name, spec in declared.items():
                if isinstance(spec, dict) and "value" in spec:
                    values[name] = spec["value"]
        return values

    def render(self, objective: str, *, backend: str, trigger: str = "manual") -> HarnessOutcome:
        from ..automation_runner import _run_sync_with_timeout
        from . import binding as _binding

        objective, selected_prompt_id = self.resolve_runtime_objective(
            objective, trigger=trigger
        )
        contract = self.plan.contract
        self.agent_context = _harness.build_agent_context(
            user_id=self.ctx.user_id,
            task_id=self.ctx.task_id,
            run_id=self.ctx.run_id,
            run_root=self.ctx.run_root,
            trace=self.ctx.trace,
            cancel_event=self.ctx.cancel_event,
            deadline=self.ctx.deadline,
            contract=contract,
            settings=self.ctx.settings,
            tool_timeout_sec=self.ctx.tool_timeout_sec,
        )
        context = self.agent_context
        started = time.monotonic()
        try:
            content, warning, usage, tool_names, llm_round_ms = _run_sync_with_timeout(
                lambda: _harness.render_workflow_report(
                    objective,
                    contract,
                    context=context,
                    backend=backend,
                    settings=self.ctx.settings,
                    trace=self.ctx.trace,
                    materials=self.harness_materials(),
                ),
                context=context,
                timeout_sec=self.ctx.remaining_sec(),
                role_key="workflow",
            )
            if context["_cancel_event"].is_set():
                raise asyncio.CancelledError(_harness.CANCELLED_MESSAGE)
            schema = contract.get("schema")
            if isinstance(schema, dict) and schema:
                try:
                    parsed = json.loads(str(content or ""))
                except ValueError as exc:
                    raise ValueError(
                        _binding.SCHEMA_OUTPUT_INVALID.format(reason="不是 JSON")
                    ) from exc
                _binding.validate_against_schema(parsed, schema)
        except BaseException as exc:
            self._record_harness(
                status=STATUS_FAILED,
                started=started,
                reason=str(exc) or type(exc).__name__,
                selected_prompt_id=selected_prompt_id,
            )
            raise
        self._record_harness(
            status=STATUS_OK,
            started=started,
            reason=warning or "",
            prompt_payload={
                "usage": dict(usage),
                "tool_calls": len(tool_names),
                "llm_rounds": len(llm_round_ms),
            },
            output_payload={
                "format": contract["format"],
                "chars": len(str(content or "")),
            },
            selected_prompt_id=selected_prompt_id,
        )
        for plan in self.plan.of_type("branch"):
            self.record(
                NodeResult(
                    node_id=plan.node_id,
                    type="branch",
                    stage=STAGE_HARNESS,
                    status=STATUS_OK,
                    duration_ms=round((time.monotonic() - started) * 1000, 3),
                    extra={"selected_prompt_id": selected_prompt_id},
                )
            )
        return HarnessOutcome(
            content=content,
            warning=warning,
            usage=usage,
            tool_names=tool_names,
            llm_round_ms=llm_round_ms,
            analysis_content=context.get("_workflow_analysis_content"),
        )

    def _record_harness(
        self,
        *,
        status: str,
        started: float,
        reason: str,
        prompt_payload: Any = None,
        output_payload: Any = None,
        selected_prompt_id: str | None = None,
    ) -> None:
        """成稿是一次 LLM 运行覆盖全部提示词节点与输出节点；各节点记录同一时长与状态。"""
        duration = round((time.monotonic() - started) * 1000, 3)
        for plan in self.plan.of_type("prompt"):
            skipped = bool(selected_prompt_id and plan.node_id != selected_prompt_id)
            self.record(
                NodeResult(
                    node_id=plan.node_id,
                    type=plan.type,
                    stage=STAGE_HARNESS,
                    status=STATUS_SKIPPED if skipped else status,
                    duration_ms=duration,
                    reason="未选中的分支路径" if skipped else reason,
                    payload=None if skipped else prompt_payload,
                )
            )
        for plan in self.plan.of_type("output"):
            self.record(
                NodeResult(
                    node_id=plan.node_id,
                    type=plan.type,
                    stage=STAGE_HARNESS,
                    status=status,
                    duration_ms=duration,
                    reason=reason,
                    payload=output_payload,
                )
            )

    # ------------------------------------------------------------ 通知阶段

    def notify(
        self,
        *,
        task: dict[str, Any],
        content: str,
        output_path: str | None,
        analysis_content: str | None,
    ) -> str | None:
        specs = self.plan.specs("notify")
        if not specs or not content:
            return None
        outcomes = _notify_node.send_outcomes(
            specs,
            user_id=self.ctx.user_id,
            task=task,
            content=content,
            run_id=self.ctx.run_id,
            analysis_content=analysis_content,
            output_path=output_path,
            as_of=self.material_as_of(),
            material_gaps=self.blocking_data_failures() or None,
        )
        for plan, outcome in zip(self.plan.of_type("notify"), outcomes, strict=True):
            extra: dict[str, Any] = {
                "channel": outcome.channel,
                "source": outcome.source,
            }
            if outcome.share_url:
                extra["share_url"] = outcome.share_url
            self.record(
                NodeResult(
                    node_id=plan.node_id,
                    type="notify",
                    stage=STAGE_NOTIFY,
                    status=outcome.status,
                    duration_ms=outcome.duration_ms,
                    reason=outcome.reason,
                    extra=extra,
                )
            )
        return _notify_node.join_notes(outcomes)


# 旧编排壳留下的两个名字：role_key 给 `_run_sync_with_timeout` 命名线程与分桶度量，
# stage 名写进 automation_run.stage_failed。新材料类型自动派生，不必登记。
MATERIAL_ROLE_KEYS = {"data_factor": "workflow-factor", "data_api": "workflow-data-api"}
MATERIAL_STAGE_NAMES = {"data_factor": "factor", "data_api": "data_api"}


def material_stage_name(node_type: str) -> str:
    return MATERIAL_STAGE_NAMES.get(node_type, node_type)
