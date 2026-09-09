"""Pure-contract tests for the shared chat/automation orchestration core."""

from __future__ import annotations

import json
import unittest

from app.guides_files import guide_report_modules, guide_report_modules_for_request
from app.orchestration_core import (
    TERMINAL_CHILD_STATUSES,
    VERDICT_ACTIONS,
    allocate_child_budget,
    assess_coverage,
    assignment_scope_hash,
    build_child_complete_event,
    build_child_started_event,
    child_complete_events_enabled,
    collect_numeric_tokens,
    decide_adaptive_research,
    decide_gap_handling,
    detect_asset_types,
    estimate_research_feasibility,
    evaluate_research_mode,
    extract_key_findings,
    extract_request_focus_dimensions,
    extract_structured_rule_contract,
    narrow_tool_scope,
    normalize_string_list,
    report_body_contains_internal_reference,
    resolve_wave_policy,
    sanitize_report_body,
    summarize_child_card_events,
)


class SharedContractTests(unittest.TestCase):
    def test_shared_status_and_verdict_vocabularies(self) -> None:
        self.assertEqual(
            TERMINAL_CHILD_STATUSES,
            {"success", "partial", "failed", "timeout", "cancelled"},
        )
        self.assertEqual(
            VERDICT_ACTIONS, {"accept", "retry", "finalize_partial", "fail"}
        )

    def test_untrusted_string_list_and_scope_hash_are_deterministic(self) -> None:
        self.assertEqual(normalize_string_list("abc", limit=3), [])
        self.assertEqual(
            normalize_string_list(
                [" price ", None, {"bad": 1}, "price", "risk", True], limit=8
            ),
            ["price", "risk"],
        )
        left = {
            "objective": "核验  价格",
            "required_dimensions": ["risk", "price"],
            "target_gap_ids": ["g2", "g1"],
        }
        right = {
            "objective": "核验 价格",
            "required_dimensions": ["price", "risk"],
            "target_gap_ids": ["g1", "g2"],
        }
        self.assertEqual(assignment_scope_hash(left), assignment_scope_hash(right))

        scope = narrow_tool_scope(
            {
                "available_tools": ["quote", "news", "write_file"],
                "suggested_tools": ["news", "unknown", "write_file"],
                "denied_tools": ["write_file"],
            }
        )
        self.assertEqual(scope["allowed_tools"], ["news"])
        self.assertEqual(scope["denied_tools"], ["write_file"])

    def test_coverage_and_chat_budget_defaults(self) -> None:
        coverage = assess_coverage(["price", "risk"], ["risk", "other"])
        self.assertEqual(coverage.covered_dimensions, ("risk",))
        self.assertEqual(coverage.missing_dimensions, ("price",))
        self.assertEqual(coverage.score, 0.5)
        self.assertFalse(coverage.complete)
        without_material = assess_coverage(["price"], ["price"], has_material=False)
        self.assertEqual(without_material.missing_dimensions, ("price",))

        budget = allocate_child_budget(100_000, 10_000)
        self.assertEqual(budget.child_count, 2)
        self.assertEqual(budget.parallel_limit, 2)
        self.assertEqual(budget.child["soft_timeout_sec"], 120.0)
        self.assertEqual(budget.child["hard_timeout_sec"], 150.0)
        capped = allocate_child_budget(
            100_000, 10_000, requested_children=8, max_children=9, parallel_limit=9
        )
        self.assertEqual(capped.child_count, 8)
        self.assertEqual(capped.parallel_limit, 8)
        configured = allocate_child_budget(
            100_000,
            10_000,
            requested_children=3,
            max_children=3,
            parallel_limit=1,
            child_soft_timeout_sec=45,
            child_hard_timeout_sec=60,
        )
        self.assertEqual(configured.child_count, 3)
        self.assertEqual(configured.parallel_limit, 1)
        self.assertEqual(configured.child["soft_timeout_sec"], 45.0)
        self.assertEqual(configured.child["hard_timeout_sec"], 60.0)

    def test_main_agent_gap_handling_branches_and_retry_limit(self) -> None:
        gap = [{"gap_id": "gap-1", "dimension": "点名指标"}]

        self.assertEqual(
            decide_gap_handling(
                [],
                available_main_tools=["readonly_query"],
                followup_capacity=1,
                attempt=0,
                max_attempts=1,
                remaining_time_ms=30_000,
                budget_overrun=False,
            )["action"],
            "complete",
        )
        self_supplement = decide_gap_handling(
            gap,
            available_main_tools=["readonly_query"],
            followup_capacity=0,
            attempt=0,
            max_attempts=0,
            remaining_time_ms=30_000,
            budget_overrun=False,
        )
        self.assertEqual(self_supplement["action"], "self_supplement")
        self.assertEqual(self_supplement["gap_ids"], ["gap-1"])
        self.assertEqual(self_supplement["dimensions"], ["点名指标"])

        followup = decide_gap_handling(
            gap,
            available_main_tools=["readonly_query"],
            followup_capacity=1,
            attempt=0,
            max_attempts=1,
            remaining_time_ms=30_000,
            budget_overrun=False,
            prefer_followup=True,
        )
        self.assertEqual(followup["action"], "followup_child")
        self.assertFalse(followup["terminal"])

        capped = decide_gap_handling(
            gap,
            available_main_tools=[],
            followup_capacity=1,
            attempt=1,
            max_attempts=1,
            remaining_time_ms=30_000,
            budget_overrun=False,
        )
        self.assertEqual(capped["action"], "disclose_gap")
        self.assertEqual(capped["reason"], "followup_retry_limit_reached")
        self.assertTrue(capped["terminal"])

        budget_limited = decide_gap_handling(
            gap,
            available_main_tools=["readonly_query"],
            followup_capacity=1,
            attempt=0,
            max_attempts=1,
            remaining_time_ms=30_000,
            budget_overrun=True,
        )
        self.assertEqual(budget_limited["action"], "disclose_gap")
        self.assertEqual(budget_limited["reason"], "token_budget_overrun")

    def test_harness_body_gate_and_numeric_collection(self) -> None:
        self.assertTrue(
            report_body_contains_internal_reference(
                "证据见 child_02/derived/result.json 的 evidence_path"
            )
        )
        self.assertFalse(
            report_body_contains_internal_reference("截至 2026-09-03，价格上涨 2.5%。")
        )
        leaked = (
            "# 结论\n集中度上升 4.5%。\n"
            "## 维度核对\n已有分项材料支持\n"
            "审计见 child/evidence/derived/result.json。"
        )
        cleaned = sanitize_report_body(leaked)
        self.assertEqual(cleaned, "# 结论\n集中度上升 4.5%。")
        self.assertTrue(report_body_contains_internal_reference(leaked))
        self.assertEqual(
            collect_numeric_tokens("价格 1,234.5，涨 2.5%", "价格仍为 1,234.5"),
            ["1,234.5", "2.5%"],
        )


