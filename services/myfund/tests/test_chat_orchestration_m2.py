"""M2 explicit chat orchestration routing, lifecycle, and fallback tests."""

from __future__ import annotations

import asyncio
import json
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from app.agent_orchestrator import (
    ORCHESTRATED_PLANNER_SYSTEM,
    ORCHESTRATED_REPORT_SYSTEM,
    _assess_child_result,
    _assess_original_request_coverage,
    _chat_acceptance_contract,
    _child_research_prompt,
    _child_result_contract,
    _deterministic_orchestrated_report,
    _forward_public_event,
    _normalize_chat_plan,
    _orchestrated_child_max_iter,
    _report_harness_prompt,
    _single_fast_path_eligible,
    _validate_harness_report,
    run_orchestrated_chat,
)
from app.agent_prompt_templates import DEFAULT_ANALYSIS_TEMPLATE
from app.agent_prompts import resolve_system_prompt
from app.agent_runtime import AgentEvent, AgentResult
from app.asset_registry import get_asset_registry
from app.automation_policy import report_writer_tools_for
from app.chat import ChatIn, _extract_payload_from_log, _run_chat_agent_job
from app.guides_files import guide_report_modules, guide_report_modules_for_request
from app.jobs import JobHandle
from app.orchestration_core import (
    AdaptiveResearchDecision,
    ResearchDepth,
    ResearchMode,
    extract_structured_rule_contract,
)
from app.session_store import SessionStore
from app.validation_contracts import dimension_contracts


def _usage(
    input_tokens: int,
    output_tokens: int,
    *,
    cached_input_tokens: int = 0,
) -> dict[str, int]:
    return {
        "prompt_tokens": input_tokens,
        "completion_tokens": output_tokens,
        "total_tokens": input_tokens + output_tokens,
        "cached_input_tokens": cached_input_tokens,
    }


def _chat_response(content: str) -> dict:
    return {"content": content, "usage": _usage(6, 3)}


def _plan(*tasks: dict) -> str:
    return json.dumps(
        {"schema_version": 1, "tasks": list(tasks), "planning_notes": "互补核验"},
        ensure_ascii=False,
    )


def _task(label: str, objective: str, dimension: str, tools: list[str]) -> dict:
    return {
        "public_label": label,
        "objective": objective,
        "required_dimensions": [dimension],
        "suggested_tools": tools,
    }


def _orchestrated_decision(
    *,
    asset_types: tuple[str, ...],
    required_dimensions: tuple[str, ...],
) -> AdaptiveResearchDecision:
    return AdaptiveResearchDecision(
        effective_mode=ResearchMode.ORCHESTRATED,
        depth=ResearchDepth.FOCUSED,
        asset_research=True,
        asset_types=asset_types,
        score=0,
        reasons=("test_fixture:explicit_orchestration",),
        required_dimensions=required_dimensions,
        initial_child_count=1,
        max_waves=2,
        max_followup_children=1,
        target_count=1,
    )


def _handle(name: str) -> JobHandle:
    root = Path(tempfile.mkdtemp(prefix="chat-orchestration-m2-"))
    log = root / f"{name}.log"
    log.write_text("", encoding="utf-8")
    return JobHandle(job_id=name, log_path=log, status_path=root / "status.json")


class OrchestratedAnalysisGuideTests(unittest.TestCase):
    def test_child_prompt_states_actual_round_budget_and_final_reserve(self):
        prompt = _child_research_prompt("核验价格", {"required_dimensions": ["价格"]}, max_rounds=7)
        self.assertIn("最多 7 轮工具调用", prompt)
        self.assertIn("预留至少 2 轮", prompt)
        self.assertIn("FINAL 正文 + 合法 result.json", prompt)

    def test_child_loop_budget_scales_with_research_depth(self):
        assignment = {"required_dimensions": ["价格", "基本面", "估值", "风险"]}

        self.assertEqual(
            _orchestrated_child_max_iter(
                assignment, {"_research_decision": {"depth": "focused"}}
            ),
            8,
        )
        self.assertEqual(
            _orchestrated_child_max_iter(
                assignment, {"_research_decision": {"depth": "comprehensive"}}
            ),
            10,
        )
        self.assertEqual(
            _orchestrated_child_max_iter(
                assignment,
                {
                    "_research_decision": {"depth": "comprehensive"},
                    "_chat_gate_config": {
                        "orchestration_child_max_rounds": 7
                    },
                },
            ),
            7,
        )

    def test_stock_analysis_plan_carries_guide_and_loads_it_first(self):
        raw = _plan(
            _task(
                "公司质量与估值",
                "核验贵州茅台的公司质量、财务和估值",
                "基本面与估值",
                ["fina_indicator", "stock_daily_basic"],
            )
        )
        plan = _normalize_chat_plan(
            raw,
            SimpleNamespace(child={"input_tokens": 1, "output_tokens": 1}),
            {"skills_guides": True},
            user_prompt="全面分析 600519 贵州茅台",
        )

        task = plan["tasks"][0]
        self.assertEqual(task["packet_type"], "named_research_packet")
        self.assertEqual(task["packet_version"], 1)
        self.assertEqual(task["named_dimensions"], ["基本面与估值"])
        self.assertEqual(task["required_dimensions"], task["named_dimensions"])
        self.assertTrue(task["source_requirements"])
        self.assertTrue(task["require_source_fallback"])
        self.assertIn(
            task["delegation_reason"],
            {"parallelism", "time_overload", "token_overload"},
        )
        self.assertEqual(task["guide_type"], "stock")
        self.assertIn("按 stock 分析框架的维度收集材料", task["objective"])
        self.assertEqual(task["suggested_tools"][0], "load_analysis_guide")
        self.assertIn("load_analysis_guide", task["tool_scope"]["allowed_tools"])
        configured_types = "|".join(get_asset_registry().guide_types)
        self.assertIn(
            f'"guide_type":"{configured_types}|null"',
            ORCHESTRATED_PLANNER_SYSTEM,
        )
        self.assertIn("按 registry 判断对象类型", ORCHESTRATED_PLANNER_SYSTEM)

        with patch(
            "app.agent_prompt_templates.get_agent_prompt_template",
            return_value={"template_body": DEFAULT_ANALYSIS_TEMPLATE},
        ):
            child_prompt = _child_research_prompt("全面分析 600519 贵州茅台", task)
        for section in range(1, 10):
            self.assertIn(f"## {section}.", child_prompt)
        self.assertIn("guide_type=stock", child_prompt)
        self.assertIn('load_analysis_guide({"guide":"stock"})', child_prompt)
        self.assertIn("与点名维度直接相关的部分组织", child_prompt)
        self.assertIn("点名维度：基本面与估值", child_prompt)
        self.assertIn("不得把任务扩成全框架默认取数", child_prompt)

    def test_guide_fallback_uses_the_first_entity_in_a_mixed_prompt(self):
        raw = _plan(
            _task(
                "均线信号",
                "核验用户指定规则的信号与止损位",
                "趋势信号",
                ["stock_daily"],
            )
        )
        plan = _normalize_chat_plan(
            raw,
            SimpleNamespace(child={"input_tokens": 1, "output_tokens": 1}),
            {"skills_guides": True},
            user_prompt="分析恒生电子 600570；关联标的：510300",
        )

        self.assertEqual(plan["tasks"][0]["guide_type"], "stock")

    def test_chat_plan_honors_configured_child_cap_and_budget(self):
        raw = _plan(
            *[
                _task(f"维度 {index}", f"核验维度 {index}", f"维度 {index}", [])
                for index in range(1, 5)
            ]
        )

        plan = _normalize_chat_plan(
            raw,
            SimpleNamespace(child={"input_tokens": 123, "output_tokens": 45}),
            {},
            max_children=4,
            input_budget=600_000,
            output_budget=60_000,
        )

        self.assertEqual(len(plan["tasks"]), 4)
        self.assertEqual(plan["budget"]["input_tokens"], 600_000)
        self.assertEqual(plan["budget"]["output_tokens"], 60_000)
        self.assertTrue(
            all(
                task["budget"] == {"input_tokens": 123, "output_tokens": 45}
                for task in plan["tasks"]
            )
        )

    def test_child_result_cannot_expand_beyond_packet_named_dimensions(self):
        assignment = {
            "packet_type": "named_research_packet",
            "subtask_id": "chat-task-1",
            "objective": "只核验点名估值证据",
            "named_dimensions": ["E 估值分析"],
            "required_dimensions": ["E 估值分析"],
            "source_requirements": ["stock_daily_basic"],
        }
        result = AgentResult(
            answer=json.dumps(
                {
                    "schema_version": 1,
                    "coverage": {
                        "covered_dimensions": ["E 估值分析", "G 资金、筹码与持仓"]
                    },
                    "claims": [
                        {
                            "dimension": "E 估值分析",
                            "kind": "research_finding",
                            "statement": "估值证据已核验。",
                        },
                        {
                            "dimension": "G 资金、筹码与持仓",
                            "kind": "research_finding",
                            "statement": "未点名资金结论不应扩展覆盖。",
                        },
                    ],
                    "summary": "只交付估值简报。",
                    "gaps": [],
                },
                ensure_ascii=False,
            ),
            tool_calls=["stock_daily_basic"],
            finish_reason="stop",
        )

        contract = _child_result_contract(
            assignment, result, status="success", elapsed_ms=10
        )

        self.assertEqual(contract["packet_type"], "named_research_packet")
        self.assertEqual(contract["named_dimensions"], ["E 估值分析"])
        self.assertEqual(contract["coverage"]["required_dimensions"], ["E 估值分析"])
        self.assertEqual(contract["coverage"]["covered_dimensions"], ["E 估值分析"])
        self.assertEqual(
            [item["dimension"] for item in contract["facts"]], ["E 估值分析"]
        )

    def test_child_answers_bind_exact_dimension_ids(self):
        dimensions = dimension_contracts(["均线方向"])
        assignment = {
            "packet_type": "named_research_packet",
            "subtask_id": "chat-task-1",
            "objective": "判断均线方向",
            "required_dimensions": ["均线方向"],
            "dimension_contracts": dimensions,
        }
        result = AgentResult(
            answer=json.dumps(
                {
                    "schema_version": 1,
                    "coverage": {"covered_dimensions": ["均线方向"]},
                    "answers": [
                        {
                            "dimension_id": dimensions[0]["id"],
                            "answer": "MA5 走平",
                            "status": "answered",
                        }
                    ],
                    "claims": [
                        {
                            "dimension": "均线方向",
                            "kind": "research_finding",
                            "statement": "MA5 走平。",
                        }
                    ],
                    "summary": "MA5 走平。",
                    "gaps": [],
                },
                ensure_ascii=False,
            ),
            tool_calls=["stock_daily"],
            finish_reason="stop",
        )

        child = _child_result_contract(
            assignment, result, status="success", elapsed_ms=10
        )

        self.assertEqual(child["answers"][0]["dimension_id"], dimensions[0]["id"])
        self.assertEqual(child["facts"][0]["dimension_id"], dimensions[0]["id"])

    def test_chat_acceptance_contract_separates_core_and_degradable(self):
        contract = _chat_acceptance_contract(
            {
                "_chat_gate_config": {
                    "orchestration_required_coverage_threshold": 0.9,
                    "orchestration_guide_accountability_threshold": 0.8,
                    "orchestration_request_coverage_threshold": 0.75,
                }
            },
            "分析估值",
            ["估值判断"],
            [
                {"key": "stock:E", "label": "E 估值", "required": True},
                {"key": "stock:J", "label": "J 情景", "required": False},
            ],
        )

        self.assertEqual(contract["thresholds"]["required_coverage"], 0.9)
        self.assertEqual(contract["dimensions"]["core"][0]["tier"], "core")
        self.assertEqual(
            contract["dimensions"]["degradable"][0]["tier"], "degradable"
        )

    def test_analysis_guide_rule_is_research_mode_only(self):
        research_prompt = resolve_system_prompt(
            "executor", mode="orchestrated_research"
        )
        automation_prompt = resolve_system_prompt("executor", mode="automation")

        self.assertIn("如提供 guide_type，先实际读取对应 guide", research_prompt)
        self.assertIn("strategy revision 或 asset registry/guide", research_prompt)
        self.assertNotIn("load_analysis_guide", automation_prompt)

    def test_writer_prompt_preserves_available_stock_framework_sections(self):
        gate = {
            "guide_types": ["stock"],
            "coverage": {"required_dimensions": ["基本面与财务", "估值", "资金与风险"]},
            "unresolved_gaps": [],
            "usable_results": [
                {
                    "public_label": "公司质量与交易结构",
                    "objective": "按 stock 分析框架的维度收集材料",
                    "guide_type": "stock",
                    "coverage": {},
                    "facts": [],
                    "material": (
                        "## 基本面与财务\n盈利质量稳定。\n"
                        "## 估值\n估值处于历史中枢附近。\n"
                        "## 资金与风险\n资金分歧加大，需关注需求风险。"
                    ),
                }
            ],
        }

        prompt = (
            ORCHESTRATED_REPORT_SYSTEM
            + "\n"
            + _report_harness_prompt("全面分析 600519 贵州茅台", gate)
        )
        self.assertIn('"guide_types": ["stock"]', prompt)
        self.assertIn("## 基本面与财务", prompt)
        self.assertIn("## 估值", prompt)
        self.assertIn("## 资金与风险", prompt)
        self.assertIn("必须在结论先行后按这些框架维度组织章节", prompt)
        self.assertIn("guide_module_checklist", prompt)
        self.assertIn("gap_handling_decision", prompt)
        self.assertIn("材料缺失时先用只读工具补研", prompt)


