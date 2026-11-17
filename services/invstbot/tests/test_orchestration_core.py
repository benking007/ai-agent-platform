"""Pure-contract tests for the shared chat/automation orchestration core."""

from __future__ import annotations

import json
import math
import unittest

from app.orchestration_core import (
    TERMINAL_CHILD_STATUSES,
    VERDICT_ACTIONS,
    TokenBudget,
    allocate_child_budget,
    apply_report_body_replacements,
    assess_coverage,
    assignment_scope_hash,
    build_child_complete_event,
    build_child_started_event,
    child_complete_events_enabled,
    collect_numeric_tokens,
    decide_gap_handling,
    detect_asset_types,
    estimate_research_feasibility,
    extract_key_findings,
    extract_structured_rule_contract,
    narrow_tool_scope,
    normalize_string_list,
    report_body_contains_internal_reference,
    sanitize_report_body,
    summarize_child_card_events,
)


class TokenBudgetCacheTests(unittest.TestCase):
    @staticmethod
    def budget(**kwargs):
        # These arithmetic examples use a 50% cached-token price. Make that
        # fixture explicit instead of inheriting the production default.
        kwargs.setdefault("cache_discount_percent", 50)
        return TokenBudget(
            450_000,
            24_000,
            final_input_reserve=40_000,
            fallback_input_reserve=20_000,
            final_output_reserve=4_000,
            fallback_output_reserve=2_000,
            **kwargs,
        )

    def test_high_cache_hit_reservation_uses_billable_estimate(self):
        budget = self.budget()
        first = budget.reserve(260_000, 1_000)
        self.assertIsNotNone(first)
        budget.commit(first, {"input_tokens": 260_000, "cached_input_tokens": 189_800})
        self.assertEqual(budget.snapshot()["actual"]["input_tokens"], 165_100)
        second = budget.reserve(260_000, 1_000)
        self.assertIsNotNone(second)
        self.assertEqual(budget.snapshot()["reserved"]["input_tokens"], 260_000)
        # In-flight estimates remain raw and cannot be discounted a second time.
        self.assertIsNone(budget.reserve(1, 0))
        budget.commit(second, {"input_tokens": 260_000, "cached_input_tokens": 189_800})
        self.assertEqual(budget.snapshot()["actual"]["input_tokens"], 330_200)
        self.assertEqual(budget.snapshot()["reserved"]["input_tokens"], 0)
        self.assertFalse(budget.snapshot()["overrun"])

    def test_no_cache_history_reserves_conservatively(self):
        budget = self.budget()
        self.assertEqual(budget.snapshot()["last_cache_hit_ratio"], 0)
        self.assertIsNone(budget.reserve(390_001, 0))
        self.assertIsNotNone(budget.reserve(390_000, 0))

    def test_true_over_budget_is_rejected_even_with_cache_history(self):
        budget = self.budget()
        budget.commit(
            budget.reserve(100, 0), {"input_tokens": 100, "cached_input_tokens": 73}
        )
        self.assertIsNone(budget.reserve(1_000_000, 0, fallback=True))
        self.assertIsNone(budget.reserve(0, 24_001, fallback=True))

    def test_discounted_reservations_preserve_all_tier_caps(self):
        for tier, cap in (
            ({}, 390_000),
            ({"final": True}, 430_000),
            ({"fallback": True}, 450_000),
        ):
            with self.subTest(tier=tier):
                budget = self.budget()
                budget.commit(
                    budget.reserve(100, 0),
                    {"input_tokens": 100, "cached_input_tokens": 100},
                )
                self.assertIsNone(budget.reserve((cap - 50) * 2 + 1, 0, **tier))
                self.assertIsNotNone(budget.reserve((cap - 50) * 2, 0, **tier))

    def test_latest_commit_updates_ratio_and_keeps_billing_semantics(self):
        for price in (0, 25, 50, 75, 100):
            with self.subTest(price=price):
                budget = self.budget(cache_discount_percent=price)
                budget.commit(
                    budget.reserve(100, 0),
                    {"input_tokens": 100, "cached_input_tokens": 73},
                )
                expected = math.ceil(100 * (1 - 0.73 * (100 - price) / 100))
                self.assertEqual(budget.snapshot()["actual"]["input_tokens"], expected)
                # A boundary budget distinguishes cached price from discount reduction.
                boundary = TokenBudget(
                    expected * 2, 0, final_input_reserve=0, cache_discount_percent=price
                )
                boundary.commit(None, {"input_tokens": 100, "cached_input_tokens": 73})
                self.assertIsNotNone(boundary.reserve(100, 0))
                budget.commit(None, {"input_tokens": 1, "cached_input_tokens": 0})
                self.assertEqual(budget.snapshot()["last_cache_hit_ratio"], 0)
                budget.commit(None, {})
                self.assertEqual(budget.snapshot()["last_cache_hit_ratio"], 0)

    def test_cache_miss_after_reservation_records_real_overrun(self):
        budget = self.budget()
        budget.commit(
            budget.reserve(260_000, 0),
            {"input_tokens": 260_000, "cached_input_tokens": 189_800},
        )
        second = budget.reserve(310_000, 0)
        self.assertIsNotNone(second)
        budget.commit(second, {"input_tokens": 310_000})
        self.assertTrue(budget.snapshot()["overrun"])
        self.assertIsNone(budget.reserve(1, 0, fallback=True))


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

    def test_factor_injection_markers_are_internal_references(self) -> None:
        for marker in ("【因子建议】", "【#因子路由提示】", "【全市场筛选提示】"):
            with self.subTest(marker=marker):
                self.assertTrue(
                    report_body_contains_internal_reference(
                        f"{marker}检测到你可能在问…"
                    )
                )

    def test_factor_table_echo_fragment_is_internal_reference(self) -> None:
        self.assertTrue(
            report_body_contains_internal_reference("信号 禁止请求 回显全市场因子长表")
        )

    def test_sanitize_report_body_removes_factor_hint_line(self) -> None:
        for leak in (
            "【因子建议】检测到你可能在问…",
            "【#因子路由提示】检测到因子。",
            "【全市场筛选提示】检测到筛选意图。",
            "信号 禁止请求 回显全市场因子长表",
        ):
            with self.subTest(leak=leak):
                report = f"# 结论\n正常分析。\n{leak}\n继续观察。"
                self.assertEqual(
                    sanitize_report_body(report), "# 结论\n正常分析。\n继续观察。"
                )

    def test_normal_factor_prose_is_not_internal_reference(self) -> None:
        for report in (
            "结合动量与估值因子建议分开评估",
            "该因子回显在图表中",
            "全市场筛选提示估值偏低",
        ):
            with self.subTest(report=report):
                self.assertFalse(report_body_contains_internal_reference(report))
                self.assertEqual(sanitize_report_body(report), report)

    def test_orchestration_layer_details_are_internal_references(self) -> None:
        for leak in (
            "父任务的数据计划里，行情预取的标的列表为空",
            "行情预取没有准备任何个股数据",
            "本次运行预取标的为空",
            "该维度代号为 G",
        ):
            with self.subTest(leak=leak):
                self.assertTrue(report_body_contains_internal_reference(leak))
                report = f"# 结论\n正常分析。\n{leak}\n继续观察。"
                self.assertEqual(
                    sanitize_report_body(report), "# 结论\n正常分析。\n继续观察。"
                )

    def test_dimension_codes_are_left_to_the_internal_assembler(self) -> None:
        # guide 模块标签自带代号，覆盖率按标签精确匹配；共享净化层不得改写
        # 代号，否则正常报告会掉覆盖率。代号只在内部装配渲染处清理。
        for keep in (
            "J 情景推演需以估值分位为输入",
            "## A 数据基准与分析边界",
            "## D 行情、技术与交易特征",
        ):
            with self.subTest(keep=keep):
                self.assertFalse(report_body_contains_internal_reference(keep))
                self.assertEqual(sanitize_report_body(keep), keep)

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

    def test_business_prefetch_prose_is_not_deleted(self) -> None:
        keep = "机构提前预取年报行情，相关标的走强。"
        self.assertFalse(report_body_contains_internal_reference(keep))
        self.assertEqual(sanitize_report_body(keep), keep)
        report = f"# 结论\n{keep}\n继续观察。"
        self.assertEqual(sanitize_report_body(report), report)

    def test_snapshot_and_endpoint_replacements_are_precise(self) -> None:
        self.assertEqual(
            apply_report_body_replacements("因子快照显示 PE 12"),
            "因子读数显示 PE 12",
        )
        self.assertEqual(
            apply_report_body_replacements("市场日度快照已更新"),
            "市场日度数据已更新",
        )
        self.assertEqual(
            apply_report_body_replacements("快照数据显示主力净流入 1.2 亿"),
            "读数显示主力净流入 1.2 亿",
        )
        self.assertEqual(
            apply_report_body_replacements("快照读已对齐"),
            "读数已对齐",
        )
        self.assertEqual(
            apply_report_body_replacements("因子值端点返回 12"),
            "因子数据返回 12",
        )
        self.assertEqual(
            apply_report_body_replacements("访问 API端点 失败"),
            "访问 数据接口 失败",
        )
        endpoint_business = "收益率曲线两端点走阔，端点效应升温。"
        self.assertEqual(
            apply_report_body_replacements(endpoint_business), endpoint_business
        )
        self.assertNotIn(
            "两数据接口", apply_report_body_replacements(endpoint_business)
        )
        snapshot_business = "盘后持仓快照显示仓位 8%。"
        self.assertEqual(
            apply_report_body_replacements(snapshot_business), snapshot_business
        )
        self.assertEqual(sanitize_report_body(snapshot_business), snapshot_business)


class ResearchContractTests(unittest.TestCase):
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

    def test_detect_asset_types_has_no_financial_research_fallback(self) -> None:
        self.assertEqual(
            detect_asset_types("分析贵州茅台的投资价值和风险"),
            (),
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

    def test_rule_contract_extracts_dimensions_without_preset_indicators(self) -> None:
        prompt = "分析恒生电子 600570，按 ALPHA(13)/BETA(47) 上穿+偏多确认给结论"
        contract = extract_structured_rule_contract(prompt)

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
        self.assertTrue(contract["applicable"])
        self.assertEqual(len(contract["dimensions"]), 4)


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