class ResearchShadowTests(unittest.TestCase):
    def test_asset_keyword_vocabulary_covers_metals_bonds_and_macro(self) -> None:
        for keyword in (
            "金银",
            "贵金属",
            "铂金",
            "钯金",
            "白银",
            "银价",
            "伦敦银",
            "COMEX",
            "现货金",
        ):
            self.assertIn("gold", detect_asset_types(f"收集{keyword}新闻"))
        self.assertIn("bond", detect_asset_types("跟踪国开债久期与票息"))
        self.assertIn("macro", detect_asset_types("汇总非农、通胀和利率决议"))

    def test_gold_news_is_asset_research_with_quote_and_news_dimensions(self) -> None:
        decision = decide_adaptive_research("收集第一手关于金银的新闻")

        self.assertTrue(decision.asset_research)
        self.assertEqual(decision.asset_types, ("gold",))
        self.assertEqual(
            list(decision.required_dimensions),
            [
                item["label"]
                for item in guide_report_modules_for_request(
                    "gold", "收集第一手关于金银的新闻"
                )
            ],
        )
        self.assertEqual(decision.guide_statuses[0]["status"], "guide")

    def test_adaptive_policy_scales_asset_research_without_a_user_switch(self) -> None:
        quick = decide_adaptive_research("查询 510300 最新净值")
        focused_prompt = "分析股票 600519 的基本面和主要风险"
        focused = decide_adaptive_research(focused_prompt)
        portfolio_prompt = (
            "全面分析我的投资组合，穿透持仓并评估相关性、回撤和调整优先级"
        )
        portfolio = decide_adaptive_research(portfolio_prompt)
        task_creation = decide_adaptive_research(
            "每天分析股票 600519 的估值和风险",
            context={"task_creation": True},
        )
        named_company = decide_adaptive_research("分析贵州茅台的投资价值和风险")
        cross_asset = decide_adaptive_research("比较黄金与美债的配置价值和风险")
        asset_without_analysis_word = decide_adaptive_research("股票 600519")

        self.assertEqual(quick.effective_mode.value, "single")
        self.assertEqual(quick.initial_child_count, 0)
        self.assertEqual(focused.effective_mode.value, "orchestrated")
        self.assertEqual(focused.depth.value, "focused")
        self.assertEqual(focused.initial_child_count, 1)
        self.assertEqual(focused.max_waves, 2)
        self.assertEqual(
            list(focused.required_dimensions),
            [
                item["label"]
                for item in guide_report_modules_for_request("stock", focused_prompt)
            ],
        )
        self.assertTrue(focused.required_dimensions)
        self.assertNotIn("quick_lookup_guard:single", focused.reasons)
        self.assertEqual(portfolio.depth.value, "focused")
        self.assertEqual(portfolio.initial_child_count, 1)
        self.assertEqual(portfolio.max_waves, 2)
        self.assertEqual(
            portfolio.required_dimensions,
            extract_request_focus_dimensions(portfolio_prompt),
        )

        self.assertEqual(portfolio.guide_statuses[0]["status"], "generic_fallback")
        self.assertTrue(
            any(
                reason.startswith("guide_fallback:portfolio:")
                for reason in portfolio.reasons
            )
        )
        self.assertEqual(task_creation.effective_mode.value, "single")
        self.assertIn("task_creation_guard:single", task_creation.reasons)
        self.assertEqual(named_company.effective_mode.value, "single")
        self.assertEqual(named_company.asset_types, ())
        self.assertEqual(named_company.required_dimensions, ())
        self.assertEqual(named_company.guide_statuses, ())
        self.assertEqual(cross_asset.depth.value, "focused")
        self.assertTrue(asset_without_analysis_word.asset_research)
        self.assertEqual(asset_without_analysis_word.depth.value, "focused")
        self.assertEqual(
            list(cross_asset.required_dimensions),
            list(
                dict.fromkeys(
                    [
                        *[
                            item["label"]
                            for item in guide_report_modules_for_request(
                                "gold", "比较黄金与美债的配置价值和风险"
                            )
                        ],
                        *[
                            item["label"]
                            for item in guide_report_modules_for_request(
                                "bond", "比较黄金与美债的配置价值和风险"
                            )
                        ],
                    ]
                )
            ),
        )

    def test_wave_profile_changes_adaptive_fanout_within_child_cap(self) -> None:
        profile = {
            "focused": {
                "initial_child_count": 2,
                "max_waves": 4,
                "max_followup_children": 2,
            },
            "comprehensive": {
                "initial_child_count": 4,
                "max_waves": 5,
                "max_followup_children": 3,
            },
        }
        focused = decide_adaptive_research(
            "分析股票 600519 的基本面和风险",
            wave_profile=profile,
            child_cap=3,
        )
        comprehensive_policy = resolve_wave_policy(
            "comprehensive", profile, child_cap=3
        )

        self.assertEqual(focused.initial_child_count, 2)
        self.assertEqual(focused.max_waves, 4)
        self.assertEqual(focused.max_followup_children, 2)
        self.assertEqual(comprehensive_policy["initial_child_count"], 3)
        self.assertEqual(comprehensive_policy["max_waves"], 5)
        self.assertEqual(comprehensive_policy["max_followup_children"], 3)

    def test_session_267_focused_stock_keeps_full_asset_contract(self) -> None:
        decision = decide_adaptive_research("分析个股 600570", ["600570"])

        self.assertEqual(decision.depth.value, "focused")
        self.assertEqual(decision.initial_child_count, 1)
        self.assertEqual(
            list(decision.required_dimensions),
            [item["label"] for item in guide_report_modules("stock")],
        )

    def test_score_rules_and_threshold(self) -> None:
        mode, score, reasons = evaluate_research_mode("请做完整分析报告", ["510300"])
        self.assertEqual((mode, score), ("orchestrated", 3))
        self.assertIn("depth_intent:+2", reasons)
        self.assertIn("long_report:+1", reasons)

        mode, score, _ = evaluate_research_mode("比较 510300 和 510050 的中期配置价值")
        self.assertEqual((mode, score), ("orchestrated", 3))

        mode, score, _ = evaluate_research_mode("深度分析基金 023350")
        self.assertEqual((mode, score), ("single", 2))

    def test_quick_lookup_and_single_source_never_false_upgrade(self) -> None:
        mode, score, reasons = evaluate_research_mode(
            "比较 510300 和 510050 现在的价格"
        )
        self.assertEqual(score, 3)
        self.assertEqual(mode, "single")
        self.assertIn("quick_lookup_guard:single", reasons)

        mode, score, reasons = evaluate_research_mode(
            "深度分析股票 600519，写完整报告，但只查公告"
        )
        self.assertGreaterEqual(score, 3)
        self.assertEqual(mode, "single")
        self.assertIn("single_source_guard:single", reasons)

    def test_quick_lookup_is_not_suppressed_by_research_wording(self) -> None:
        for prompt in (
            "研究股票 600519 的最新公告",
            "全面分析股票 600519 最新价格",
        ):
            with self.subTest(prompt=prompt):
                decision = decide_adaptive_research(prompt)
                self.assertFalse(decision.asset_research)
                self.assertEqual(decision.depth.value, "quick")
                self.assertEqual(decision.effective_mode.value, "single")

    def test_comprehensive_depth_requires_score_or_multiple_targets(self) -> None:
        wording_only = decide_adaptive_research("全面评估股票 600570 的风险")
        score_driven = decide_adaptive_research(
            "深度分析股票 600570 并用多源数据交叉验证"
        )
        multiple_targets = decide_adaptive_research("分析股票 600570 与 600588 的风险")

        self.assertEqual(wording_only.depth.value, "focused")
        self.assertEqual(score_driven.depth.value, "comprehensive")
        self.assertEqual(multiple_targets.depth.value, "comprehensive")

    def test_detect_asset_types_has_no_financial_research_fallback(self) -> None:
        self.assertEqual(
            detect_asset_types("分析贵州茅台的投资价值和风险"),
            (),
        )

    def test_cross_source_and_context_targets(self) -> None:
        mode, score, reasons = evaluate_research_mode(
            "横向比较这些公司的行情、公告和资金", context={"asset_count": 3}
        )
        self.assertEqual(mode, "orchestrated")
        self.assertEqual(score, 5)
        self.assertIn("cross_source_verification:+2", reasons)

    def test_unmentioned_payload_symbols_do_not_create_multiple_targets(self) -> None:
        decision = decide_adaptive_research(
            "分析恒生电子 600570 的均线信号和风险",
            ["600519", "00700", "AAPL", "510300"],
        )

        self.assertEqual(decision.depth.value, "focused")
        self.assertFalse(
            any(reason.startswith("multiple_targets:") for reason in decision.reasons)
        )

    def test_only_named_targets_mentioned_in_comparison_are_counted(self) -> None:
        mode, score, reasons = evaluate_research_mode(
            "对比恒生电子和用友网络的投资价值",
            ["恒生电子", "用友网络", "贵州茅台"],
        )

        self.assertEqual((mode, score), ("orchestrated", 3))
        self.assertIn("multiple_targets:2:+2", reasons)

    def test_primary_asset_type_follows_the_first_request_entity(self) -> None:
        decision = decide_adaptive_research(
            "分析恒生电子 600570 的均线信号和风险；关联标的：510300",
            ["510300", "600570"],
        )

        self.assertEqual(decision.asset_types[:2], ("stock", "fund"))
        self.assertEqual(
            list(decision.required_dimensions),
            list(
                dict.fromkeys(
                    [
                        *[
                            item["label"]
                            for item in guide_report_modules_for_request(
                                "stock",
                                "分析恒生电子 600570 的均线信号和风险；关联标的：510300",
                            )
                        ],
                        *[
                            item["label"]
                            for item in guide_report_modules_for_request(
                                "fund",
                                "分析恒生电子 600570 的均线信号和风险；关联标的：510300",
                            )
                        ],
                    ]
                )
            ),
        )

    def test_feasibility_estimate_uses_rules_when_history_is_missing(self) -> None:
        estimate = estimate_research_feasibility(
            dimension_count=2,
            source_count=2,
            available_tokens=100_000,
            available_time_ms=60_000,
            history_records=[{"orchestration": {"usage": {"input_tokens": 1}}}],
        )

        self.assertEqual(estimate["history"]["basis"], "rules")
        self.assertEqual(
            estimate["history"]["fallback_reason"], "no_compatible_history"
        )
        self.assertEqual(estimate["inputs"]["complexity_units"], 4)
        self.assertEqual(estimate["decision"]["recommended_strategy"], "single")

    def test_feasibility_rule_parameters_change_estimate_and_strategy(self) -> None:
        estimate = estimate_research_feasibility(
            dimension_count=2,
            source_count=2,
            available_tokens=100_000,
            available_time_ms=100_000,
            max_single_units=3,
            single_tokens_per_unit=1_000,
            single_duration_ms_per_unit=2_000,
            delegated_tokens_per_unit=3_000,
            delegated_duration_ms_per_unit=4_000,
            delegated_base_tokens=5_000,
            delegated_base_duration_ms=6_000,
        )

        self.assertEqual(estimate["single"]["estimated_tokens"], 4_000)
        self.assertEqual(estimate["single"]["estimated_duration_ms"], 8_000)
        self.assertEqual(estimate["delegated"]["estimated_tokens"], 17_000)
        self.assertEqual(estimate["delegated"]["estimated_duration_ms"], 14_000)
        self.assertEqual(estimate["decision"]["recommended_strategy"], "delegated")
        self.assertIn(
            "complexity_exceeds_single_unit_limit",
            estimate["decision"]["reason_codes"],
        )

    def test_feasibility_estimate_uses_historical_percentile_by_strategy(self) -> None:
        history = [
            {
                "orchestration": {
                    "execution_strategy": "single",
                    "child_total": 0,
                    "duration_ms": duration,
                    "usage": {"input_tokens": tokens, "output_tokens": 0},
                    "feasibility_estimate": {
                        "inputs": {"dimension_count": 2, "source_count": 1}
                    },
                }
            }
            for tokens, duration in ((20_000, 20_000), (40_000, 40_000))
        ]
        estimate = estimate_research_feasibility(
            dimension_count=2,
            source_count=1,
            available_tokens=100_000,
            available_time_ms=60_000,
            history_records=history,
            percentile=0.75,
        )

        self.assertEqual(estimate["history"]["basis"], "rules+history")
        self.assertEqual(estimate["history"]["single_samples"], 2)
        self.assertEqual(estimate["single"]["basis"], "history_percentile")
        self.assertEqual(estimate["single"]["estimated_tokens"], 35_000)
        self.assertEqual(estimate["single"]["estimated_duration_ms"], 35_000)

    def test_feasibility_estimate_reads_automation_usage_and_child_runtime(
        self,
    ) -> None:
        estimate = estimate_research_feasibility(
            dimension_count=2,
            source_count=2,
            available_tokens=200_000,
            available_time_ms=120_000,
            history_records=[
                {
                    "usage_breakdown": {
                        "total": {"input_tokens": 36_000, "output_tokens": 4_000}
                    },
                    "orchestration": {
                        "subagent_runs": [
                            {
                                "done_when": ["维度一", "维度二"],
                                "tools": [
                                    "load_analysis_guide",
                                    "source_a",
                                    "source_b",
                                ],
                                "duration_ms": 40_000,
                            }
                        ]
                    },
                }
            ],
        )

        self.assertEqual(estimate["history"]["delegated_samples"], 1)
        self.assertEqual(estimate["delegated"]["basis"], "history_percentile")
        self.assertEqual(estimate["delegated"]["estimated_tokens"], 52_000)

    def test_rule_contract_drives_dimensions_without_preset_indicators(self) -> None:
        prompt = "分析恒生电子 600570，按 ALPHA(13)/BETA(47) 上穿+偏多确认给结论"
        contract = extract_structured_rule_contract(prompt)
        decision = decide_adaptive_research(
            prompt,
            ["600519", "00700", "AAPL", "510300"],
        )

        self.assertEqual(
            [(item["name"], item["period"]) for item in contract["indicators"]],
            [("ALPHA", "13"), ("BETA", "47")],
        )
        self.assertEqual(
            [item["raw"] for item in contract["operators"]], ["上穿"]
        )
        self.assertEqual(
            [item["raw"] for item in contract["signals"]], ["偏多确认"]
        )
        self.assertEqual(decision.effective_mode.value, "orchestrated")
        self.assertEqual(decision.depth.value, "focused")
        self.assertTrue(decision.asset_research)
        self.assertEqual(decision.asset_types[0], "stock")
        self.assertEqual(decision.initial_child_count, 1)
        self.assertEqual(
            list(decision.required_dimensions), contract["dimensions"]
        )
        self.assertIn("structured_rule_contract:4", decision.reasons)

    def test_rule_contract_does_not_change_ordinary_or_multi_target_research(
        self,
    ) -> None:
        ordinary = decide_adaptive_research("分析股票 600570 的基本面和风险")
        comparison = decide_adaptive_research(
            "对比股票 600570 与 600588 的 ALPHA(13)/BETA(47) 上穿规则"
        )

        self.assertEqual(ordinary.effective_mode.value, "orchestrated")
        self.assertEqual(ordinary.depth.value, "focused")
        self.assertEqual(comparison.effective_mode.value, "orchestrated")
        self.assertEqual(comparison.depth.value, "comprehensive")
        self.assertIn("structured_rule_contract:3", comparison.reasons)