class OrchestratedLifecycleTests(unittest.IsolatedAsyncioTestCase):
    def test_rule_request_fast_path_depends_on_feasibility(self):
        prompt = "分析股票 600570，按 ALPHA(13)/BETA(47) 上穿给结论"
        contract = extract_structured_rule_contract(prompt)
        decision = _orchestrated_decision(
            asset_types=("stock",),
            required_dimensions=tuple(contract["dimensions"]),
        )
        feasible = {
            "single": {"feasible": True},
            "decision": {"recommended_strategy": "single"},
        }

        self.assertTrue(
            _single_fast_path_eligible(
                prompt,
                decision.as_dict(),
                feasible,
                source_count=1,
                context={},
            )
        )
        self.assertFalse(
            _single_fast_path_eligible(
                prompt,
                decision.as_dict(),
                {
                    "single": {"feasible": False},
                    "decision": {"recommended_strategy": "delegated"},
                },
                source_count=1,
                context={},
            )
        )

    async def test_low_complexity_single_target_uses_main_agent_without_child(self):
        prompt = "分析股票 600519 的基本面和主要风险"
        decision = _orchestrated_decision(
            asset_types=("stock",),
            required_dimensions=tuple(
                item["label"]
                for item in guide_report_modules_for_request("stock", prompt)
            ),
        )
        self.assertLessEqual(len(decision.required_dimensions), 8)
        calls: list[dict] = []

        async def planner_must_not_run(*_args, **_kwargs):
            raise AssertionError("single fast path must not call planner")

        async def fake_agent(_backend, _prompt, **kwargs):
            calls.append(kwargs)
            sections = [
                "# 600519 估值与风险",
                "600519 当前估值需要结合盈利兑现判断，主要风险是盈利预期下修。",
            ]
            sections.extend(
                f"## {item['title']}\n本模块已由主代理使用只读来源核验并写明时点口径。"
                for item in guide_report_modules("stock")
            )
            return AgentResult(
                answer="\n\n".join(sections),
                usage=_usage(20, 8),
                tool_calls=["load_analysis_guide", "stock_daily_basic"],
                finish_reason="stop",
            )

        context = {
            "_hard_deadline_monotonic": time.monotonic() + 120,
            "_final_deadline_monotonic": time.monotonic() + 150,
            "_research_decision": decision.as_dict(),
            "_orchestration_history_records": [],
        }
        with (
            patch(
                "app.agent_orchestrator.chat_completion",
                side_effect=planner_must_not_run,
            ),
            patch("app.agent_orchestrator.run_agent", side_effect=fake_agent),
        ):
            result = await run_orchestrated_chat(
                "pro", prompt, symbols=["600519"], context=context
            )

        summary = context["_orchestration_summary"]
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0]["role"], "invest")
        self.assertEqual(
            calls[0]["tools_allowlist"],
            [*report_writer_tools_for(), "dispatch_subagent"],
        )
        self.assertEqual(summary["execution_strategy"], "single")
        self.assertEqual(summary["child_total"], 0)
        self.assertEqual(summary["subagent_runs"], [])
        self.assertEqual(summary["planner"]["task_count"], 0)
        self.assertEqual(summary["planner"]["status"], "main_agent_evidence_checklist")
        self.assertTrue(summary["planner"]["evidence_surfaces"])
        self.assertIn(
            result.finish_reason,
            {"main_agent_single_stop", "main_agent_single_partial"},
        )

    async def test_session_267_p0_full_dimensions_dual_gate_and_readonly_writer(self):
        prompt = "分析个股 600570"
        decision = _orchestrated_decision(
            asset_types=("stock",),
            required_dimensions=tuple(
                item["label"] for item in guide_report_modules("stock")
            ),
        )
        dimensions = list(decision.required_dimensions)
        writer_allowlists: list[list[str]] = []
        report = "\n".join(
            [
                "# 恒生电子分析",
                "## 数据基准与分析边界\n截至 2026-09-06，统一使用收盘口径与人民币币种。",
                "## 核心结论\n核心结论是估值与盈利需要结合资金和催化剂观察。",
                "## 公司、治理与资本配置\n公司主营金融科技业务，治理与资本配置需要持续跟踪。",
                "## 行情、技术与交易特征\n" + dimensions[0] + "已有来源材料支持。",
                "## 估值分析\n" + dimensions[2] + "已有来源材料支持。",
                "## 基本面与财务质量\n" + dimensions[1] + "已有来源材料支持。",
                "## 资金、筹码与持仓\n" + dimensions[3] + "已有来源材料支持。",
                "## 公告、消息与催化剂\n最新公告与外部新闻构成催化剂观察材料。",
                "## 公司指引与一致预期\n公司指引和机构一致预期已区分口径。",
                "## 情景推演\n乐观、基准与悲观情景均保留失效条件。",
                "## 后续监测\n后续监测盈利、估值和资金触发条件。",
                "## 数据覆盖与限制\n"
                + dimensions[4]
                + "已说明，数据覆盖与限制已披露。",
            ]
        )

        async def fake_chat(*_args, **_kwargs):
            return _chat_response(
                _plan(
                    {
                        "public_label": "恒生电子完整研究",
                        "objective": "按 stock 分析框架的维度收集 600570 材料",
                        "guide_type": "stock",
                        "required_dimensions": dimensions,
                        "suggested_tools": [
                            "load_analysis_guide",
                            "quote_a_realtime",
                            "stock_daily_basic",
                            "moneyflow",
                            "announcements",
                            "news",
                            "web_search",
                        ],
                    }
                )
            )

        async def fake_agent(_backend, _prompt, **kwargs):
            if kwargs.get("system_extra"):
                writer_allowlists.append(list(kwargs.get("tools_allowlist") or []))
                return AgentResult(
                    answer=report,
                    usage=_usage(20, 10),
                    tool_calls=["load_analysis_guide"],
                    finish_reason="stop",
                )
            claims = [
                {
                    "dimension": dimension,
                    "kind": "research_finding",
                    "statement": f"{dimension}已有来源材料支持。",
                }
                for dimension in dimensions
            ]
            return AgentResult(
                answer=json.dumps(
                    {
                        "schema_version": 1,
                        "coverage": {
                            "required_dimensions": dimensions,
                            "covered_dimensions": dimensions,
                            "missing_dimensions": [],
                            "score": 1.0,
                        },
                        "claims": claims,
                        "gaps": [],
                        "summary": report,
                    },
                    ensure_ascii=False,
                ),
                usage=_usage(15, 8),
                tool_calls=["load_analysis_guide", "quote_a_realtime"],
                finish_reason="stop",
            )

        context = {
            "_hard_deadline_monotonic": time.monotonic() + 20,
            "_final_deadline_monotonic": time.monotonic() + 30,
            "_research_decision": decision.as_dict(),
        }
        with (
            patch("app.agent_orchestrator.chat_completion", side_effect=fake_chat),
            patch("app.agent_orchestrator.run_agent", side_effect=fake_agent),
        ):
            result = await run_orchestrated_chat(
                "pro", prompt, symbols=["600570"], context=context
            )

        summary = context["_orchestration_summary"]
        self.assertEqual(summary["planner"]["task_count"], 1)
        self.assertEqual(summary["child_total"], 1)
        self.assertEqual(summary["execution_strategy"], "delegated")
        self.assertEqual(
            summary["feasibility_estimate"]["decision"]["recommended_strategy"],
            "delegated",
        )
        packet = summary["planner"]["task_packets"][0]
        self.assertEqual(packet["packet_type"], "named_research_packet")
        self.assertEqual(packet["named_dimensions"], dimensions)
        self.assertTrue(packet["source_requirements"])
        self.assertTrue(packet["require_source_fallback"])
        self.assertEqual(
            summary["feasibility_estimate"]["inputs"]["dimension_count"],
            len(dimensions),
        )
        self.assertIn(
            summary["feasibility_estimate"]["history"]["basis"],
            {"rules", "rules+history"},
        )
        self.assertIn("by_stage", summary["usage_breakdown"])
        self.assertGreaterEqual(summary["duration_ms"], 0)
        self.assertEqual(
            summary["gate"]["required_coverage"]["required_dimensions"], dimensions
        )
        self.assertEqual(summary["gate"]["required_coverage"]["score"], 1.0)
        self.assertEqual(summary["gate"]["guide_coverage"]["score"], 1.0)
        self.assertEqual(summary["quality"]["guide_module_coverage"]["score"], 1.0)
        self.assertTrue(summary["gate"]["guide_goal_reached"])
        self.assertTrue(summary["gate"]["goal_reached"])
        self.assertFalse(summary["partial"])
        self.assertIn("## 估值分析", result.answer)
        self.assertIn("## 资金、筹码与持仓", result.answer)
        self.assertIn("## 公告、消息与催化剂", result.answer)
        self.assertEqual(
            writer_allowlists,
            [[*report_writer_tools_for(), "dispatch_subagent"]],
        )
        for forbidden in (
            "memory_save",
            "ask_user",
            "propose_task",
            "ifund_ai_analyze",
        ):
            self.assertNotIn(forbidden, writer_allowlists[0])

    async def test_public_event_keeps_child_run_correlation(self):
        source = AgentEvent(
            kind="tool",
            text="正在核验行情",
            label="行情",
            index=1,
            total=2,
            metadata={
                "run_id": "subrun-1",
                "parent_run_id": "chat-run-1",
                "agent_surface": "chat",
            },
        )
        events: list[AgentEvent] = []

        _forward_public_event(
            source,
            public_label="行情研究",
            events=events,
            on_event=None,
        )

        self.assertEqual(events[0].metadata["run_id"], "subrun-1")
        self.assertEqual(events[0].metadata["parent_run_id"], "chat-run-1")
        self.assertEqual(events[0].index, 1)
        self.assertEqual(events[0].total, 2)

    async def test_full_chain_parallel_budget_cards_and_public_events(self):
        active = 0
        max_active = 0
        child_allowlists: list[list[str]] = []
        child_tool_groups: list[dict[str, bool]] = []
        child_prompts: list[str] = []
        harness_tool_groups: list[dict[str, bool]] = []
        harness_allowlists: list[list[str]] = []
        harness_inputs: list[str] = []

        async def fake_chat(*_args, **_kwargs):
            return _chat_response(
                _plan(
                    _task(
                        "资金变化",
                        "核验 510300 与 159915 近一月资金流",
                        "资金流",
                        ["moneyflow"],
                    ),
                    _task(
                        "规模变化",
                        "核验两只 ETF 近一月份额与规模",
                        "份额规模",
                        ["fund_basic", "fund_nav"],
                    ),
                )
            )

        async def fake_agent(_backend, prompt, **kwargs):
            nonlocal active, max_active
            if kwargs.get("system_extra"):
                harness_inputs.append(kwargs["system_extra"])
                harness_allowlists.append(list(kwargs.get("tools_allowlist") or []))
                harness_tool_groups.append(
                    dict(kwargs["context"]["_automation_config"]["tool_groups"])
                )
                return AgentResult(
                    answer=(
                        "# 对比结论\n510300 资金流净流入 12 亿元；"
                        "159915 份额规模增加 3%，规模为 88 亿元。"
                    ),
                    usage=_usage(10, 5, cached_input_tokens=6),
                    tool_calls=["quote_a_realtime"],
                    finish_reason="stop",
                )
            child_prompts.append(prompt)
            child_allowlists.append(list(kwargs.get("tools_allowlist") or []))
            child_tool_groups.append(
                dict(kwargs["context"]["_automation_config"]["tool_groups"])
            )
            active += 1
            max_active = max(max_active, active)
            await asyncio.sleep(0.02)
            active -= 1
            callback = kwargs.get("on_event")
            if callback:
                callback(
                    AgentEvent(
                        kind="tool",
                        label="child_02 moneyflow",
                        text=(
                            "[证据已落盘] "
                            "path=/tmp/workspace/child_02/evidence.json\n已取数"
                        ),
                    )
                )
            dimension = "资金流" if "资金变化" in prompt else "份额规模"
            statement = (
                "截至 2026-09-03，510300 近一月资金净流入 12 亿元。"
                if dimension == "资金流"
                else "截至 2026-09-03，159915 份额增加 3%，规模为 88 亿元。"
            )
            answer = json.dumps(
                {
                    "schema_version": 1,
                    "coverage": {
                        "covered_dimensions": [dimension],
                        "missing_dimensions": [],
                    },
                    "summary": statement,
                    "claims": [
                        {
                            "dimension": dimension,
                            "kind": "research_finding",
                            "statement": statement,
                        }
                    ],
                    "gaps": [],
                },
                ensure_ascii=False,
            )
            return AgentResult(
                answer=answer,
                usage=_usage(7, 4, cached_input_tokens=5),
                tool_calls=["moneyflow" if "资金变化" in prompt else "fund_basic"],
                finish_reason="stop",
            )

        context = {
            "_hard_deadline_monotonic": time.monotonic() + 10,
            "_automation_config": {
                "tool_groups": {"general_data_web": True, "funds_etf": True}
            },
        }
        with (
            patch("app.agent_orchestrator.chat_completion", side_effect=fake_chat),
            patch("app.agent_orchestrator.run_agent", side_effect=fake_agent),
            patch(
                "app.agent_prompt_templates.get_agent_prompt_template",
                return_value={"template_body": DEFAULT_ANALYSIS_TEMPLATE},
            ),
            patch(
                "app.agent_orchestrator.evaluate_report_quality_safely",
                return_value={"quality_score": 91, "advisory_only": True},
            ),
        ):
            result = await run_orchestrated_chat(
                "pro",
                "对比 510300 与 159915 近一月资金流与规模变化",
                symbols=["510300", "159915"],
                context=context,
            )

        self.assertGreaterEqual(max_active, 2)
        self.assertEqual(len(child_allowlists), 2)
        self.assertEqual(len(child_prompts), 2)
        self.assertTrue(all("## 9. 确认与回执" in item for item in child_prompts))
        self.assertTrue(all("不可覆盖的运行契约" in item for item in child_prompts))
        for allowlist in child_allowlists:
            self.assertTrue(
                {"data_index_search", "fin_data_catalog", "fin_data_query"}.issubset(
                    allowlist
                )
            )
            self.assertLessEqual(len(allowlist), 10)
        self.assertEqual(len(harness_inputs), 1)
        self.assertEqual(
            harness_allowlists,
            [
                report_writer_tools_for(
                    context["_automation_config"]["tool_groups"]
                )
                + ["dispatch_subagent"]
            ],
        )
        self.assertIn("load_analysis_guide", harness_allowlists[0])
        self.assertIn("web_search", harness_allowlists[0])
        self.assertNotIn("memory_save", harness_allowlists[0])
        self.assertIn("12 亿元", harness_inputs[0])
        self.assertIn("88 亿元", harness_inputs[0])
        self.assertEqual(len(child_tool_groups), 2)
        self.assertEqual(child_tool_groups, [harness_tool_groups[0]] * 2)
        self.assertTrue(child_tool_groups[0]["general_data_web"])
        self.assertTrue(child_tool_groups[0]["funds_etf"])

        payloads = [event.as_dict() for event in result.events]
        todos = [item for item in payloads if item["kind"] == "todo"]
        self.assertEqual(len(todos), 1)
        self.assertEqual(todos[0]["items"], ["规划", "并行研究", "核验", "成稿"])
        self.assertEqual(
            [item["index"] for item in payloads if item["kind"] == "todo_step"],
            [1, 2, 3, 4],
        )
        self.assertEqual(
            len([item for item in payloads if item["kind"] == "todo_clear"]), 1
        )
        started_cards = [item for item in payloads if item["kind"] == "child_started"]
        cards = [item for item in payloads if item["kind"] == "child_complete"]
        self.assertEqual(len(started_cards), 2)
        self.assertEqual(len(cards), 2)
        self.assertLess(
            next(
                index
                for index, item in enumerate(payloads)
                if item["kind"] == "todo_step" and item["index"] == 2
            ),
            min(
                index
                for index, item in enumerate(payloads)
                if item["kind"] == "child_started"
            ),
        )
        started_by_key = {item["card_key"]: item for item in started_cards}
        self.assertTrue(
            all(item["card_type"] == "research_child_result" for item in cards)
        )
        self.assertTrue(
            all(item["card_type"] == "research_child_result" for item in started_cards)
        )
        self.assertTrue(all(item["status"] == "running" for item in started_cards))
        self.assertTrue(all(item["duration_ms"] == 0 for item in started_cards))
        self.assertTrue(all(item["tool_calls"] == [] for item in started_cards))
        self.assertTrue(all(item["token_usage"] == {} for item in started_cards))
        self.assertTrue(all(item["start_ts"] > 0 for item in started_cards))
        self.assertTrue(all(item["status"] == "success" for item in cards))
        self.assertTrue(all(1 <= len(item["key_findings"]) <= 5 for item in cards))
        for complete in cards:
            started_card = started_by_key[complete["card_key"]]
            self.assertEqual(complete["child_label"], started_card["child_label"])
            self.assertLess(payloads.index(started_card), payloads.index(complete))
        serialized = json.dumps(payloads, ensure_ascii=False).lower()
        for forbidden in ("child_02", "workspace", "evidence_path", "derived/"):
            self.assertNotIn(forbidden, serialized)

        summary = context["_orchestration_summary"]
        self.assertEqual(summary["effective_mode"], "orchestrated")
        self.assertEqual(summary["child_total"], 2)
        self.assertEqual(summary["child_running"], 0)
        self.assertEqual(summary["running_children"], [])
        self.assertEqual(summary["child_terminal_counts"]["success"], 2)
        self.assertEqual(len(summary["subagent_runs"]), 2)
        self.assertTrue(
            all(item["status"] == "completed" for item in summary["subagent_runs"])
        )
        self.assertTrue(
            all(
                item["target"]["role"] == "executor"
                for item in summary["subagent_runs"]
            )
        )
        self.assertFalse(summary["partial"])
        self.assertTrue(summary["gate"]["pass"])
        self.assertEqual(summary["finalization_method"], "harness")
        self.assertEqual(summary["usage"]["input_tokens"], 30)
        self.assertEqual(summary["usage"]["output_tokens"], 16)
        self.assertEqual(summary["usage"]["cached_input_tokens"], 16)
        self.assertEqual(summary["usage"]["calls"], 4)
        self.assertEqual(summary["budget"]["limit"]["input_tokens"], 512_000)
        self.assertEqual(summary["budget"]["limit"]["output_tokens"], 48_000)
        self.assertEqual(summary["budget"]["cache_discount_percent"], 100)
        self.assertEqual(summary["budget"]["accounting_basis"], "raw_provider_tokens")
        self.assertEqual(
            summary["budget"]["actual"]["input_tokens"],
            summary["usage"]["input_tokens"],
        )
        self.assertFalse(summary["budget"]["overrun"])
        self.assertEqual(summary["budget"]["reserved"]["input_tokens"], 0)
        self.assertEqual(summary["budget"]["reserved"]["output_tokens"], 0)
        self.assertIn("对比结论", result.answer)
        self.assertTrue(summary["quality"]["coverage_alignment"]["consistent"])
        self.assertEqual(summary["quality"]["report_dimension_coverage"]["score"], 1.0)

    async def test_planner_failure_falls_back_to_single_when_wall_clock_allows(self):
        calls: list[str] = []

        async def planner_down(*_args, **_kwargs):
            raise RuntimeError("planner unavailable")

        async def fake_agent(_backend, _prompt, **kwargs):
            calls.append(kwargs.get("role"))
            return AgentResult(
                answer="单代理可读答案",
                usage=_usage(5, 2),
                tool_calls=["quote_a_realtime"],
                finish_reason="stop",
            )

        context = {"_hard_deadline_monotonic": time.monotonic() + 100}
        with (
            patch("app.agent_orchestrator.chat_completion", side_effect=planner_down),
            patch("app.agent_orchestrator.run_agent", side_effect=fake_agent),
        ):
            result = await run_orchestrated_chat("flash", "查 510300", context=context)

        self.assertEqual(result.answer, "单代理可读答案")
        self.assertEqual(calls, ["invest"])
        summary = context["_orchestration_summary"]
        self.assertEqual(summary["effective_mode"], "single")
        self.assertEqual(summary["planner"]["status"], "fallback_single")
        self.assertEqual(summary["child_total"], 0)
        self.assertFalse(summary["partial"])
        self.assertTrue(any(event.kind == "todo_clear" for event in result.events))
        self.assertFalse(any(event.kind == "child_complete" for event in result.events))

    async def test_asset_goal_planner_fallback_is_explicitly_partial(self):
        async def planner_down(*_args, **_kwargs):
            raise RuntimeError("planner unavailable")

        async def fake_agent(*_args, **_kwargs):
            return AgentResult(answer="只能给出单代理初步判断", finish_reason="stop")

        context = {
            "_hard_deadline_monotonic": time.monotonic() + 100,
            "_research_decision": {
                "asset_research": True,
                "depth": "focused",
                "required_dimensions": ["估值水平", "主要风险"],
            },
        }
        with (
            patch("app.agent_orchestrator.chat_completion", side_effect=planner_down),
            patch("app.agent_orchestrator.run_agent", side_effect=fake_agent),
        ):
            result = await run_orchestrated_chat(
                "flash", "分析 600519 的估值和主要风险", context=context
            )

        self.assertEqual(result.finish_reason, "planner_fallback_partial")
        self.assertTrue(context["_orchestration_summary"]["partial"])

    async def test_asset_report_missing_goal_triggers_one_bounded_repair(self):
        dimensions = [
            "估值水平、比较基准与隐含预期",
            "主要风险、结论失效条件与可执行观察点",
        ]
        writer_prompts: list[str] = []

        async def fake_chat(*_args, **_kwargs):
            return _chat_response(
                _plan(
                    {
                        "public_label": "估值与风险",
                        "objective": "核验估值、风险和失效条件",
                        "required_dimensions": dimensions,
                        "suggested_tools": ["stock_daily_basic"],
                    }
                )
            )

        async def fake_agent(_backend, _prompt, **kwargs):
            if kwargs.get("system_extra"):
                writer_prompts.append(kwargs["system_extra"])
                if len(writer_prompts) == 1:
                    return AgentResult(
                        answer=(
                            "# 估值水平、比较基准与隐含预期\n"
                            "当前估值判断处于同业中枢附近。"
                        ),
                        usage=_usage(8, 3),
                        finish_reason="stop",
                    )
                return AgentResult(
                    answer=(
                        "# 个股分析\n"
                        "## 数据基准与分析边界\n截至最新报告日，口径统一。\n"
                        "## 核心结论\n当前估值判断处于同业中枢附近。\n"
                        "## 公司、治理与资本配置\n主营业务、治理和资本配置稳定。\n"
                        "## 行情、技术与交易特征\n价格趋势与成交特征中性。\n"
                        "## 估值分析\n估值水平、比较基准与隐含预期处于同业中枢附近。\n"
                        "## 基本面与财务质量\n盈利与现金流质量需要持续核验。\n"
                        "## 资金、筹码与持仓\n资金和筹码存在分歧。\n"
                        "## 公告、消息与催化剂\n公告催化剂尚未形成一致方向。\n"
                        "## 公司指引与一致预期\n公司指引与机构一致预期中性。\n"
                        "## 情景推演\n基准、乐观与悲观情景取决于盈利变化。\n"
                        "## 后续监测\n跟踪盈利触发条件。\n"
                        "## 数据覆盖与限制\n主要风险、结论失效条件与可执行观察点："
                        "盈利下修是主要风险；若利润增速持续转弱，结论失效。"
                    ),
                    usage=_usage(9, 4),
                    finish_reason="stop",
                )
            return AgentResult(
                answer=json.dumps(
                    {
                        "schema_version": 1,
                        "coverage": {
                            "covered_dimensions": dimensions,
                            "missing_dimensions": [],
                        },
                        "summary": "估值中性，盈利下修是主要风险。",
                        "claims": [
                            {
                                "dimension": dimensions[0],
                                "kind": "research_finding",
                                "statement": "估值处于同业中枢附近。",
                            },
                            {
                                "dimension": dimensions[1],
                                "kind": "research_finding",
                                "statement": "盈利下修会使当前判断失效。",
                            },
                        ],
                        "gaps": [],
                    },
                    ensure_ascii=False,
                ),
                usage=_usage(6, 3),
                tool_calls=["stock_daily_basic"],
                finish_reason="stop",
            )

        context = {
            "_hard_deadline_monotonic": time.monotonic() + 20,
            "_final_deadline_monotonic": time.monotonic() + 30,
            "_research_decision": {
                "asset_research": True,
                "depth": "focused",
                "required_dimensions": dimensions,
                "initial_child_count": 1,
                "max_waves": 1,
                "max_followup_children": 0,
            },
        }
        with (
            patch("app.agent_orchestrator.chat_completion", side_effect=fake_chat),
            patch("app.agent_orchestrator.run_agent", side_effect=fake_agent),
        ):
            result = await run_orchestrated_chat(
                "pro", "分析 600519 的估值和主要风险", context=context
            )

        summary = context["_orchestration_summary"]
        self.assertEqual(len(writer_prompts), 2)
        self.assertIn("终稿质量修订要求", writer_prompts[1])
        self.assertEqual(summary["report_harness"]["max_attempts"], 2)
        self.assertEqual(len(summary["report_harness"]["attempts"]), 2)
        self.assertEqual(
            [
                item["action"]
                for item in summary["gap_handling"]["self_check_decisions"]
            ],
            ["self_supplement", "complete"],
        )
        self.assertEqual(summary["gap_handling"]["self_check_attempts"], 1)
        self.assertLessEqual(
            summary["gap_handling"]["self_check_attempts"],
            summary["gap_handling"]["self_check_max_attempts"],
        )
        self.assertTrue(summary["gate"]["evidence_goal_reached"])
        self.assertTrue(summary["gate"]["report_goal_reached"])
        self.assertTrue(summary["gate"]["core_goal_reached"])
        self.assertTrue(summary["gate"]["degraded"])
        self.assertFalse(summary["gate"]["goal_reached"])
        self.assertTrue(summary["partial"])
        self.assertEqual(result.finish_reason, "orchestrated_partial")

    async def test_one_child_hard_timeout_triggers_targeted_followup_research(self):
        async def fake_chat(*_args, **_kwargs):
            return _chat_response(
                _plan(
                    _task("快速核验", "快速取得资金数据", "资金流", ["moneyflow"]),
                    _task("慢速核验", "慢速取得规模数据", "份额规模", ["fund_basic"]),
                )
            )

        async def fake_agent(_backend, prompt, **kwargs):
            if kwargs.get("system_extra"):
                return AgentResult(
                    answer=(
                        "# 部分结论\n资金流已确认净流入 2 亿元；"
                        "份额规模数据超时，暂不下结论。"
                    ),
                    usage=_usage(8, 3),
                    finish_reason="stop",
                )
            if "慢速核验" in prompt:
                await asyncio.sleep(0.2)
            dimension = "份额规模" if "份额规模" in prompt else "资金流"
            statement = (
                "截至 2026-09-03，份额规模增加 3%。"
                if dimension == "份额规模"
                else "截至 2026-09-03，资金净流入 2 亿元。"
            )
            return AgentResult(
                answer=json.dumps(
                    {
                        "schema_version": 1,
                        "coverage": {
                            "covered_dimensions": [dimension],
                            "missing_dimensions": [],
                        },
                        "summary": statement,
                        "claims": [
                            {
                                "dimension": dimension,
                                "kind": "research_finding",
                                "statement": statement,
                            }
                        ],
                        "gaps": [],
                    },
                    ensure_ascii=False,
                ),
                usage=_usage(4, 2),
                tool_calls=["moneyflow"],
                finish_reason="stop",
            )

        context = {
            "_hard_deadline_monotonic": time.monotonic() + 20,
            "_orchestration_child_soft_timeout_sec": 0.01,
            "_orchestration_child_hard_timeout_sec": 0.03,
        }
        with (
            patch("app.agent_orchestrator.chat_completion", side_effect=fake_chat),
            patch("app.agent_orchestrator.run_agent", side_effect=fake_agent),
            patch(
                "app.agent_orchestrator.evaluate_report_quality_safely",
                return_value={"quality_score": 70, "advisory_only": True},
            ),
        ):
            result = await run_orchestrated_chat("pro", "对比两只 ETF", context=context)

        summary = context["_orchestration_summary"]
        self.assertEqual(summary["child_terminal_counts"]["success"], 2)
        self.assertEqual(summary["child_terminal_counts"]["timeout"], 1)
        self.assertFalse(summary["partial"])
        self.assertEqual(summary["finalization_method"], "harness")
        self.assertEqual(len(summary["rounds"]), 2)
        self.assertFalse(summary["rounds"][0]["goal_reached"])
        self.assertTrue(summary["rounds"][1]["goal_reached"])
        self.assertEqual(summary["rounds"][1]["unresolved_gap_count"], 0)
        self.assertEqual(
            summary["gap_handling"]["decisions"][0]["action"], "followup_child"
        )
        self.assertLessEqual(
            summary["gap_handling"]["followup_attempts"],
            summary["gap_handling"]["max_followup_attempts"],
        )
        self.assertEqual(summary["gap_handling"]["terminal_action"], "complete")
        self.assertIn("部分结论", result.answer)
        cards = [
            event.as_dict() for event in result.events if event.kind == "child_complete"
        ]
        self.assertEqual(
            [card["status"] for card in cards].count("success"),
            2,
        )
        self.assertIn("timeout", {card["status"] for card in cards})

    async def test_main_agent_self_supplements_named_gap_without_followup_child(self):
        dimensions = ["点名指标甲", "点名指标乙"]

        async def fake_chat(*_args, **_kwargs):
            return _chat_response(
                _plan(
                    _task(
                        "点名指标核验",
                        "核验两个点名指标",
                        "点名指标甲",
                        ["stock_daily_basic"],
                    )
                    | {"required_dimensions": dimensions}
                )
            )

        async def fake_agent(_backend, _prompt, **kwargs):
            if kwargs.get("system_extra"):
                self.assertIn('"action": "self_supplement"', kwargs["system_extra"])
                return AgentResult(
                    answer=(
                        "# 核验结论\n"
                        "## 点名指标甲\n主代理确认指标甲保持稳定。\n"
                        "## 点名指标乙\n主代理补充核验后确认指标乙风险可控。"
                    ),
                    usage=_usage(8, 4),
                    tool_calls=["stock_daily_basic"],
                    finish_reason="stop",
                )
            return AgentResult(
                answer=json.dumps(
                    {
                        "schema_version": 1,
                        "coverage": {"covered_dimensions": ["点名指标甲"]},
                        "claims": [
                            {
                                "dimension": "点名指标甲",
                                "kind": "research_finding",
                                "statement": "指标甲的现有证据显示状态稳定。",
                            }
                        ],
                        "summary": "已核验点名指标甲。",
                        "gaps": [
                            {
                                "dimension": "点名指标乙",
                                "description": "尚待补充核验",
                            }
                        ],
                    },
                    ensure_ascii=False,
                ),
                usage=_usage(4, 2),
                tool_calls=["stock_daily_basic"],
                finish_reason="stop",
            )

        context = {
            "_hard_deadline_monotonic": time.monotonic() + 20,
            "_research_decision": {
                "asset_research": False,
                "required_dimensions": dimensions,
                "initial_child_count": 1,
                "max_waves": 2,
                "max_followup_children": 1,
            },
        }
        with (
            patch("app.agent_orchestrator.chat_completion", side_effect=fake_chat),
            patch("app.agent_orchestrator.run_agent", side_effect=fake_agent),
            patch(
                "app.agent_orchestrator.evaluate_report_quality_safely",
                return_value={"quality_score": 90, "advisory_only": True},
            ),
        ):
            result = await run_orchestrated_chat(
                "pro", "核验点名指标甲与点名指标乙", context=context
            )

        summary = context["_orchestration_summary"]
        self.assertEqual(summary["child_total"], 1)
        self.assertEqual(len(summary["rounds"]), 1)
        self.assertEqual(summary["gap_handling"]["followup_attempts"], 0)
        self.assertEqual(summary["gap_handling"]["terminal_action"], "self_supplement")
        self.assertTrue(summary["gap_handling"]["main_supplemented"])
        self.assertEqual(
            summary["gap_handling"]["supplement_tools"], ["stock_daily_basic"]
        )
        self.assertTrue(summary["gate"]["evidence_goal_reached"])
        self.assertTrue(summary["gate"]["goal_reached"])
        self.assertFalse(summary["partial"])
        self.assertIn("点名指标乙", result.answer)

    async def test_fast_child_failure_still_emits_paired_events(self):
        async def fake_chat(*_args, **_kwargs):
            return _chat_response(
                _plan(_task("快速失败", "核验不可用数据源", "资金流", ["moneyflow"]))
            )

        async def fake_agent(*_args, **_kwargs):
            raise RuntimeError("upstream unavailable")

        context = {"_hard_deadline_monotonic": time.monotonic() + 10}
        with (
            patch("app.agent_orchestrator.chat_completion", side_effect=fake_chat),
            patch("app.agent_orchestrator.run_agent", side_effect=fake_agent),
        ):
            result = await run_orchestrated_chat(
                "pro", "核验快速失败路径", context=context
            )

        child_events = [
            event.as_dict()
            for event in result.events
            if event.kind in {"child_started", "child_complete"}
        ]
        self.assertEqual(
            [event["kind"] for event in child_events],
            ["child_started", "child_complete"],
        )
        self.assertEqual(child_events[0]["card_key"], child_events[1]["card_key"])
        self.assertEqual(child_events[0]["child_label"], child_events[1]["child_label"])
        self.assertEqual(child_events[0]["status"], "running")
        self.assertEqual(child_events[1]["status"], "partial")

    async def test_harness_failure_uses_deterministic_summary(self):
        async def fake_chat(*_args, **_kwargs):
            return _chat_response(
                _plan(_task("资金核验", "核验资金变化", "资金流", ["moneyflow"]))
            )

        async def fake_agent(_backend, _prompt, **kwargs):
            if kwargs.get("system_extra"):
                raise RuntimeError("harness failed")
            return AgentResult(
                answer="截至 2026-09-03，净流入 2 亿元。",
                usage=_usage(4, 2),
                tool_calls=["moneyflow"],
                finish_reason="stop",
            )

        context = {"_hard_deadline_monotonic": time.monotonic() + 10}
        with (
            patch("app.agent_orchestrator.chat_completion", side_effect=fake_chat),
            patch("app.agent_orchestrator.run_agent", side_effect=fake_agent),
            patch(
                "app.agent_orchestrator.evaluate_report_quality_safely",
                return_value={"quality_score": 60, "advisory_only": True},
            ),
        ):
            result = await run_orchestrated_chat("pro", "核验资金变化", context=context)

        self.assertIn("初步研究结论", result.answer)
        self.assertIn("净流入 2 亿元", result.answer)
        self.assertNotIn("child_", result.answer.lower())
        self.assertEqual(
            context["_orchestration_summary"]["finalization_method"],
            "deterministic",
        )
        self.assertTrue(context["_orchestration_summary"]["partial"])
        self.assertEqual(
            context["_orchestration_summary"]["gap_handling"]["terminal_action"],
            "disclose_gap",
        )

    async def test_invalid_harness_summary_is_rewritten_from_accepted_material(self):
        async def fake_chat(*_args, **_kwargs):
            return _chat_response(
                _plan(
                    _task(
                        "规模对比",
                        "核验两只 ETF 规模变化",
                        "510300与159915规模变化",
                        ["fund_nav"],
                    )
                )
            )

        async def fake_agent(_backend, _prompt, **kwargs):
            if kwargs.get("system_extra"):
                return AgentResult(
                    answer=(
                        "## 本次请求目标\n对比两只 ETF。\n\n"
                        "## 未能回答的原因\n"
                        "模型连续返回过程文本或无效响应。"
                    ),
                    usage=_usage(30, 8, cached_input_tokens=20),
                    finish_reason="protocol_partial",
                )
            return AgentResult(
                answer=(
                    "510300与159915规模变化：510300 资产净值从 908.6 亿元"
                    "降至 875.1 亿元（-3.7%）；159915 净值回撤 11.4%。"
                ),
                usage=_usage(10, 4),
                tool_calls=["fund_nav"],
                finish_reason="stop",
            )

        context = {"_hard_deadline_monotonic": time.monotonic() + 10}
        with (
            patch("app.agent_orchestrator.chat_completion", side_effect=fake_chat),
            patch("app.agent_orchestrator.run_agent", side_effect=fake_agent),
        ):
            result = await run_orchestrated_chat(
                "pro", "对比 510300 与 159915 规模变化", context=context
            )

        summary = context["_orchestration_summary"]
        self.assertEqual(summary["finalization_method"], "deterministic")
        self.assertTrue(summary["partial"])
        self.assertIn("未正常收束", summary["harness_error"])
        self.assertIn("908.6 亿元", result.answer)
        self.assertIn("875.1 亿元", result.answer)
        self.assertNotIn("未能回答的原因", result.answer)
        self.assertNotIn("模型连续返回过程文本", result.answer)

    async def test_substantive_harness_without_mechanical_key_numbers_is_published(
        self,
    ):
        async def fake_chat(*_args, **_kwargs):
            return _chat_response(
                _plan(
                    _task(
                        "规模对比",
                        "核验两只 ETF 规模变化",
                        "510300与159915规模变化",
                        ["fund_nav"],
                    )
                )
            )

        async def fake_agent(_backend, _prompt, **kwargs):
            if kwargs.get("system_extra"):
                return AgentResult(
                    answer="# 510300与159915规模变化\n两只 ETF 的规模变化方向不同。",
                    usage=_usage(8, 3),
                    finish_reason="stop",
                )
            return AgentResult(
                answer=(
                    "510300与159915规模变化：510300 规模 908.6 亿元，"
                    "159915 规模 875.1 亿元。"
                ),
                usage=_usage(6, 2),
                tool_calls=["fund_nav"],
                finish_reason="stop",
            )

        context = {"_hard_deadline_monotonic": time.monotonic() + 10}
        with (
            patch("app.agent_orchestrator.chat_completion", side_effect=fake_chat),
            patch("app.agent_orchestrator.run_agent", side_effect=fake_agent),
        ):
            result = await run_orchestrated_chat(
                "pro", "对比 510300 与 159915 规模变化", context=context
            )

        summary = context["_orchestration_summary"]
        self.assertEqual(summary["finalization_method"], "harness")
        self.assertNotIn("harness_error", summary)
        self.assertIn("规模变化方向不同", result.answer)
        self.assertNotIn("908.6 亿元", result.answer)

    async def test_no_data_switches_source_then_feeds_labelled_inference_to_writer(
        self,
    ):
        child_calls: list[dict] = []
        harness_prompts: list[str] = []

        async def fake_chat(*_args, **_kwargs):
            return _chat_response(
                _plan(
                    _task(
                        "就业数据方向",
                        "核对过去 ADP 与非农相悖的次数、日期和节奏",
                        "相悖次数与节奏",
                        ["fin_data_query"],
                    )
                )
            )

        inference = {
            "schema_version": 1,
            "summary": (
                "内部查询返回 0 条，公开检索也未取得可逐条引用的完整序列；"
                "方向性公开样本仍显示两者经常相悖。"
            ),
            "claims": [
                {
                    "kind": "inference",
                    "statement": (
                        "公开知识推断，非本会话核验：方向性样本为 11/20 次相悖，"
                        "平均约 1.8-2 个月出现一次，正式引用前需复核。"
                    ),
                    "reasoning_chain": [
                        "先查内部历史序列，结果为空",
                        "再用公开检索换源，仍缺逐期一致预期",
                        "采用有明确边界的公开方向性样本回答频率与节奏",
                    ],
                    "confidence": "medium",
                    "as_of": "方向性样本截至 2024-08",
                    "would_change_if": "取得 ADP、BLS 与逐期一致预期的官方回溯表",
                }
            ],
            "gaps": ["2025 年以来逐期发布日期与预期差仍待官方回溯"],
        }

        async def fake_agent(_backend, prompt, **kwargs):
            if kwargs.get("system_extra"):
                harness_prompts.append(kwargs["system_extra"])
                return AgentResult(
                    answer=(
                        "# 核心结论\n\n方向性公开样本显示 20 个周期中约 11 次相悖，"
                        "平均约 1.8-2 个月一次；该统计非本会话逐条核验。\n\n"
                        "## 判读与节奏\n\n相悖呈聚集分布，不能机械外推下一次。"
                    ),
                    usage=_usage(8, 4),
                    finish_reason="stop",
                )
            child_calls.append({"prompt": prompt, **kwargs})
            return AgentResult(
                answer=json.dumps(inference, ensure_ascii=False),
                usage=_usage(6, 3),
                tool_calls=["fin_data_query", "web_search", "web_fetch"],
                finish_reason="stop",
            )

        context = {"_hard_deadline_monotonic": time.monotonic() + 10}
        with (
            patch("app.agent_orchestrator.chat_completion", side_effect=fake_chat),
            patch("app.agent_orchestrator.run_agent", side_effect=fake_agent),
        ):
            result = await run_orchestrated_chat(
                "pro", "分析过去 ADP 与非农相悖的次数、日期和节奏", context=context
            )

        self.assertEqual(len(child_calls), 1)
        child = child_calls[0]
        self.assertEqual(child["mode"], "orchestrated_research")
        self.assertTrue({"web_search", "web_fetch"}.issubset(child["tools_allowlist"]))
        self.assertIn("reasoning_chain", child["prompt"])
        resolved = resolve_system_prompt("executor", mode=child["mode"])
        self.assertIn("动态目录寻找可支撑同一问题的替代证据", resolved)
        self.assertIn("清楚区分事实与推断", resolved)
        self.assertEqual(len(harness_prompts), 1)
        writer_input = harness_prompts[0]
        self.assertIn('"kind": "inference"', writer_input)
        self.assertIn('"reasoning_chain"', writer_input)
        self.assertIn('"would_change_if"', writer_input)
        self.assertLess(
            writer_input.index('"answer_first_claims"'),
            writer_input.index('"known_data_limits_for_one_clause_only"'),
        )
        self.assertTrue(result.answer.startswith("# 核心结论"))
        self.assertIn("11 次相悖", result.answer)
        self.assertNotIn("数据可得性声明", result.answer)
        summary = context["_orchestration_summary"]
        self.assertEqual(summary["child_terminal_counts"]["partial"], 1)
        self.assertTrue(summary["gate"]["usable"])

    async def test_watchlist_fund_plan_uses_registry_and_request_dimensions(self):
        child_calls: list[tuple[str, list[str]]] = []
        question = (
            "帮我复盘一次自选基金持仓风险：集中度有没有变化、持仓两两之间的相关性"
            "有没有升高、有没有出现新的隐性重复暴露、以及哪些持仓需要调整。"
        )
        decision = _orchestrated_decision(
            asset_types=("portfolio", "fund"),
            required_dimensions=(
                "3.1 核心摘要与产品信息",
                "3.2 费用与流动性",
                "3.3 业绩与风险",
                "3.4 组合与风格",
                "3.5 持有人、容量与流动性风险",
                "3.6 基金经理与管理人",
                "集中度变化",
                "持仓两两之间的相关性升高",
                "出现新的隐性重复暴露",
                "持仓调整",
            ),
        )
        dimensions = list(decision.required_dimensions)

        async def fake_chat(*_args, **_kwargs):
            return _chat_response(
                _plan(
                    {
                        "public_label": "用户点名关注面",
                        "objective": "先取完整自选基金清单，再核验用户明确提出的关注面",
                        "required_dimensions": dimensions,
                        "source_requirements": ["watchlist_funds", "ifund_nav"],
                        "suggested_tools": ["watchlist_funds", "ifund_nav"],
                        "guide_type": "fund",
                    }
                )
            )

        async def fake_agent(_backend, prompt, **kwargs):
            if kwargs.get("system_extra"):
                return AgentResult(
                    answer=(
                        "# 结论\n自选基金的集中度和相关性风险均有上升，"
                        "应优先处理底层持仓完全重叠的基金。"
                    ),
                    usage=_usage(8, 4),
                    finish_reason="stop",
                )
            allowlist = list(kwargs.get("tools_allowlist") or [])
            child_calls.append((prompt, allowlist))
            return AgentResult(
                answer=(
                    "截至 2026-09-04，完整自选基金清单已核对；"
                    "科技主题集中度为 62.2%，重复暴露风险上升。"
                ),
                usage=_usage(6, 3),
                tool_calls=["watchlist_funds", "ifund_holdings"],
                finish_reason="stop",
            )

        context = {
            "_hard_deadline_monotonic": time.monotonic() + 10,
            "_research_decision": decision.as_dict(),
        }
        with (
            patch("app.agent_orchestrator.chat_completion", side_effect=fake_chat),
            patch("app.agent_orchestrator.run_agent", side_effect=fake_agent),
        ):
            await run_orchestrated_chat(
                "pro",
                question,
                symbols=["600519", "00700", "AAPL", "510300"],
                context=context,
            )

        self.assertEqual(len(child_calls), 1)
        self.assertTrue(all("完整自选基金清单" in prompt for prompt, _ in child_calls))
        self.assertTrue(all("watchlist_funds" in tools for _, tools in child_calls))
        self.assertIn("ifund_nav", child_calls[0][1])
        self.assertNotIn("ifund_holdings", child_calls[0][1])
        for dimension in dimensions:
            self.assertIn(dimension, child_calls[0][0])
        packet_coverage = context["_orchestration_summary"]["planner"][
            "packet_coverage"
        ]
        self.assertTrue(packet_coverage["complete"])
        self.assertEqual(packet_coverage["assigned_dimensions"], dimensions)


