# -*- coding: utf-8 -*-
# pylint: disable=missing-function-docstring,wrong-import-position
"""自动化政策：谱字段、规划门槛、失败语义、熔断。"""
from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

_db = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
_db.close()
os.environ.setdefault("DB_PATH", _db.name)
os.environ.setdefault("MYFUND_AGIM_ENABLED", "0")
os.environ.setdefault("MYFUND_SCHEDULER_ENABLED", "0")

import app.scheduler as sched  # noqa: E402
from app.automation_policy import (  # noqa: E402
    AUTOMATION_CHILD_DENIED_TOOLS,
    AUTOMATION_CHILD_INDEX_TOOLS,
    AUTOMATION_PROMPT_FETCH_TOOLS,
    AUTOMATION_TOOL_GROUPS,
    DATA_UNAVAILABLE,
    IFUND_READONLY_AUTOMATION_TOOLS,
    ai_explain_on_fail,
    allows_llm_track,
    automation_parent_tools_for,
    automation_tool_group_metadata,
    budget_for_emit,
    child_tools_for,
    executor_data_hint,
    executor_tools_for,
    filter_executor_tools,
    format_failed_notify,
    format_script_fail_error,
    is_upstream_error,
    is_news_dimension,
    news_empty_conclusion_lacks_web_evidence,
    news_lacks_dual_source_evidence,
    orchestration_contract_ready,
    plan_is_ready,
    plan_lint,
    report_writer_tools_for,
    requires_task_package,
    resolve_spectrum,
    sanitize_fix_params,
)
from app.scheduler import record_tick_result, reset_breaker_for_tests  # noqa: E402