class ChildCardContractTests(unittest.TestCase):
    def test_card_is_public_and_switch_defaults_off(self) -> None:
        self.assertFalse(child_complete_events_enabled(None))
        self.assertFalse(child_complete_events_enabled({}))
        self.assertTrue(
            child_complete_events_enabled({"_child_complete_events_enabled": True})
        )
        started = build_child_started_event(
            child_label="child_02 资金核验",
            objective_summary="核验近期资金流",
            start_ts=1_725_500_000_000,
        )
        card = build_child_complete_event(
            child_label="child_02 资金核验",
            objective_summary="核验近期资金流",
            key_findings=["主力净流入 1.2 亿元", "成交额 30 亿元", "换手率 2.1%"],
            confidence="high",
            status="success",
            duration_ms=1250,
            tool_calls=["moneyflow", "quote_a_realtime"],
            token_usage={"input_tokens": 100, "output_tokens": 20},
            evidence_note="数字来自两个只读数据工具。",
            data_status={
                "state": "available",
                "reason_codes": [],
                "message": "已取得可核验数据",
            },
            card_key=started["card_key"],
            start_ts=started["start_ts"],
        )
        self.assertEqual(started["kind"], "child_started")
        self.assertEqual(started["status"], "running")
        self.assertEqual(started["child_label"], "资金核验")
        self.assertEqual(started["duration_ms"], 0)
        self.assertEqual(started["tool_calls"], [])
        self.assertEqual(started["token_usage"], {})
        self.assertEqual(card["kind"], "child_complete")
        self.assertEqual(card["card_type"], "research_child_result")
        self.assertEqual(card["child_label"], "资金核验")
        self.assertEqual(card["card_key"], started["card_key"])
        self.assertEqual(card["start_ts"], started["start_ts"])
        self.assertNotIn("child_02", str(card))
        self.assertEqual(len(card["key_findings"]), 3)
        self.assertEqual(card["duration_ms"], 1250)
        self.assertEqual(card["data_status"]["state"], "available")

        running = summarize_child_card_events([started])
        self.assertEqual(running["child_total"], 1)
        self.assertEqual(running["child_running"], 1)
        self.assertEqual(running["running_children"][0]["status"], "running")
        complete = summarize_child_card_events([started, card])
        self.assertEqual(complete["child_total"], 1)
        self.assertEqual(complete["child_running"], 0)
        self.assertEqual(complete["running_children"], [])
        self.assertEqual(complete["child_terminal_counts"]["success"], 1)

    def test_child_card_filters_unparsed_tool_call_xml(self) -> None:
        thinking_text = (
            "已核验：GLD 持仓减少 3.14 吨。\n"
            "<｜｜DSML｜｜tool_calls>\n"
            '<｜｜DSML｜｜invoke name="fin_data_query">\n'
            '<｜｜DSML｜｜parameter name="path" string="true">'
            "/api/v1/composite/gold-news-sentiment"
            "</｜｜DSML｜｜parameter>\n"
            '<｜｜DSML｜｜parameter name="params" string="true">'
            '{"limit":20}</｜｜DSML｜｜parameter>\n'
            "</｜｜DSML｜｜invoke>\n"
            "</｜｜DSML｜｜tool_calls>\n"
            "结论：短期资金面偏空。"
        )

        findings = extract_key_findings(thinking_text)
        card = build_child_complete_event(
            child_label="黄金资金核验",
            objective_summary="核验黄金资金面",
            key_findings=[
                *findings,
                '<parameter name="path">/internal/path</parameter>',
                "</invoke>",
            ],
            confidence="medium",
            status="success",
            duration_ms=10,
            tool_calls=["fin_data_query"],
            token_usage={},
            evidence_note="已取得可核验数据。",
        )

        self.assertEqual(
            card["key_findings"],
            ["已核验：GLD 持仓减少 3.14 吨。", "结论：短期资金面偏空。"],
        )
        serialized = json.dumps(card["key_findings"], ensure_ascii=False).lower()
        for marker in ("tool_calls", "invoke", "parameter", "dsml"):
            self.assertNotIn(marker, serialized)
        self.assertEqual(
            extract_key_findings(
                '保留这条自然语言发现。\n<tool_calls>\n<invoke name="x">'
            ),
            ["保留这条自然语言发现。"],
        )


if __name__ == "__main__":
    unittest.main()