class ReportPublicationTests(unittest.IsolatedAsyncioTestCase):
    @staticmethod
    def _gate() -> dict:
        return {
            "coverage": {
                "required_dimensions": [
                    "集中度变化",
                    "两两相关性趋势",
                    "隐性重复暴露识别",
                    "持仓调整优先级",
                ],
                "covered_dimensions": ["集中度变化"],
                "missing_dimensions": [
                    "两两相关性趋势",
                    "隐性重复暴露识别",
                    "持仓调整优先级",
                ],
            },
            "unresolved_gaps": [
                {
                    "dimension": "两两相关性趋势",
                    "description": "历史净值序列尚不完整",
                }
            ],
            "usable_results": [],
        }

    def test_substantive_report_passes_without_dimension_phrases(self):
        report = (
            "# 组合复盘\n\n当前组合的真实风险集中在科技与黄金两组资产。"
            "科创类基金底层持仓高度重叠，因此名义分散没有带来风险分散；"
            "建议先合并跟踪同一指数的产品，再根据净值序列复核其他组合。"
        )
        self.assertIsNone(_validate_harness_report(report, self._gate()))

    def test_process_summary_with_recommendation_is_still_rejected(self):
        report = (
            "## 本次请求目标\n分析 ADP 与非农相悖节奏。\n\n"
            "## 执行情况\n工具调用 13 次。\n\n"
            "## 未能回答的原因\n上游调用超时。\n\n"
            "## 已确认的有限结论\n当前有风险，建议稍后重试。"
        )
        error = _validate_harness_report(
            report, self._gate(), finish_reason="orchestrated_partial"
        )
        self.assertIn("仅返回过程文本", error)

    def test_execution_statistics_are_not_substantive_child_findings(self):
        answer = json.dumps(
            {
                "schema_version": 1,
                "coverage": {
                    "covered_dimensions": ["均线信号"],
                    "missing_dimensions": [],
                },
                "summary": "执行统计已完成。",
                "claims": [
                    {
                        "dimension": "均线信号",
                        "kind": "research_finding",
                        "statement": "执行统计：已使用 6 个工具，总耗时 20 秒。",
                    }
                ],
                "gaps": [],
            },
            ensure_ascii=False,
        )
        result = AgentResult(
            answer=answer,
            tool_calls=["stock_daily"],
            finish_reason="stop",
        )

        status, confidence, data_status = _assess_child_result(result)
        contract = _child_result_contract(
            {
                "subtask_id": "chat-task-1",
                "public_label": "均线核验",
                "objective": "核验均线信号",
                "required_dimensions": ["均线信号"],
            },
            result,
            status=status,
            elapsed_ms=20_000,
            data_status=data_status,
        )

        self.assertEqual(status, "partial")
        self.assertEqual(confidence, "low")
        self.assertIn("insufficient_findings", data_status["reason_codes"])
        self.assertEqual(contract["facts"], [])
        self.assertEqual(contract["coverage"]["score"], 0.0)

    def test_rule_report_validates_request_defined_indicator_contract(self):
        user_prompt = "恒生电子 600570，按 ALPHA(13) >= BETA(47)+保护阈值给结论"
        generic = (
            "# 恒生电子研究结论\n\n600570 已完成数据查询。目前存在风险，建议谨慎。"
        )

        error = _validate_harness_report(
            generic,
            self._gate(),
            user_prompt=user_prompt,
        )
        coverage = _assess_original_request_coverage(generic, user_prompt)

        self.assertIn("未回答用户原始问题", error)
        self.assertFalse(coverage["complete"])
        self.assertEqual(
            coverage["missing_signals"],
            [
                "指标 ALPHA（周期 13）",
                "指标 BETA（周期 47）",
                "运算符 >=",
                "信号 保护阈值",
            ],
        )

        answered = (
            "# 操作结论\n\n恒生电子（600570）的 ALPHA(13) 为 12.4，"
            "BETA(47) 为 11.8，当前 ALPHA(13) >= BETA(47)；"
            "据此判断保护阈值应设为 42.50 元。"
        )
        self.assertIsNone(
            _validate_harness_report(
                answered,
                self._gate(),
                user_prompt=user_prompt,
            )
        )

    def test_rule_report_with_unresolved_request_terms_stays_partial(self):
        user_prompt = "恒生电子 600570，按 ALPHA(13) >= BETA(47)+保护阈值给结论"
        unresolved = (
            "# 结论\n\n恒生电子（600570）的 ALPHA(13) 与 BETA(47) 暂时无法核验，"
            ">= 关系与保护阈值也不确定。"
        )

        coverage = _assess_original_request_coverage(unresolved, user_prompt)

        self.assertFalse(coverage["complete"])
        self.assertEqual(len(coverage["missing_signals"]), 4)

    def test_writer_prompt_requests_one_natural_gap_sentence(self):
        prompt = (
            ORCHESTRATED_REPORT_SYSTEM
            + "\n"
            + _report_harness_prompt("复盘自选基金风险", self._gate())
        )
        self.assertIn("目前缺两两相关性历史序列，相关性部分为定性推断", prompt)
        for forbidden in ("维度核对", "结论边界", "成稿降级原因", "必答维度"):
            self.assertNotIn(forbidden, prompt)

    def test_deterministic_fallback_is_reader_facing_and_scrubbed(self):
        gate = self._gate()
        gate["usable_results"] = [
            {
                "public_label": "持仓风险",
                "objective": "核对自选基金",
                "coverage": {},
                "facts": [
                    {
                        "statement": (
                            "集中度上升 4.5%，证据见 "
                            "child_01/derived/result.json 的 evidence_path"
                        )
                    }
                ],
                "material": "已有分项材料支持",
            }
        ]
        gate["unresolved_gaps"] = [
            {
                "dimension": "相关性",
                "description": "现有分项材料未覆盖该维度",
            }
        ]
        report = _deterministic_orchestrated_report(
            "复盘自选基金风险", gate, reason="报告正文未覆盖必答维度"
        )
        self.assertIn("初步研究结论", report)
        self.assertIn("以上判断仍缺少相关性所需的完整数据", report)
        self.assertNotIn("## 数据限制", report)
        for forbidden in (
            "维度核对",
            "结论边界",
            "成稿降级原因",
            "必答维度",
            "分项材料",
            "child",
            "evidence",
            "derived",
            "result.json",
        ):
            self.assertNotIn(forbidden, report)

    def test_unlabelled_source_free_number_is_not_accepted_as_a_claim(self):
        answer = json.dumps(
            {
                "schema_version": 1,
                "summary": "声称已经完成统计。",
                "claims": [
                    {
                        "kind": "research_finding",
                        "statement": "过去 20 次里有 11 次相悖。",
                    },
                    {
                        "kind": "inference",
                        "statement": "方向性样本为 11/20。",
                        "confidence": "medium",
                    },
                ],
                "gaps": [],
            },
            ensure_ascii=False,
        )
        contract = _child_result_contract(
            {
                "subtask_id": "chat-task-1",
                "public_label": "相悖统计",
                "objective": "统计 ADP 与非农相悖次数",
                "required_dimensions": ["相悖次数"],
            },
            AgentResult(answer=answer, finish_reason="stop"),
            status="partial",
            elapsed_ms=1,
        )
        self.assertEqual(contract["facts"], [])
        self.assertEqual(contract["coverage"]["score"], 0.0)

    def test_child_coverage_requires_a_dimension_bound_claim(self):
        dimensions = ["估值水平", "主要风险"]
        answer = json.dumps(
            {
                "schema_version": 1,
                "coverage": {
                    "covered_dimensions": dimensions,
                    "missing_dimensions": [],
                },
                "summary": "估值已有证据，风险仍缺少材料。",
                "claims": [
                    {
                        "dimension": "估值水平",
                        "kind": "research_finding",
                        "statement": "当前市盈率为 18 倍。",
                    }
                ],
                "gaps": [{"dimension": "主要风险", "description": "缺少反向证据"}],
            },
            ensure_ascii=False,
        )
        contract = _child_result_contract(
            {
                "subtask_id": "chat-task-1",
                "public_label": "估值与风险",
                "objective": "核验估值和风险",
                "required_dimensions": dimensions,
            },
            AgentResult(
                answer=answer,
                finish_reason="stop",
                tool_calls=["stock_daily_basic"],
            ),
            status="success",
            elapsed_ms=1,
        )

        self.assertEqual(contract["coverage"]["covered_dimensions"], ["估值水平"])
        self.assertEqual(contract["coverage"]["missing_dimensions"], ["主要风险"])
        self.assertEqual(contract["coverage"]["score"], 0.5)

    def test_legacy_success_without_coverage_object_does_not_claim_required(self):
        contract = _child_result_contract(
            {
                "subtask_id": "chat-task-1",
                "public_label": "估值",
                "objective": "核验估值",
                "required_dimensions": ["估值水平", "主要风险"],
            },
            AgentResult(
                answer="已经完成估值核对。",
                finish_reason="stop",
                tool_calls=["stock_daily_basic"],
            ),
            status="success",
            elapsed_ms=1,
        )
        self.assertEqual(contract["coverage"]["covered_dimensions"], [])
        self.assertEqual(
            contract["coverage"]["missing_dimensions"], ["估值水平", "主要风险"]
        )
        self.assertEqual(contract["coverage"]["score"], 0.0)

    async def test_data_failures_downgrade_child_card_and_gate(self):
        async def fake_chat(*_args, **_kwargs):
            return _chat_response(
                _plan(
                    _task(
                        "无效标的核验",
                        "核验 NOEXIST999 是否有效",
                        "NOEXIST999标的有效性",
                        ["fund_basic", "fin_data_query"],
                    )
                )
            )

        async def fake_agent(_backend, _prompt, **kwargs):
            if kwargs.get("system_extra"):
                return AgentResult(
                    answer=(
                        "# NOEXIST999标的有效性\n"
                        "NOEXIST999 是无效标的，资金流向与规模数据不可得。"
                    ),
                    usage=_usage(8, 3),
                    finish_reason="stop",
                )
            return AgentResult(
                answer=(
                    "NOEXIST999 是无效标的；fund_basic 返回 0 条记录。"
                    "资金流上游 HTTP 503，fin_data_query 因 "
                    "fin_data_automation_config_missing 返回 HTTP 403。"
                ),
                usage=_usage(6, 2),
                tool_calls=["fund_basic", "moneyflow", "fin_data_query"],
                finish_reason="stop",
            )

        context = {"_hard_deadline_monotonic": time.monotonic() + 10}
        with (
            patch("app.agent_orchestrator.chat_completion", side_effect=fake_chat),
            patch("app.agent_orchestrator.run_agent", side_effect=fake_agent),
        ):
            result = await run_orchestrated_chat(
                "pro", "核验 NOEXIST999 标的有效性", context=context
            )

        summary = context["_orchestration_summary"]
        self.assertEqual(summary["child_terminal_counts"]["partial"], 1)
        self.assertEqual(summary["gate"]["coverage"]["score"], 0.0)
        self.assertTrue(summary["partial"])
        cards = [
            event.as_dict() for event in result.events if event.kind == "child_complete"
        ]
        self.assertEqual(len(cards), 1)
        card = cards[0]
        self.assertEqual(card["status"], "partial")
        self.assertEqual(card["confidence"], "low")
        self.assertEqual(card["data_status"]["state"], "partial")
        self.assertTrue(
            {
                "authorization_error",
                "upstream_error",
                "invalid_target",
                "empty_data",
            }.issubset(card["data_status"]["reason_codes"])
        )


