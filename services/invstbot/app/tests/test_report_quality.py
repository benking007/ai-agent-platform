"""Advisory report quality evaluator and persistence contracts."""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app.asset_registry import DEFAULT_REGISTRY_PATH, REGISTRY_PATH_ENV
from app.guides_files import (
    guide_report_contract,
    guide_report_modules,
    guide_report_modules_for_request,
)
from app.report_quality import (
    EVALUATOR_VERSION,
    QUALITY_DIMENSIONS,
    apply_news_freshness_notice,
    apply_warning_policy,
    assess_guide_module_coverage,
    assess_news_report_freshness,
    assess_report_dimension_coverage,
    evaluate_report_quality,
    evaluate_report_quality_safely,
    strip_process_preamble_before_heading,
)
from app.run_workspace import record_report_quality, write_run_report
from app.validation_contracts import dimension_contracts


def _materials() -> list[dict]:
    return [
        {
            "accepted_result": {
                "facts": [
                    {
                        "id": "price",
                        "kind": "quantitative_fact",
                        "statement": "贵州茅台收盘价为1500元",
                        "value": 1500,
                        "unit": "元",
                        "as_of": "2026-09-03",
                        "caliber": "收盘",
                        "source": "交易所",
                        "evidence_path": "derived/tool_outputs/quote.json",
                    },
                    {
                        "id": "pe",
                        "kind": "quantitative_fact",
                        "statement": "贵州茅台TTM市盈率为25倍",
                        "value": 25,
                        "unit": "倍",
                        "as_of": "2026-09-03",
                        "caliber": "TTM",
                        "source": "交易所",
                    },
                ]
            }
        }
    ]


def _evaluate(report: str, *, gaps=None, method="harness_llm", materials=None) -> dict:
    return evaluate_report_quality(
        report,
        "分析贵州茅台的估值与风险",
        ["估值", "风险"],
        {"skeleton": ["估值结论", "风险判断", "下一步"]},
        _materials() if materials is None else materials,
        gaps or [],
        method,
    )