class SpectrumPolicyTests(unittest.TestCase):
    @staticmethod
    def _lint_task(**overrides):
        draft = {
            "objective": {"value": "跟踪茅台盈利变化"},
            "scope": {
                "included": {"value": ["贵州茅台盈利与预测"]},
                "excluded": {"value": ["其他公司"]},
            },
            "dimensions": {"required": [{"question": "最新盈利预测及其变动依据是什么？"}]},
            "data_requirements": [{"value": "财务数据与机构预测，注明日期"}],
            "unresolved": [],
        }
        draft.update(overrides)
        return {"creator_task_draft": draft}

    def test_plan_lint_accepts_specific_contract(self):
        result = plan_lint(self._lint_task())

        self.assertTrue(result["ok"])
        self.assertEqual(result["reasons"], [])

    def test_plan_lint_accepts_self_contained_verifiable_dimension(self):
        result = plan_lint(
            self._lint_task(
                scope={"included": {"value": []}, "excluded": {"value": []}},
                dimensions={
                    "required": [
                        {
                            "question": (
                                "比较茅台本期与上期盈利预测的数值、发布日期及来源差异？"
                            )
                        }
                    ]
                },
                data_requirements=[],
            )
        )

        self.assertTrue(result["ok"], result["reasons"])
        self.assertTrue(result["dimension_assessments"][0]["related"])
        self.assertTrue(result["dimension_assessments"][0]["verifiable"])

    def test_plan_lint_rejects_generic_and_objective_copy_questions(self):
        generic = plan_lint(
            self._lint_task(
                dimensions={
                    "required": [
                        {
                            "question": "关于『跟踪茅台盈利变化』，当前证据支持的核心结论是什么？"
                        }
                    ]
                }
            )
        )
        copied = plan_lint(
            self._lint_task(
                dimensions={"required": [{"question": "跟踪茅台盈利变化需要核验哪些证据？"}]}
            )
        )

        self.assertFalse(generic["ok"])
        self.assertTrue(any("万金油" in reason for reason in generic["reasons"]))
        self.assertTrue(
            any("objective 全文" in reason for reason in generic["reasons"])
        )
        self.assertFalse(copied["ok"])
        self.assertTrue(any("objective 全文" in reason for reason in copied["reasons"]))

    def test_plan_lint_rejects_missing_data_scope_and_blocking_unresolved(self):
        result = plan_lint(
            self._lint_task(
                scope={"included": {"value": []}, "excluded": {"value": []}},
                dimensions={"required": []},
                data_requirements=[],
                unresolved=[
                    {"field": "$", "reason": "creator JSON 格式错误", "blocking": True}
                ],
            )
        )

        self.assertFalse(result["ok"])
        self.assertTrue(
            any(
                reason.startswith("required_dimensions:")
                for reason in result["reasons"]
            )
        )
        self.assertTrue(
            any(reason.startswith("scope:") for reason in result["reasons"])
        )
        self.assertTrue(
            any(reason.startswith("data_requirements:") for reason in result["reasons"])
        )
        self.assertTrue(any("blocking" in reason for reason in result["reasons"]))

    def test_type_aliases(self):
        spec = resolve_spectrum(None, {"task_type": "W3_CONDITION"})
        self.assertEqual(spec["emit"], "harness_rewrite")
        self.assertEqual(spec["fetch"], "none")
        self.assertFalse(requires_task_package("W3_CONDITION"))
        self.assertTrue(allows_llm_track("W3_CONDITION"))
        self.assertTrue(allows_llm_track("W2_WATCH_REASON"))
        self.assertFalse(requires_task_package("W2_WATCH_REASON"))

    def test_pkg_spectrum_overrides_emit(self):
        spec = resolve_spectrum(
            {"spectrum": {"emit": "always_report"}},
            {"task_type": "W3_CONDITION"},
        )
        self.assertEqual(spec["emit"], "always_report")
        self.assertEqual(spec["fetch"], "none")

    def test_plan_ready(self):
        self.assertTrue(plan_is_ready({"planned": True}, "W3_CONDITION"))
        self.assertFalse(plan_is_ready({"planned": False, "reason": "exists"}, "W3"))
        self.assertFalse(
            plan_is_ready({"planned": False, "reason": "harness"}, "W2_WATCH_REASON")
        )
        self.assertFalse(
            plan_is_ready({"planned": False, "reason": "missing_params"}, "W3_CONDITION")
        )
        self.assertFalse(plan_is_ready({"ok": True}, "W6_SCHEDULED_REPORT"))

    def test_bare_message_is_not_a_news_dimension(self):
        self.assertFalse(is_news_dimension("资金消息"))
        self.assertFalse(is_news_dimension("没有消息"))
        self.assertTrue(is_news_dimension("运行日当天有哪些金银新闻？"))
        self.assertTrue(is_news_dimension("公告、消息与催化剂"))
        self.assertTrue(is_news_dimension("news"))

    def test_news_claims_require_dual_source_families(self):
        dimensions = ["运行日当天有哪些金银新闻？"]
        self.assertTrue(
            news_lacks_dual_source_evidence(
                dimensions,
                "金价上涨，内部快讯已更新。",
                ["news", "ths_flash"],
                covered_dimensions=dimensions,
            )
        )
        self.assertTrue(
            news_lacks_dual_source_evidence(
                dimensions,
                "公开网页称金价上涨。",
                ["https://example.test/news/1"],
                covered_dimensions=dimensions,
            )
        )
        self.assertTrue(
            news_lacks_dual_source_evidence(
                dimensions,
                "单条证据同时声称调用内部与外部来源。",
                ["news web_search"],
                covered_dimensions=dimensions,
            )
        )
        self.assertFalse(
            news_lacks_dual_source_evidence(
                dimensions,
                "金价上涨，内部快讯与公开网页均已核验。",
                ["news", "web_search", "https://example.test/news"],
                covered_dimensions=dimensions,
            )
        )
        self.assertFalse(
            news_lacks_dual_source_evidence(
                dimensions,
                "内部快讯源停滞，当日无金银新闻",
                ["news"],
                covered_dimensions=dimensions,
            )
        )
        self.assertFalse(
            news_lacks_dual_source_evidence(
                dimensions,
                "金价上涨",
                ["news"],
                covered_dimensions=["估值"],
            )
        )

    def test_tool_group_metadata_matches_child_group_definitions(self):
        enabled = {name: True for name in AUTOMATION_TOOL_GROUPS}
        enabled["market_quotes"] = False

        metadata = automation_tool_group_metadata(enabled)

        self.assertEqual(
            [(item["name"], tuple(item["members"])) for item in metadata],
            list(AUTOMATION_TOOL_GROUPS.items()),
        )
        self.assertFalse(
            next(item for item in metadata if item["name"] == "market_quotes")[
                "enabled"
            ]
        )
        self.assertTrue(all(item["description"] for item in metadata))
        self.assertIn(
            "双源",
            next(item for item in metadata if item["name"] == "general_data_web")[
                "description"
            ],
        )

    def test_empty_pipeline_contract_gate(self):
        self.assertFalse(
            orchestration_contract_ready(
                {"prompt": "", "description": "", "name": ""},
                {"pipeline": []},
            )["ok"]
        )
        self.assertTrue(
            orchestration_contract_ready(
                {"prompt": "", "description": "每日解读"},
                {"pipeline": []},
            )["ok"]
        )
        self.assertTrue(
            orchestration_contract_ready(
                {"prompt": "盯住贵州茅台护城河"}, {"pipeline": []}
            )["ok"]
        )
        self.assertTrue(
            orchestration_contract_ready(
                {},
                {
                    "pipeline": [],
                    "required_dimensions": ["最近五日方向如何？"],
                },
            )["ok"]
        )

    def test_empty_news_conclusion_requires_web_evidence(self):
        dimensions = ["运行日当天有哪些金银新闻？"]

        self.assertTrue(
            news_empty_conclusion_lacks_web_evidence(
                dimensions,
                "内部快讯源停滞，当日无金银新闻",
                ["news", "ths_flash"],
            )
        )
        self.assertFalse(
            news_empty_conclusion_lacks_web_evidence(
                dimensions,
                "内部快讯源停滞，当日无金银新闻",
                ["news", "web_search", "https://example.test/news"],
            )
        )
        self.assertFalse(
            news_empty_conclusion_lacks_web_evidence(
                ["当前估值是多少？"],
                "当日无变化",
                ["internal_data"],
            )
        )

    def test_ai_explain_default_off(self):
        self.assertFalse(ai_explain_on_fail({}, {}))
        self.assertTrue(
            ai_explain_on_fail({}, {"params": {"ai_explain_on_fail": True}})
        )

    def test_budgets(self):
        self.assertEqual(budget_for_emit("silent_if_miss"), (30.0, None))
        timeout, iters = budget_for_emit("harness_rewrite")
        self.assertIsNone(timeout)
        self.assertIsNone(iters)

    def test_fail_copy(self):
        err = format_script_fail_error("fetch_quote.py", "行情接口超时", fallback_tried=True)
        self.assertTrue(err.startswith(DATA_UNAVAILABLE))
        self.assertIn("备用源降级也失败", err)
        self.assertTrue(is_upstream_error(err))
        self.assertIn("任务执行失败", format_failed_notify("boom"))

    def test_executor_tool_tiers(self):
        # 有无快照、润色/提示词轨共用只读取数面：快照为主，策略需要时补数
        for kwargs in (
            {},
            {"has_snapshot": True},
            {"polish": True},
            {"prompt_track": True},
            {"has_snapshot": True, "fetch": "quote"},
        ):
            tools = executor_tools_for(**kwargs)
            self.assertEqual(
                tools, [*AUTOMATION_PROMPT_FETCH_TOOLS, "dispatch_subagent"]
            )
            self.assertIn("read_run_file", tools)
            self.assertIn("read_snapshot_file", tools)
            self.assertIn("quote_a_realtime", tools)
            self.assertIn("news", tools)
            self.assertIn("fina_indicator", tools)
            self.assertIn("fin_data_query", tools)
            self.assertIn("web_search", tools)
            self.assertIn("web_fetch", tools)
            self.assertIn("list_skills", tools)
            self.assertIn("read_skill", tools)
            self.assertNotIn("ask_user", tools)
            self.assertNotIn("propose_task", tools)

    def test_child_reads_only_materialized_run_files(self):
        tools = child_tools_for()
        self.assertIn("read_run_file", tools)
        self.assertNotIn("read_snapshot_file", tools)
        for name in AUTOMATION_CHILD_INDEX_TOOLS:
            self.assertIn(name, tools)
        self.assertIn("web_search", tools)
        self.assertIn("web_fetch", tools)
        for name in AUTOMATION_CHILD_DENIED_TOOLS:
            self.assertNotIn(name, tools)
        self.assertEqual(
            filter_executor_tools(
                list(AUTOMATION_CHILD_INDEX_TOOLS)
                + list(AUTOMATION_CHILD_DENIED_TOOLS)
            ),
            list(AUTOMATION_CHILD_INDEX_TOOLS),
        )

    def test_child_general_web_respects_db_group_switch(self):
        tools = child_tools_for({"general_data_web": False})
        self.assertNotIn("fin_data_catalog", tools)
        self.assertNotIn("data_index_search", tools)
        self.assertNotIn("fin_data_query", tools)
        self.assertNotIn("web_search", tools)
        self.assertNotIn("web_fetch", tools)

    def test_main_report_writer_surface_is_read_only_and_complete(self):
        tools = report_writer_tools_for()

        for name in (
            "load_analysis_guide",
            "fin_data_query",
            "moneyflow",
            "news",
            "web_search",
            "web_fetch",
        ):
            self.assertIn(name, tools)
        for name in (*AUTOMATION_CHILD_DENIED_TOOLS, "ifund_ai_analyze"):
            self.assertNotIn(name, tools)
        self.assertIn("dispatch_subagent", automation_parent_tools_for())

    def test_child_ifund_tools_follow_funds_switch_and_exclude_writer(self):
        enabled = child_tools_for({"funds_etf": True})
        for name in IFUND_READONLY_AUTOMATION_TOOLS:
            self.assertIn(name, enabled)
        self.assertNotIn("ifund_ai_analyze", enabled)
        self.assertEqual(
            filter_executor_tools(["ifund_ai_analyze"], {"funds_etf": True}), []
        )

        disabled = child_tools_for({"funds_etf": False})
        for name in IFUND_READONLY_AUTOMATION_TOOLS:
            self.assertNotIn(name, disabled)

    def test_executor_data_hint_paths(self):
        with_snap = executor_data_hint(has_snapshot=True, fetch="quote")
        self.assertIn("以快照为主", with_snap)
        self.assertIn("补取", with_snap)
        self.assertIn("fetch=quote", with_snap)
        no_snap = executor_data_hint(has_snapshot=False, fetch="funds")
        self.assertIn("无预取快照", no_snap)
        self.assertIn("直接按策略取数", no_snap)
        self.assertIn("fetch=funds", no_snap)

    def test_sanitize_params_drops_unknown(self):
        out = sanitize_fix_params(
            {"symbol": "600519", "rm": "-rf", "threshold": 10},
            {"symbol": "000001"},
        )
        self.assertEqual(out["symbol"], "600519")
        self.assertEqual(out["threshold"], 10)
        self.assertNotIn("rm", out)

    def test_sanitize_params_prefers_package_declaration(self):
        out = sanitize_fix_params(
            {"custom_window": 12, "threshold": 10, "rm": "-rf"},
            {"custom_window": 5},
            package={
                "parameter_schema": {"allowed_params": ["custom_window"]}
            },
        )

        self.assertEqual(out, {"custom_window": 12})

    def test_empty_package_declaration_allows_no_param_updates(self):
        out = sanitize_fix_params(
            {"threshold": 10},
            package={"allowed_params": []},
        )

        self.assertEqual(out, {})