class ExplicitRoutingTests(unittest.IsolatedAsyncioTestCase):
    def test_public_request_schema_removes_research_mode_but_tolerates_old_clients(
        self,
    ):
        request = ChatIn(message="查询行情", research_mode="orchestrated")

        self.assertNotIn("research_mode", request.model_dump())
        self.assertNotIn(
            "research_mode", ChatIn.model_json_schema().get("properties", {})
        )

    def test_terminal_log_and_session_jsonl_keep_orchestration_audit(self):
        orchestration = {
            "effective_mode": "orchestrated",
            "child_total": 2,
            "child_terminal_counts": {"success": 1, "timeout": 1},
            "partial": True,
            "usage": {"input_tokens": 10, "output_tokens": 4},
        }
        research_shadow = {
            "recommended_mode": "orchestrated",
            "score": 5,
            "reasons": ["multiple_targets:2:+2", "threshold:5/3:orchestrated"],
            "effective_mode": "orchestrated",
        }
        log = json.dumps(
            {
                "ok": True,
                "answer": "partial answer",
                "events": [],
                "orchestration": orchestration,
                "research_shadow": research_shadow,
            }
        )
        parsed = _extract_payload_from_log(log)
        self.assertEqual(parsed["orchestration"], orchestration)
        self.assertEqual(parsed["research_shadow"], research_shadow)

        root = Path(tempfile.mkdtemp(prefix="m2-jsonl-"))
        store = SessionStore(root)
        record = store.append_message(
            "session-m2",
            "assistant",
            "partial answer",
            orchestration=orchestration,
        )
        self.assertEqual(record["orchestration"], orchestration)
        persisted = store.read_messages("session-m2", include_events=True)
        self.assertEqual(persisted[-1]["orchestration"], orchestration)

    async def test_running_status_json_exposes_active_children(self):
        release_children = asyncio.Event()
        both_started = asyncio.Event()
        active_children = 0

        async def fake_chat(*_args, **_kwargs):
            return _chat_response(
                _plan(
                    _task("资金核验", "核验资金变化", "资金流", ["moneyflow"]),
                    _task("规模核验", "核验规模变化", "份额规模", ["fund_basic"]),
                )
            )

        async def fake_agent(_backend, prompt, **kwargs):
            nonlocal active_children
            if kwargs.get("system_extra"):
                return AgentResult(
                    answer="# 对比结论\n资金与规模变化均已核验。",
                    usage=_usage(4, 2),
                    finish_reason="stop",
                )
            active_children += 1
            if active_children == 2:
                both_started.set()
            await release_children.wait()
            return AgentResult(
                answer=f"截至 2026-09-04，{prompt[:8]}取得 1 项可核验结果。",
                usage=_usage(3, 2),
                tool_calls=["moneyflow"],
                finish_reason="stop",
            )

        handle = _handle("myfund-m2-running-status")
        with (
            patch("app.agent_orchestrator.chat_completion", side_effect=fake_chat),
            patch("app.agent_orchestrator.run_agent", side_effect=fake_agent),
            patch(
                "app.agent_orchestrator.evaluate_report_quality_safely",
                return_value={"quality_score": 90, "advisory_only": True},
            ),
        ):
            task = asyncio.create_task(
                _run_chat_agent_job(
                    handle,
                    message="对比 510300 与 159915 的资金与规模变化",
                    symbols=None,
                    model="pro",
                    persona=None,
                    user_id=None,
                    image_paths=None,
                    mode="orchestrated",
                )
            )
            await asyncio.wait_for(both_started.wait(), timeout=1)
            await asyncio.sleep(0)
            disk = json.loads(handle.status_path.read_text(encoding="utf-8"))
            running = disk["orchestration"]
            self.assertEqual(disk["status"], "running")
            self.assertEqual(running["child_total"], 2)
            self.assertEqual(running["child_running"], 2)
            self.assertEqual(len(running["running_children"]), 2)
            self.assertNotIn("child_02", json.dumps(running, ensure_ascii=False))
            release_children.set()
            outcome = await asyncio.wait_for(task, timeout=2)

        self.assertEqual(outcome.payload["orchestration"]["child_running"], 0)
        self.assertEqual(outcome.payload["orchestration"]["running_children"], [])
        event_lines = [
            line
            for line in handle.log_path.read_text(encoding="utf-8").splitlines()
            if line.startswith("[event] ")
        ]
        self.assertEqual(
            sum('"kind": "child_started"' in line for line in event_lines), 2
        )
        self.assertEqual(
            sum('"kind": "child_complete"' in line for line in event_lines), 2
        )

    async def test_adaptive_chat_routes_free_text_research_to_single(self):
        routed: list[str] = []
        single_kwargs: list[dict] = []

        async def unexpected_orchestrated(*_args, **_kwargs):
            self.fail("adaptive chat research must not enter orchestration")

        async def fake_single(*_args, **kwargs):
            routed.append("single")
            single_kwargs.append(kwargs)
            return AgentResult(answer="single-ok", usage=_usage(1, 1))

        with (
            patch(
                "app.agent_orchestrator.run_orchestrated_chat",
                side_effect=unexpected_orchestrated,
            ),
            patch("app.agent_runtime.run_agent", side_effect=fake_single),
        ):
            quick_lookup = await _run_chat_agent_job(
                _handle("myfund-m2-explicit"),
                message="查询 510300 最新行情",
                symbols=None,
                model="flash",
                persona=None,
                user_id=None,
                image_paths=None,
            )
            factor_lookup = await _run_chat_agent_job(
                _handle("myfund-m2-factor-lookup"),
                message=(
                    "查 600519 的 #PEG5Y因子 #EP因子，给数值与分位结论\n\n"
                    "【#因子路由提示】直接调用 factor_insight。"
                ),
                shadow_request_text=(
                    "查 600519 的 #PEG5Y因子 #EP因子，给数值与分位结论"
                ),
                symbols=["600519"],
                model="flash",
                persona=None,
                user_id=None,
                image_paths=None,
            )
            comprehensive = await _run_chat_agent_job(
                _handle("myfund-m2-comprehensive-single"),
                message="600519 全面分析",
                symbols=["600519"],
                model="flash",
                persona=None,
                user_id=None,
                image_paths=None,
            )
            comparison = await _run_chat_agent_job(
                _handle("myfund-m2-comparison-single"),
                message="对比 600519 和 000858",
                symbols=["600519", "000858"],
                model="flash",
                persona=None,
                user_id=None,
                image_paths=None,
            )

        self.assertEqual(routed, ["single", "single", "single", "single"])
        self.assertEqual(quick_lookup.payload["answer"], "single-ok")
        self.assertNotIn("orchestration", quick_lookup.payload)
        self.assertEqual(quick_lookup.payload["agent_run"]["mode"], "single")
        self.assertEqual(
            quick_lookup.payload["agent_run"]["requested_mode"], "adaptive"
        )
        self.assertEqual(factor_lookup.payload["answer"], "single-ok")
        self.assertEqual(single_kwargs[1]["tools_allowlist"], ["factor_insight"])
        self.assertLessEqual(single_kwargs[1]["max_iter"], 4)
        self.assertIn("仅调用 factor_insight", single_kwargs[1]["system_extra"])
        for outcome in (comprehensive, comparison):
            self.assertEqual(outcome.payload["answer"], "single-ok")
            self.assertNotIn("orchestration", outcome.payload)
            self.assertEqual(outcome.payload["agent_run"]["mode"], "single")
            self.assertEqual(outcome.payload["agent_run"]["requested_mode"], "adaptive")
            self.assertEqual(
                outcome.payload["research_decision"]["effective_mode"], "single"
            )
            self.assertIn(
                "adaptive_goal:chat_single_after_retirement",
                outcome.payload["research_decision"]["reasons"],
            )

    async def test_explicit_forced_orchestrated_mode_still_dispatches(self):
        routed: list[str] = []

        async def fake_orchestrated(*_args, **kwargs):
            routed.append("orchestrated")
            kwargs["context"]["_orchestration_summary"] = {
                "effective_mode": "orchestrated",
                "partial": False,
            }
            return AgentResult(answer="forced-ok", usage=_usage(1, 1))

        async def unexpected_single(*_args, **_kwargs):
            self.fail("explicit orchestrated mode was downgraded")

        with (
            patch(
                "app.agent_orchestrator.run_orchestrated_chat",
                side_effect=fake_orchestrated,
            ),
            patch("app.agent_runtime.run_agent", side_effect=unexpected_single),
        ):
            outcome = await _run_chat_agent_job(
                _handle("myfund-m2-forced-orchestrated"),
                message="600519 全面分析",
                symbols=["600519"],
                model="flash",
                persona=None,
                user_id=None,
                image_paths=None,
                mode="orchestrated",
            )

        self.assertEqual(routed, ["orchestrated"])
        self.assertEqual(outcome.payload["answer"], "forced-ok")
        self.assertEqual(outcome.payload["agent_run"]["mode"], "orchestrated")
        self.assertEqual(
            outcome.payload["agent_run"]["requested_mode"],
            "internal:orchestrated",
        )


if __name__ == "__main__":
    unittest.main()