class ReportQualityRuleTests(unittest.TestCase):
    def test_guide_parser_accepts_maintained_non_letter_module_ids(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            path = Path(tmpdir) / "CUSTOM_GUIDE.md"
            path.write_text(
                "# 自定义\n\n## 2. 输出结构\n\n"
                "### X9：Alpha 证据\nAlpha 指标。\n\n"
                "### Z20：Delta 风险\nDelta 压力。\n\n"
                "## 3. 附录\n\n### 3.1 非报告章节\n",
                encoding="utf-8",
            )
            manifest = json.loads(DEFAULT_REGISTRY_PATH.read_text(encoding="utf-8"))
            manifest["asset_types"].append(
                {
                    "name": "custom",
                    "label": "Custom",
                    "guide": {"status": "guide", "file": path.name},
                    "recognition": {"keywords": ["Custom"], "patterns": []},
                }
            )
            manifest_path = Path(tmpdir) / "asset_registry.json"
            manifest_path.write_text(
                json.dumps(manifest, ensure_ascii=False), encoding="utf-8"
            )
            with (
                patch.dict(os.environ, {REGISTRY_PATH_ENV: str(manifest_path)}),
                patch("app.guides_files.GUIDES_DIR", Path(tmpdir)),
            ):
                contract = guide_report_contract("custom")
                selected = guide_report_modules_for_request(
                    "custom", "请分析 Delta 压力"
                )

        self.assertEqual(contract["status"], "guide")
        self.assertEqual(
            [item["module_id"] for item in contract["modules"]], ["X9", "Z20"]
        )
        self.assertEqual([item["module_id"] for item in selected], ["Z20"])

    def test_guide_modules_are_parsed_from_the_current_output_section(self):
        stock_modules = guide_report_modules("stock")
        fund_modules = guide_report_modules("fund")

        self.assertEqual(stock_modules[0]["title"], "数据基准与分析边界")
        self.assertIn("C1", {item["module_id"] for item in stock_modules})
        self.assertEqual(fund_modules[-1]["title"], "基金经理与管理人")
        self.assertEqual(guide_report_modules("not-configured"), [])

    def test_guide_coverage_separates_covered_and_disclosed_missing_modules(self):
        modules = guide_report_modules("stock")
        report = """# 个股分析

## 估值分析
当前市盈率需要结合历史分位判断，估值处于中性区间。

## 资金、筹码与持仓
两融和资金流显示交易分歧仍大。

## 公告、消息与催化剂
最新公告构成后续催化剂观察项。

## 公司指引与一致预期
一致预期数据尚缺，暂不据此给出目标价判断。
"""

        coverage = assess_guide_module_coverage(report, modules)

        covered_ids = {item["module_id"] for item in coverage["covered_modules"]}
        disclosed_ids = {
            item["module_id"] for item in coverage["disclosed_missing_modules"]
        }
        self.assertTrue({"E", "G", "H"}.issubset(covered_ids))
        self.assertIn("I", disclosed_ids)
        self.assertLess(coverage["score"], coverage["accountability_score"])
        self.assertTrue(coverage["unaccounted_modules"])

    def test_h2_module_dash_subtitle_counts_body_under_each_heading(self):
        modules = guide_report_modules("stock")
        required = [item for item in modules if item.get("required") is not False]
        report = "\n".join(
            f"## 模块 {item['module_id']}——{item['title']}\n\n"
            "- 已核对公开口径\n"
            "- 当前判断保持中性\n"
            for item in required
        )

        coverage = assess_guide_module_coverage(report, modules)

        self.assertEqual(coverage["unaccounted_modules"], [])
        self.assertEqual(
            {item["module_id"] for item in coverage["covered_modules"]},
            {item["module_id"] for item in required},
        )

    def test_missing_module_stays_unaccounted(self):
        modules = guide_report_modules("stock")
        required = [item for item in modules if item.get("required") is not False]
        missing = next(item for item in required if item["module_id"] == "J")
        report = "\n".join(
            f"## 模块 {item['module_id']}——{item['title']}\n\n"
            "公开信息已核对，当前判断保持中性，并说明统计口径。\n"
            for item in required
            if item is not missing
        )

        coverage = assess_guide_module_coverage(report, modules)
        unaccounted_ids = {
            item["module_id"] for item in coverage["unaccounted_modules"]
        }

        self.assertIn("J", unaccounted_ids)
        self.assertNotIn(
            "J", {item["module_id"] for item in coverage["covered_modules"]}
        )
        self.assertNotIn(
            "J",
            {item["module_id"] for item in coverage["disclosed_missing_modules"]},
        )

    def test_empty_h2_module_section_stays_unaccounted(self):
        module = next(
            item
            for item in guide_report_modules("stock")
            if item["module_id"] == "E"
        )
        report = "## 模块 E——估值\n\n## 其他\n这段正文只谈天气，没有对应章节内容。\n"

        coverage = assess_guide_module_coverage(report, [module])

        self.assertEqual(
            [item["module_id"] for item in coverage["unaccounted_modules"]],
            ["E"],
        )
        self.assertEqual(coverage["covered_modules"], [])

    def test_gap_under_h2_module_heading_is_disclosed(self):
        module = next(
            item
            for item in guide_report_modules("stock")
            if item["module_id"] == "I"
        )
        report = "## 模块 I——副标题\n\n数据不足，暂无法给出该模块判断。\n"

        coverage = assess_guide_module_coverage(report, [module])

        self.assertEqual(
            [item["module_id"] for item in coverage["disclosed_missing_modules"]],
            ["I"],
        )
        self.assertEqual(coverage["unaccounted_modules"], [])
        self.assertEqual(coverage["covered_modules"], [])

    def test_a_share_heading_does_not_count_as_module_a(self):
        module = next(
            item
            for item in guide_report_modules("stock")
            if item["module_id"] == "A"
        )
        report = "## 模块 A股行情\n\n指数上涨，成交放大，判断中性。\n"

        coverage = assess_guide_module_coverage(report, [module])

        self.assertEqual(coverage["covered_modules"], [])
        self.assertEqual(
            [item["module_id"] for item in coverage["unaccounted_modules"]],
            ["A"],
        )

    def test_title_paragraph_without_heading_still_counts(self):
        module = next(
            item
            for item in guide_report_modules("stock")
            if item["module_id"] == "E"
        )
        report = "估值分析显示当前市盈率处于历史中位，比较基准为沪深300，判断中性。"

        coverage = assess_guide_module_coverage(report, [module])

        self.assertEqual(coverage["unaccounted_modules"], [])
        self.assertEqual(coverage["score"], 1.0)

    def test_news_freshness_rejects_old_news_as_current_day_fact(self):
        assessment = assess_news_report_freshness(
            "# 金银新闻\n\n据路透报道，发布时间 2026-09-05，金价出现波动。",
            run_context={"run_date": "2026-09-06"},
            task_context="第一手关于金银的新闻",
        )

        self.assertTrue(assessment["requires_partial"])
        self.assertEqual(assessment["latest_news_date"], "2026-09-05")
        marked = apply_news_freshness_notice("# 金银新闻\n正文", assessment)
        self.assertIn("数据截至 2026-09-05", marked)
        self.assertIn("当日无可核验相关新闻", marked)

    def test_news_freshness_accepts_current_day_or_audited_empty_result(self):
        current = assess_news_report_freshness(
            "# 金银新闻\n\n来源：新华社；发布时间：2026-09-06 09:30；消息：金价波动。",
            run_context={"run_date": "2026-09-06"},
            task_context="第一手关于金银的新闻",
        )
        empty = assess_news_report_freshness(
            "# 检索结果\n\n当日无相关新闻。搜索关键词：金、银；搜索来源：新华社、路透；"
            "时间窗：2026-09-06 00:00 至 18:00。",
            run_context={"run_date": "2026-09-06"},
            task_context="第一手关于金银的新闻",
        )

        self.assertFalse(current["requires_partial"])
        self.assertEqual(current["status"], "current_day_evidence")
        self.assertFalse(empty["requires_partial"])
        self.assertEqual(empty["status"], "no_current_news_declared")

    def test_run_date_header_is_not_news_publication_evidence(self):
        assessment = assess_news_report_freshness(
            "# 金银新闻\n\n运行日：2026-09-06。引用旧报道发布时间：2026-09-05。",
            run_context={"run_date": "2026-09-06"},
            task_context="金银新闻",
        )

        self.assertTrue(assessment["requires_partial"])
        self.assertEqual(assessment["latest_news_date"], "2026-09-05")

    def test_required_dimension_coverage_is_shared_with_quality_warnings(self):
        report = (
            "# ETF 对比\n\n510300近一月资金流向为净流出；159915近一月规模变化为增长。"
        )
        required = ["510300近一月资金流向", "159915近一月规模变化"]

        coverage = assess_report_dimension_coverage(report, required)
        result = evaluate_report_quality(
            report,
            "对比 510300 与 159915",
            required,
            {},
            [],
            [],
            "harness",
        )

        self.assertEqual(coverage["score"], 1.0)
        self.assertEqual(result["report_dimension_coverage"], coverage)
        structure_warnings = result["breakdown"]["structure_completeness"]["warnings"]
        self.assertFalse(
            any(
                item.startswith("missing_required_dimension:")
                for item in structure_warnings
            )
        )

    def test_required_dimension_coverage_accepts_locally_declared_alias(self):
        coverage = assess_report_dimension_coverage(
            "# 产业跟踪\n\nAIGC 产业进展正在提速，主要风险仍是算力供给。",
            ["生成式人工智能（AIGC）产业进展与风险"],
        )

        self.assertEqual(coverage["score"], 1.0)
        self.assertEqual(coverage["missing_dimensions"], [])

    def test_structured_dimension_answers_take_priority_over_text_fallback(self):
        required = ["估值判断", "主要风险"]
        contracts = dimension_contracts(required)
        report = "# 结论\n\n估值判断合理，主要风险可控。"

        structured = assess_report_dimension_coverage(
            report,
            required,
            structured_answers={
                "answers": [
                    {
                        "dimension_id": contracts[0]["id"],
                        "answer": "估值处于合理区间",
                        "status": "answered",
                    }
                ]
            },
        )
        fallback = assess_report_dimension_coverage(report, required)

        self.assertEqual(structured["matching_mode"], "structured_answers")
        self.assertEqual(structured["score"], 0.5)
        self.assertEqual(structured["missing_dimensions"], ["主要风险"])
        self.assertEqual(fallback["matching_mode"], "text_fallback")
        self.assertEqual(fallback["score"], 1.0)

    def test_dimension_limit_reports_explicit_truncation(self):
        coverage = assess_report_dimension_coverage(
            "# 结论\n\n维度一与维度二均已回答。",
            ["维度一", "维度二", "维度三"],
            dimension_limit=2,
        )

        self.assertTrue(coverage["truncated"])
        self.assertEqual(coverage["truncation"]["input_count"], 3)
        self.assertEqual(coverage["truncation"]["discarded"], 1)

    def test_contract_driven_structure_does_not_require_default_sections(self):
        report = """# 贵州茅台估值与风险

## 估值结论
估值事实已核验。

## 风险判断
风险判断有证据边界。

## 下一步
建议继续跟踪。
"""
        result = _evaluate(report)

        structure = result["breakdown"]["structure_completeness"]
        self.assertEqual(structure["score"], 15)
        self.assertEqual(structure["warnings"], [])
        self.assertNotIn("核心结论", report)
        self.assertNotIn("关键依据", report)

    def test_data_traceability_metadata_table_and_repetition(self):
        good = """# 贵州茅台估值与风险

## 估值结论
| 时点 | 指标 | 数值 | 口径与来源 |
| --- | --- | ---: | --- |
| 2026年9月3日 | 收盘价 | 1500元 | 收盘，交易所 |
| 2026年9月3日 | 市盈率 | 25倍 | TTM，交易所 |

## 风险判断
风险需结合盈利变化判断。

## 下一步
建议跟踪盈利数据；若盈利预测下调则本判断失效。
"""
        bad = """# 贵州茅台估值与风险

## 估值结论
价格为9999，市盈率888，预计涨幅77%。
价格为9999，市盈率888，预计涨幅77%。

## 风险判断
继续观察。

## 下一步
继续观察。
"""

        good_result = _evaluate(good)
        bad_result = _evaluate(bad)
        good_data = good_result["breakdown"]["data_presentation"]
        bad_data = bad_result["breakdown"]["data_presentation"]

        self.assertGreater(good_data["score"], bad_data["score"])
        self.assertNotIn("numeric_traceability_low:0%", good_data["warnings"])
        self.assertIn("numeric_traceability_low:0%", bad_data["warnings"])
        self.assertTrue(
            any("repeated_content" in item for item in bad_data["warnings"])
        )

    def test_bottom_line_requires_layering_and_inference_boundaries(self):
        report = """# 贵州茅台估值与风险

## 估值结论
预计必然上涨，毫无风险，未触发任何风险。

## 风险判断
可以确认不存在问题。

## 下一步
无需处理。
"""
        result = _evaluate(
            report,
            gaps=[{"dimension": "风险", "description": "风险数据缺口"}],
        )
        bottom = result["breakdown"]["bottom_line_compliance"]

        self.assertLess(bottom["score"], 10)
        self.assertIn("inference_missing_basis", bottom["warnings"])
        self.assertIn("inference_missing_confidence", bottom["warnings"])
        self.assertIn("inference_missing_invalidation", bottom["warnings"])
        self.assertIn("gap_written_as_negative_fact", bottom["warnings"])
        self.assertIn(
            "report_may_conflict_with_accepted_gate_material", bottom["warnings"]
        )

    def test_internal_leak_or_process_preamble_zeros_only_audit_dimension(self):
        report = """让我先整理。数据已确认，现在撰写报告。

# 贵州茅台估值与风险
child_01 的 evidence_path 指向 children/round_01/child_01/derived/result.json。
"""
        result = _evaluate(report)
        audit = result["breakdown"]["leakage_and_process_preamble"]

        self.assertEqual(audit["score"], 0)
        self.assertIn("process_preamble", audit["warnings"])
        self.assertTrue(
            any(item.startswith("internal_audit_leak") for item in audit["warnings"])
        )
        self.assertTrue(result["advisory_only"])

    def test_factor_injection_hint_triggers_internal_audit_warning(self):
        for leak in (
            "【因子建议】检测到你可能在问…",
            "【#因子路由提示】检测到因子。",
            "【全市场筛选提示】检测到筛选意图。",
            "信号 禁止请求 回显全市场因子长表",
        ):
            with self.subTest(leak=leak):
                result = _evaluate(f"# 贵州茅台估值与风险\n{leak}\n")
                audit = result["breakdown"]["leakage_and_process_preamble"]
                self.assertEqual(audit["score"], 0)
                self.assertIn(
                    "internal_audit_leak:factor_injection_hint", audit["warnings"]
                )
                self.assertTrue(result["advisory_only"])

    def test_normal_factor_prose_does_not_trigger_injection_warning(self):
        report = (
            "# 贵州茅台估值与风险\n结合动量与估值因子建议分开评估。该因子回显在图表中。"
        )
        audit = _evaluate(report)["breakdown"]["leakage_and_process_preamble"]
        self.assertNotIn("internal_audit_leak:factor_injection_hint", audit["warnings"])

    def test_process_preamble_detection_and_publish_cleanup_share_boundary(self):
        report = (
            "确认运行日 2026-09-06 为周日，材料已足够成稿。"
            "让我确认一下行情数据时点。\n\n"
            "材料充分，直接撰写报告。\n\n"
            "# 金银市场早报\n\n"
            "| 品种 | 收盘价 |\n|---|---|\n| 伦敦金 | 4430.96 |\n\n"
            "> 说明：数据截至上一交易日。"
        )

        flagged = _evaluate(report)["breakdown"]["leakage_and_process_preamble"]
        cleaned = strip_process_preamble_before_heading(report)
        cleaned_audit = _evaluate(cleaned)["breakdown"]["leakage_and_process_preamble"]

        self.assertIn("process_preamble", flagged["warnings"])
        self.assertTrue(cleaned.startswith("# 金银市场早报"))
        self.assertNotIn("process_preamble", cleaned_audit["warnings"])
        self.assertIn("| 品种 | 收盘价 |", cleaned)
        self.assertIn("> 说明：数据截至上一交易日。", cleaned)

    def test_topic_alignment_rewards_title_opening_ending_and_dimensions(self):
        aligned = """# 贵州茅台估值与风险

贵州茅台估值需结合盈利，风险来自需求变化。

## 估值结论
估值处于观察区间。

## 风险判断
风险仍需跟踪。

## 下一步
继续核验贵州茅台估值与风险。
"""
        polluted = """# 原油运输周报

这是另一个任务，与消费白酒无关。

## 下一步
继续观察航运。
"""

        aligned_score = _evaluate(aligned)["breakdown"]["topic_alignment"]["score"]
        polluted_result = _evaluate(polluted)["breakdown"]["topic_alignment"]

        self.assertEqual(aligned_score, 15)
        self.assertLess(polluted_result["score"], aligned_score)
        self.assertIn("unrelated_task_pollution", polluted_result["warnings"])

    def test_topic_alignment_uses_task_definition_and_local_aliases(self):
        task_context = {
            "name": "金银市场早报",
            "description": "主题为金银市场（黄金/白银）",
            "prompt": (
                "- **目标**：每日输出金银市场早报\n"
                "- **主题**：金银市场（黄金/白银）\n\n"
                "## 汇报指引\n"
                "反模式示例：『要回答的问题』『粗体标签』『置信度中低』。"
            ),
        }
        required = [
            (
                "运行日当天（截至 08:20）有哪些与金银直接相关的第一手快讯？"
                "逐条给出时间、来源与要点"
            )
        ]
        report = """# 金银市场早报（2026-09-06）

截至 08:20，黄金与白银当日无第一手快讯，以下说明检索依据。

## 检索结果
时间窗为运行日 00:00 至 08:20；来源为两个独立资讯流，均未发现直接相关消息。

## 后续观察
休市场景下不以旧闻充数；待开盘后观察现货黄金能否收复 4370 关口。
"""

        result = evaluate_report_quality(
            report,
            task_context,
            required,
            {},
            [],
            [],
            "harness_llm",
        )

        self.assertEqual(result["breakdown"]["topic_alignment"]["score"], 15)
        self.assertEqual(result["breakdown"]["topic_alignment"]["warnings"], [])
        self.assertEqual(result["report_dimension_coverage"]["score"], 1.0)

    def test_configured_band_thresholds_change_quality_band(self):
        report = "# 结论\n\n黄金震荡。\n\n## 风险\n\n关注波动风险。"
        baseline = evaluate_report_quality(
            report, "分析黄金", ["价格", "风险"], {}, [], [], "harness_llm"
        )
        score = baseline["quality_score"]
        configured = evaluate_report_quality(
            report,
            "分析黄金",
            ["价格", "风险"],
            {},
            [],
            [],
            "harness_llm",
            warn_below=min(100, score + 1),
            observe_below=100,
        )

        self.assertEqual(configured["band"], "warn")
        self.assertEqual(configured["thresholds"]["quality_warn_below"], score + 1)

        advisory_only = evaluate_report_quality(
            report,
            "分析黄金",
            ["价格", "风险"],
            {},
            [],
            [],
            "harness_llm",
            warn_below=0,
            observe_below=0,
        )
        self.assertEqual(apply_warning_policy(advisory_only)["band"], "pass")

    def test_topic_alignment_keeps_true_cross_topic_report_low(self):
        result = evaluate_report_quality(
            """# 债券市场日报

十年期国债收益率下行，期限利差收窄。

## 策略判断
组合应拉长久期，并跟踪信用利差。
""",
            {
                "title": "星海科技股票分析",
                "description": "评估星海科技的盈利质量与股价风险",
            },
            ["星海科技的盈利与风险"],
            {},
            [],
            [],
            "harness_llm",
        )
        topic = result["breakdown"]["topic_alignment"]

        self.assertLessEqual(topic["score"], 2)
        self.assertIn("core_topic_missing_from_title", topic["warnings"])
        self.assertIn("core_topic_weak_overall", topic["warnings"])
        self.assertIn("topic_required_dimension_coverage:0%", topic["warnings"])

    def test_verification_task_gets_full_actionability_from_conclusion(self):
        report = """# 净值核对

## 核验结果
核对结论：基金净值与来源数据一致。
"""
        result = evaluate_report_quality(
            report,
            "核对基金净值是否一致",
            ["净值"],
            {},
            [],
            [],
            "scripts_runner_reduced",
        )

        self.assertEqual(result["task_class"], "verification")
        self.assertEqual(result["breakdown"]["actionability"]["score"], 10)

    def test_emergency_partial_uses_separate_baseline(self):
        report = """# 贵州茅台估值与风险部分报告

## 估值结论
尚不确定：当前数据不足，不能据此确认估值与风险。

## 风险判断
本结论仅限当前材料，新增财报后需重新判断。

## 下一步
下一步补充交易所收盘价和盈利数据后重新核验。
"""
        result = _evaluate(
            report,
            gaps=[{"dimension": "估值", "description": "估值数据缺口"}],
            method="emergency",
            materials=[],
        )

        self.assertEqual(result["baseline"], "emergency_partial")
        self.assertEqual(result["breakdown"]["data_presentation"]["score"], 20)
        self.assertEqual(result["breakdown"]["actionability"]["score"], 10)

    def test_safe_boundary_turns_exception_and_timeout_into_null_score(self):
        with patch(
            "app.report_quality.evaluate_report_quality",
            side_effect=RuntimeError("boom"),
        ):
            failed = evaluate_report_quality_safely(
                "report", "goal", [], {}, [], [], "x"
            )

        timed_out = evaluate_report_quality_safely(
            "# report\nbody", "goal", [], {}, [], [], "x", timeout_seconds=0
        )

        self.assertIsNone(failed["quality_score"])
        self.assertIn("evaluation_failed", failed["warning_reasons"])
        self.assertIsNone(timed_out["quality_score"])
        self.assertIn("evaluation_timeout", timed_out["warning_reasons"])

    def test_warning_policy_needs_compatible_consecutive_class(self):
        current = {
            "quality_score": 60,
            "band": "observe",
            "baseline": "full",
            "task_class": "research",
            "warning_reasons": [],
        }
        emergency_prior = {
            "quality_score": 40,
            "baseline": "emergency_partial",
            "task_class": "research",
        }
        compatible_prior = {
            "quality_score": 64,
            "baseline": "full",
            "task_class": "research",
        }

        observed = apply_warning_policy(current, [emergency_prior])
        warned = apply_warning_policy(current, [compatible_prior])

        self.assertEqual(observed["band"], "observe")
        self.assertEqual(warned["band"], "warn")
        self.assertIn("same_class_consecutive_below_65", warned["warning_reasons"])


class ReportQualityPersistenceTests(unittest.TestCase):
    def test_quality_persists_in_all_three_locations_and_report_is_unchanged(self):
        with tempfile.TemporaryDirectory(prefix="report-quality-") as tmp:
            root = Path(tmp)
            for name in ("inputs", "derived", "final"):
                (root / name).mkdir(parents=True)
            (root / "manifest.json").write_text(
                json.dumps(
                    {
                        "schema_version": 2,
                        "files": {"inputs": [], "derived": [], "final": []},
                        "final": None,
                    }
                ),
                encoding="utf-8",
            )
            quality = {
                "quality_score": 88,
                "band": "pass",
                "breakdown": {
                    name: {"score": maximum, "max": maximum, "warnings": []}
                    for name, maximum in QUALITY_DIMENSIONS.items()
                },
                "advisory_only": True,
                "evaluator_version": EVALUATOR_VERSION,
                "baseline": "full",
                "task_class": "research",
                "warning_reasons": [],
                "evaluation_context": "reduced",
            }
            report = "# 原始报告\n\n正文不含评分。\n"

            record_report_quality(
                root,
                quality,
                finalization_defaults={
                    "schema_version": 1,
                    "action": "accept",
                    "method": "scripts_runner_reduced",
                },
            )
            write_run_report(root, report)

            score_file = json.loads(
                (root / "derived/orchestration/report_quality.json").read_text(
                    encoding="utf-8"
                )
            )
            finalization = json.loads(
                (root / "derived/orchestration/finalization.json").read_text(
                    encoding="utf-8"
                )
            )
            manifest = json.loads((root / "manifest.json").read_text(encoding="utf-8"))

            self.assertEqual(score_file["quality_score"], 88)
            self.assertEqual(finalization["quality"], quality)
            self.assertEqual(manifest["final"]["quality"], quality)
            self.assertEqual(
                (root / "final/report.md").read_text(encoding="utf-8"), report
            )
            self.assertNotIn("quality_score", report)


if __name__ == "__main__":
    unittest.main()