class BreakerTests(unittest.TestCase):
    def setUp(self):
        reset_breaker_for_tests()
        sched.config.AUTOMATION_BREAKER_FAILS = 2
        sched.config.AUTOMATION_BREAKER_COOLDOWN_SEC = 60

    def tearDown(self):
        reset_breaker_for_tests()

    def test_opens_after_upstream_failures(self):
        record_tick_result({"status": "failed", "error": "数据源不可用（x）"})
        self.assertFalse(sched.breaker_is_open())
        record_tick_result({"status": "failed", "error": "行情接口超时"})
        self.assertTrue(sched.breaker_is_open())

    def test_success_resets(self):
        record_tick_result({"status": "failed", "error": "数据源不可用"})
        record_tick_result({"status": "silent"})
        self.assertFalse(sched.breaker_is_open())

    def test_completed_and_storage_success_reset(self):
        record_tick_result({"status": "failed", "error": "数据源不可用"})
        record_tick_result({"status": "completed"})
        self.assertFalse(sched.breaker_is_open())
        record_tick_result({"status": "failed", "error": "行情接口超时"})
        record_tick_result({"status": "failed", "error": "数据源不可用"})
        self.assertTrue(sched.breaker_is_open())
        record_tick_result({"status": "partial", "storage_status": "success"})
        self.assertFalse(sched.breaker_is_open())

    def test_users_are_isolated(self):
        record_tick_result({"status": "failed", "error": "数据源不可用"}, user_id=1)
        record_tick_result({"status": "failed", "error": "行情接口超时"}, user_id=1)
        self.assertTrue(sched.breaker_is_open(1))
        self.assertFalse(sched.breaker_is_open(2))
        record_tick_result({"status": "completed"}, user_id=2)
        self.assertTrue(sched.breaker_is_open(1))
        record_tick_result({"status": "completed"}, user_id=1)
        self.assertFalse(sched.breaker_is_open(1))

    def test_cooldown_expiry_clears_failures(self):
        clock = {"t": 100.0}

        def mono():
            return clock["t"]

        with patch("app.scheduler.time.monotonic", side_effect=mono):
            record_tick_result({"status": "failed", "error": "数据源不可用"})
            record_tick_result({"status": "failed", "error": "行情接口超时"})
            self.assertTrue(sched.breaker_is_open())
            clock["t"] = 161.0
            self.assertFalse(sched.breaker_is_open())
            record_tick_result({"status": "failed", "error": "数据源不可用"})
            self.assertFalse(sched.breaker_is_open())


if __name__ == "__main__":
    unittest.main()
