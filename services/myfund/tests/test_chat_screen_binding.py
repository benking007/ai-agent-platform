"""D3 chat candidate binding and continuation snapshot reuse tests."""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from app.agent_orchestrator import (
    ChatScreenStageError,
    _prepare_chat_screen_stage,
    _snapshot_sha256,
    resolve_assignment_subjects,
    run_orchestrated_chat,
)
from app.agent_runtime import AgentResult
from app.candidate_snapshot import CandidateSnapshot, read_snapshot, write_snapshot
from app.chat import (
    _active_screen_routing_decision,
    _resolve_session_mode,
    _run_chat_agent_job,
    _screen_continuation_decision,
    start_chat_job,
)
from app.chat_orchestration_planning import _normalize_chat_plan
from app.jobs import JobHandle, JobOutcome
from app.screen_flags import ScreenGateSnapshot
from app.screen_intent import (
    SCREEN_TEMPLATE_FINGERPRINTS,
    build_free_text_screen_routing_decision,
    match_free_text_screen,
)
from app.templates import get_builtin_screen_declaration

_CHAT_SCREEN_ENV = {
    "MYFUND_SCREEN_CHAT_BINDING_ENABLED": "1",
    "MYFUND_SCREEN_TASK_ALLOWLIST": "",
    "MYFUND_SCREEN_KIND_ALLOWLIST": "screen_then_analyze",
}


def _snapshot(*, run_id: str = "old-job", age_hours: int = 1) -> CandidateSnapshot:
    created_at = datetime.now(timezone.utc) - timedelta(hours=age_hours)
    return CandidateSnapshot.model_validate(
        {
            "schema_version": 1,
            "snapshot_id": f"snapshot-{run_id}",
            "run_id": run_id,
            "stage": 1,
            "kind": "screen_then_analyze",
            "as_of": "2026-09-08",
            "universe": {
                "mode": "screening",
                "asset_type": "stock",
                "symbols": [],
                "filters": {},
            },
            "conditions_ast": {
                "logic": "AND",
                "predicates": [{"field_id": "rsi", "op": "lt", "value": 30}],
            },
            "candidates": [
                {
                    "subject_key": symbol,
                    "subject_type": "asset",
                    "name": name,
                    "score": float(score),
                    "evidence": {"rank": score},
                }
                for symbol, name, score in (
                    ("600001.SH", "候选一", 3),
                    ("600002.SH", "候选二", 2),
                    ("600003.SH", "候选三", 1),
                )
            ],
            "coverage": {
                "scanned": 100,
                "matched": 3,
                "truncated": False,
                "truncated_count": 0,
                "per_predicate": [],
            },
            "created_at": created_at.isoformat().replace("+00:00", "Z"),
        }
    )


def _routing(snapshot: CandidateSnapshot) -> dict:
    return {
        "schema_version": 1,
        "intent": "screen",
        "execution_kind": "screen_then_analyze",
        "subject_type": "asset",
        "subject_scope": "candidate_ref",
        "analysis_topk": 3,
        "requested_analysis_topk": 3,
        "snapshot_action": "reuse",
        "candidate_snapshot_id": snapshot.snapshot_id,
        "candidate_snapshot_ref": (
            f"chat:{snapshot.run_id}:derived/orchestration/candidate_snapshot.json"
        ),
        "candidate_snapshot_sha256": _snapshot_sha256(snapshot),
        "candidate_snapshot_as_of": snapshot.as_of,
        "screen_request": {
            "universe": snapshot.universe,
            "conditions": {"preset": "breakout_20d"},
        },
        "reason_codes": ["screen_stage_requested"],
    }


class CandidatePlanNormalizationTests(unittest.TestCase):
    def setUp(self) -> None:
        self.snapshot = _snapshot()
        self.ref = _routing(self.snapshot)["candidate_snapshot_ref"]
        self.allocation = SimpleNamespace(
            child={"input_tokens": 100, "output_tokens": 20}
        )

    def test_asset_assignments_bind_independent_topk_and_ignore_raw_symbols(self):
        raw = json.dumps(
            {
                "tasks": [
                    {
                        "public_label": "前三",
                        "objective": "分析前三只候选",
                        "required_dimensions": ["估值"],
                        "analysis_topk": 3,
                        "symbols": ["GLOBAL-LEAK", "999999.SH"],
                    },
                    {
                        "public_label": "第一",
                        "objective": "只分析第一只候选",
                        "required_dimensions": ["风险"],
                        "analysis_topk": 1,
                        "candidate_snapshot_ref": self.ref,
                    },
                ]
            },
            ensure_ascii=False,
        )
        plan = _normalize_chat_plan(
            raw,
            self.allocation,
            {},
            candidate_snapshot=self.snapshot,
            stage_context={
                "candidate_snapshot_ref": self.ref,
                "subject_type": "asset",
                "analysis_topk": 3,
            },
        )

        self.assertEqual(plan["stage"], 2)
        self.assertEqual(plan["depends_on"], self.snapshot.snapshot_id)
        first = resolve_assignment_subjects(
            plan["tasks"][0],
            self.snapshot,
            stage_context={"candidate_snapshot_ref": self.ref},
        )
        second = resolve_assignment_subjects(
            plan["tasks"][1],
            self.snapshot,
            stage_context={"candidate_snapshot_ref": self.ref},
        )
        self.assertEqual(first["symbols"], ["600001.SH", "600002.SH", "600003.SH"])
        self.assertEqual(second["symbols"], ["600001.SH"])
        self.assertNotIn("GLOBAL-LEAK", first["symbols"])
        self.assertNotEqual(
            plan["tasks"][0]["scope_hash"], plan["tasks"][1]["scope_hash"]
        )

    def test_wrong_stage_or_snapshot_ref_is_rejected(self):
        base = {
            "public_label": "候选",
            "objective": "分析候选",
            "required_dimensions": ["估值"],
        }
        for override in (
            {"stage": 1},
            {
                "candidate_snapshot_ref": "chat:other:derived/orchestration/candidate_snapshot.json"
            },
        ):
            with self.subTest(override=override), self.assertRaises(ValueError):
                _normalize_chat_plan(
                    json.dumps({"tasks": [{**base, **override}]}, ensure_ascii=False),
                    self.allocation,
                    {},
                    candidate_snapshot=self.snapshot,
                    stage_context={
                        "candidate_snapshot_ref": self.ref,
                        "subject_type": "asset",
                        "analysis_topk": 3,
                    },
                )

    def test_sector_assignment_uses_only_deterministic_group_symbols(self):
        groups = [
            {
                "group_key": "801010",
                "group_name": "农林牧渔",
                "count": 2,
                "symbols": ["600001.SH", "600002.SH"],
            },
            {
                "group_key": "801020",
                "group_name": "采掘",
                "count": 1,
                "symbols": ["600003.SH"],
            },
        ]
        plan = _normalize_chat_plan(
            json.dumps(
                {
                    "tasks": [
                        {
                            "public_label": "农林牧渔",
                            "objective": "聚合农林牧渔候选",
                            "required_dimensions": ["行业强弱"],
                            "group_keys": ["801010"],
                        }
                    ]
                },
                ensure_ascii=False,
            ),
            self.allocation,
            {},
            candidate_snapshot=self.snapshot,
            stage_context={
                "candidate_snapshot_ref": self.ref,
                "subject_type": "sector",
                "group_keys": ["801010", "801020"],
                "groups": groups,
            },
        )
        bound = resolve_assignment_subjects(
            plan["tasks"][0],
            self.snapshot,
            stage_context={
                "candidate_snapshot_ref": self.ref,
                "groups": groups,
            },
        )
        self.assertEqual(bound["group_keys"], ["801010"])
        self.assertEqual(bound["symbols"], ["600001.SH", "600002.SH"])


class ChatScreenContinuationTests(unittest.TestCase):
    @staticmethod
    def _automation_config():
        return SimpleNamespace(wave_profile={}, child_cap=3)

    def test_flag_off_falls_back_to_single_and_emits_no_screen_state(self):
        routing_out: list[dict] = []
        with (
            patch.dict(os.environ, {"MYFUND_SCREEN_CHAT_BINDING_ENABLED": "0"}),
            patch("app.chat.get_latest_chat_job", return_value=None),
            patch(
                "app.chat.get_automation_config", side_effect=self._automation_config
            ),
        ):
            mode, extra, actual = _resolve_session_mode(
                object(),
                None,
                "全面分析股票 600519",
                execution_profile={"execution_kind": "screen_then_analyze"},
                screen_task={
                    "universe": {"mode": "screening", "asset_type": "stock"},
                    "conditions": {"preset": "breakout_20d"},
                },
                routing_decision_out=routing_out,
            )
        self.assertEqual(mode, "adaptive")
        self.assertEqual(extra, "")
        self.assertEqual(actual.effective_mode.value, "single")
        self.assertEqual(actual.depth.value, "quick")
        self.assertFalse(actual.asset_research)
        self.assertIn("adaptive_goal:chat_single_after_retirement", actual.reasons)
        self.assertEqual(routing_out, [])

    def test_job_flag_snapshot_is_stable_after_environment_changes(self):
        routing = {
            "intent": "screen",
            "execution_kind": "screen_then_analyze",
        }
        with patch.dict(os.environ, {"MYFUND_SCREEN_CHAT_BINDING_ENABLED": "0"}):
            self.assertIsNotNone(_active_screen_routing_decision(routing, enabled=True))
        with patch.dict(os.environ, {"MYFUND_SCREEN_CHAT_BINDING_ENABLED": "1"}):
            self.assertIsNone(_active_screen_routing_decision(routing, enabled=False))

    def test_topk_followup_reuses_previous_snapshot(self):
        snapshot = _snapshot()
        previous = _routing(snapshot)
        routing_out: list[dict] = []
        with (
            patch.dict(os.environ, _CHAT_SCREEN_ENV),
            patch("app.chat.get_latest_chat_job", return_value={"job_id": "old-job"}),
            patch("app.chat._load_previous_routing_decision", return_value=previous),
            patch(
                "app.chat.get_automation_config", side_effect=self._automation_config
            ),
        ):
            _resolve_session_mode(
                object(),
                "session-1",
                "把刚才前三只深入分析",
                routing_decision_out=routing_out,
            )
        self.assertEqual(routing_out[0]["snapshot_action"], "reuse")
        self.assertEqual(routing_out[0]["requested_analysis_topk"], 3)
        self.assertIn(
            "continuation_topk_snapshot_reuse", routing_out[0]["reason_codes"]
        )

    def test_flag_on_authoritative_screen_profile_enters_orchestrated_mode(self):
        routing_out: list[dict] = []
        with (
            patch.dict(os.environ, _CHAT_SCREEN_ENV),
            patch("app.chat.get_latest_chat_job", return_value=None),
            patch(
                "app.chat.get_automation_config", side_effect=self._automation_config
            ),
        ):
            mode, _extra, research = _resolve_session_mode(
                object(),
                None,
                "运行模板并深入分析候选",
                execution_profile={
                    "execution_kind": "screen_then_analyze",
                    "subject_type": "asset",
                    "analysis_topk": 2,
                },
                screen_task={
                    "universe": {"mode": "screening", "asset_type": "stock"},
                    "conditions": {"preset": "breakout_20d"},
                },
                routing_decision_out=routing_out,
            )
        self.assertEqual(mode, "adaptive")
        self.assertEqual(research.effective_mode.value, "orchestrated")
        self.assertEqual(research.depth.value, "comprehensive")
        self.assertEqual(routing_out[0]["execution_kind"], "screen_then_analyze")
        self.assertEqual(routing_out[0]["snapshot_action"], "rescreen")

    def test_task_allowlist_uses_definition_template_id_for_chat_binding(self):
        routing_out: list[dict] = []
        screen_task = {
            "task_type": "W1_WATCH_TIME",
            "definition": {"template_id": "breakout_20d"},
            "universe": {"mode": "screening", "asset_type": "stock"},
            "conditions": {"preset": "breakout_20d"},
        }
        with (
            patch.dict(
                os.environ,
                {
                    "MYFUND_SCREEN_CHAT_BINDING_ENABLED": "1",
                    "MYFUND_SCREEN_TASK_ALLOWLIST": "breakout_20d",
                    "MYFUND_SCREEN_KIND_ALLOWLIST": "",
                },
            ),
            patch("app.chat.get_latest_chat_job", return_value=None),
            patch(
                "app.chat.get_automation_config", side_effect=self._automation_config
            ),
        ):
            _resolve_session_mode(
                object(),
                None,
                "运行突破筛选模板",
                execution_profile={"execution_kind": "screen_only"},
                screen_task=screen_task,
                routing_decision_out=routing_out,
            )

        self.assertEqual(routing_out[0]["task_type"], "W1_WATCH_TIME")
        self.assertEqual(routing_out[0]["template_id"], "breakout_20d")


class FreeTextScreenRoutingTests(unittest.TestCase):
    @staticmethod
    def _automation_config():
        return SimpleNamespace(wave_profile={}, child_cap=3)

    def test_fingerprints_cover_all_fifteen_templates(self):
        samples = {
            "breakout_20d": "筛选全市场20日新高股票",
            "multi_ma_bullish": "筛选均线多头排列股票",
            "growth_accelerator": "选出成长加速公司",
            "hist_valuation_cheap": "筛选历史低分位估值股票",
            "cash_cow_real": "选股现金奶牛",
            "ma_quarter_break": "扫描放量突破季度线股票",
            "weekly_turn_corner": "扫描周线拐点股票",
            "ten_day_slash": "筛选10日跌幅超过15%且RSI低于30股票",
            "big_money_flow": "筛选大资金流入行业",
            "sudden_heavy_volume": "扫描突然放巨量股票",
            "continuous_climbing": "筛选连续爬升股票",
            "market_breadth": "扫描市场宽度与涨跌家数",
            "high_low_alert": "筛选60日新高和新低股票",
            "sector_traffic_light": "扫描板块红绿灯",
            "ma_flat_lie": "筛选均线平躺股票",
        }
        self.assertEqual(
            {item.template_id for item in SCREEN_TEMPLATE_FINGERPRINTS}, set(samples)
        )
        for expected, prompt in samples.items():
            with self.subTest(template_id=expected):
                actual = match_free_text_screen(prompt)
                self.assertIsNotNone(actual)
                self.assertEqual(actual.template_id, expected)

    def test_watchlist_scope_phrasing_not_hijacked_as_stock_selection(self) -> None:
        # "自选股" contains the substring 选股 but is a scope reference, not a
        # screening action; it must not be captured as screen intent.
        self.assertIsNone(match_free_text_screen("分析我的自选股里最近有哪些值得关注的风险"))
        self.assertIsNone(match_free_text_screen("看看我的自选股走势"))
        # Real stock-selection phrasings still establish screen intent.
        self.assertIsNotNone(match_free_text_screen("自动选股"))

    def test_free_text_multi_ma_builds_authoritative_screen_request(self):
        prompt = (
            "扫描全市场（或自选池），执行‘均线多头开花’："
            "MA5>MA10>MA20>MA60，MA60 向上，股价站上 MA5；"
            "按乖离率排序。"
        )
        routing_out: list[dict] = []
        with (
            patch.dict(
                os.environ,
                {
                    "MYFUND_SCREEN_CHAT_BINDING_ENABLED": "1",
                    "MYFUND_SCREEN_TASK_ALLOWLIST": (
                        "breakout_20d,multi_ma_bullish,growth_accelerator"
                    ),
                    "MYFUND_SCREEN_KIND_ALLOWLIST": "screen_only",
                },
            ),
            patch("app.chat.get_latest_chat_job", return_value=None),
            patch(
                "app.chat.get_automation_config",
                side_effect=self._automation_config,
            ),
        ):
            mode, extra, research = _resolve_session_mode(
                object(),
                None,
                prompt,
                routing_decision_out=routing_out,
            )

        self.assertEqual(mode, "adaptive")
        self.assertEqual(extra, "")
        self.assertEqual(research.effective_mode.value, "orchestrated")
        self.assertEqual(len(routing_out), 1)
        routing = routing_out[0]
        self.assertEqual(routing["intent"], "screen")
        self.assertEqual(routing["execution_kind"], "screen_only")
        self.assertEqual(routing["task_type"], "multi_ma_bullish")
        self.assertEqual(routing["template_id"], "multi_ma_bullish")
        request = routing["screen_request"]
        self.assertEqual(request["universe"], {"mode": "screening"})
        self.assertEqual(
            [item["field_id"] for item in request["conditions"]],
            ["is_multi_ma_bullish", "ma_slope", "ma5_vs_ma60"],
        )
        self.assertEqual(
            request["sort"],
            {"field_id": "ma5_vs_ma60", "direction": "asc"},
        )

    def test_non_screen_messages_use_retired_adaptive_single_decision(self):
        for prompt in (
            "600570 今天怎么样",
            "上证指数现在多少点",
            "全市场行情怎么样",
            "你好，帮我写一句问候",
            "查询 510300 最新净值",
            "找出净利润增速提升的原因",
            "扫描 600570 净利润增速提升原因",
        ):
            with self.subTest(prompt=prompt):
                routing_out: list[dict] = []
                with (
                    patch("app.chat.get_latest_chat_job", return_value=None),
                    patch(
                        "app.chat.get_automation_config",
                        side_effect=self._automation_config,
                    ),
                ):
                    mode, extra, actual = _resolve_session_mode(
                        object(),
                        None,
                        prompt,
                        routing_decision_out=routing_out,
                    )

                self.assertEqual(mode, "adaptive")
                self.assertEqual(extra, "")
                self.assertEqual(routing_out, [])
                self.assertEqual(actual.effective_mode.value, "single")
                self.assertEqual(actual.depth.value, "quick")
                self.assertFalse(actual.asset_research)
                self.assertIn(
                    "adaptive_goal:chat_single_after_retirement", actual.reasons
                )

    def test_c2_incomplete_templates_are_typed_terminals_and_never_fall_back(self):
        cases = (
            (
                "扫描全市场现金奶牛，经营现金流与净利润连续三年",
                "cash_cow_real",
            ),
            ("筛选全市场低估值、PE 历史低分位股票", "hist_valuation_cheap"),
        )
        for prompt, template_id in cases:
            with self.subTest(template_id=template_id):
                routing_out: list[dict] = []
                with (
                    patch("app.chat.get_latest_chat_job", return_value=None),
                    patch(
                        "app.chat.get_automation_config",
                        side_effect=self._automation_config,
                    ),
                ):
                    _resolve_session_mode(
                        object(),
                        None,
                        prompt,
                        routing_decision_out=routing_out,
                    )

                routing = routing_out[0]
                self.assertEqual(routing["template_id"], template_id)
                self.assertEqual(routing["routing_status"], "rejected")
                self.assertEqual(
                    routing["terminal"]["code"],
                    "screen_template_c2_unsupported",
                )
                self.assertIn("数据未齐", routing["terminal"]["message"])
                self.assertNotIn("screen_request", routing)

    def test_unmatched_and_gate_rejected_screen_intents_are_explicit(self):
        unmatched_match = match_free_text_screen("扫描全市场筛选强势股票")
        assert unmatched_match is not None
        unmatched = build_free_text_screen_routing_decision(unmatched_match)
        self.assertEqual(unmatched["terminal"]["code"], "screen_template_unmatched")
        self.assertIn(
            "逐只研究处理会较慢且可能不完整", unmatched["terminal"]["message"]
        )

        routing_out: list[dict] = []
        with (
            patch.dict(
                os.environ,
                {"MYFUND_SCREEN_CHAT_BINDING_ENABLED": "0"},
            ),
            patch("app.chat.get_latest_chat_job", return_value=None),
            patch(
                "app.chat.get_automation_config",
                side_effect=self._automation_config,
            ),
        ):
            _resolve_session_mode(
                object(),
                None,
                "扫描全市场均线多头排列股票",
                routing_decision_out=routing_out,
            )
        self.assertEqual(
            routing_out[0]["terminal"]["code"], "screen_binding_gate_rejected"
        )

    def test_ambiguous_or_missing_declaration_is_fail_closed(self):
        ambiguous_match = match_free_text_screen("筛选均线多头且成长加速股票")
        assert ambiguous_match is not None
        ambiguous = build_free_text_screen_routing_decision(ambiguous_match)
        self.assertEqual(ambiguous["terminal"]["code"], "screen_template_ambiguous")

        matched = match_free_text_screen("筛选均线多头排列股票")
        assert matched is not None
        missing = build_free_text_screen_routing_decision(matched)
        self.assertEqual(
            missing["terminal"]["code"], "screen_template_declaration_missing"
        )

    def test_auto_meta_path_does_not_invoke_free_text_matcher(self):
        routing_out: list[dict] = []
        with (
            patch.dict(os.environ, _CHAT_SCREEN_ENV),
            patch("app.chat.get_latest_chat_job", return_value=None),
            patch(
                "app.chat.get_automation_config",
                side_effect=self._automation_config,
            ),
            patch(
                "app.chat.match_free_text_screen",
                side_effect=AssertionError("auto_meta must bypass free-text matching"),
            ),
        ):
            _resolve_session_mode(
                object(),
                None,
                "扫描全市场均线多头排列股票",
                execution_profile={"execution_kind": "screen_then_analyze"},
                screen_task={
                    "universe": {"mode": "screening", "asset_type": "stock"},
                    "conditions": {"preset": "breakout_20d"},
                },
                routing_decision_out=routing_out,
            )
        self.assertEqual(
            routing_out[0]["primary_reason_code"], "execution_profile_screen"
        )


class SnapshotReuseTests(unittest.IsolatedAsyncioTestCase):
    async def test_free_text_screen_only_uses_deterministic_executor_without_planner(
        self,
    ):
        match = match_free_text_screen("扫描全市场均线多头开花，MA5>MA10>MA20>MA60")
        assert match is not None
        routing = build_free_text_screen_routing_decision(
            match,
            get_builtin_screen_declaration("multi_ma_bullish"),
        )
        receipt = {
            "as_of": "2026-09-09",
            "coverage": {
                "data_as_of": "2026-09-05",
                "scanned": 5000,
                "matched": 1,
                "returned": 1,
                "truncated": False,
                "truncated_count": 0,
                "per_predicate": [],
            },
            "results": [
                {
                    "symbol": "600001.SH",
                    "name": "候选一",
                    "score": 1.0,
                    "evidence": {"ma5_vs_ma60": 1.0},
                }
            ],
        }
        execute = AsyncMock(return_value=receipt)
        planner = AsyncMock(side_effect=AssertionError("screen_only must not plan"))
        with tempfile.TemporaryDirectory(prefix="chat-free-screen-only-") as temp_dir:
            context = {
                "run_id": "free-screen-only-job",
                "_chat_run_dir": Path(temp_dir),
                "_routing_decision": routing,
                "_screen_chat_binding_enabled": True,
                "_research_decision": {
                    "depth": "comprehensive",
                    "asset_research": True,
                },
            }
            with (
                patch("app.agent_orchestrator.execute_screen_spec", new=execute),
                patch("app.agent_orchestrator._plan_orchestrated_chat", new=planner),
            ):
                result = await run_orchestrated_chat(
                    "flash",
                    "扫描全市场均线多头开花",
                    context=context,
                )
            frozen = read_snapshot(temp_dir)

        execute.assert_awaited_once()
        planner.assert_not_awaited()
        self.assertIsNotNone(frozen)
        self.assertEqual(frozen.coverage.data_as_of, "2026-09-05")
        compiled = execute.await_args.args[0].model_dump(mode="json")
        self.assertEqual(
            [item["field_id"] for item in compiled["predicates"]],
            ["is_multi_ma_bullish", "ma_slope", "ma5_vs_ma60"],
        )
        self.assertEqual(compiled["sort"]["field_id"], "ma5_vs_ma60")
        self.assertEqual(result.finish_reason, "screen_only_stop")
        self.assertEqual(
            context["_orchestration_summary"]["finalization_method"],
            "deterministic_screen_only",
        )

    async def test_new_screen_stage_freezes_shared_snapshot_artifact(self):
        routing = {
            "schema_version": 1,
            "intent": "screen",
            "execution_kind": "screen_then_analyze",
            "subject_type": "asset",
            "analysis_topk": 2,
            "requested_analysis_topk": 2,
            "snapshot_action": "rescreen",
            "screen_request": {
                "universe": {
                    "mode": "screening",
                    "asset_type": "stock",
                    "symbols": [],
                    "filters": {},
                },
                "conditions": {"preset": "breakout_20d"},
            },
        }
        receipt = {
            "as_of": "2026-09-08",
            "coverage": {
                "scanned": 100,
                "matched": 2,
                "returned": 2,
                "truncated": False,
                "truncated_count": 0,
                "per_predicate": [],
            },
            "results": [
                {
                    "symbol": "600001.SH",
                    "name": "候选一",
                    "score": 2.0,
                    "evidence": {"breakout": True},
                },
                {
                    "symbol": "600002.SH",
                    "name": "候选二",
                    "score": 1.0,
                    "evidence": {"breakout": True},
                },
            ],
        }
        with tempfile.TemporaryDirectory(prefix="chat-d3-stage1-") as temp_dir:
            run_root = Path(temp_dir)
            execute = AsyncMock(return_value=receipt)
            with patch("app.agent_orchestrator.execute_screen_spec", new=execute):
                prepared = await _prepare_chat_screen_stage(
                    {"run_id": "new-job", "_chat_run_dir": run_root}, routing
                )
            artifact = run_root / "derived/orchestration/candidate_snapshot.json"
            self.assertTrue(artifact.is_file())

        execute.assert_awaited_once()
        self.assertEqual(prepared["observation_symbols"], ["600001.SH", "600002.SH"])
        self.assertEqual(routing["snapshot_action"], "reuse")
        self.assertEqual(
            routing["candidate_snapshot_ref"],
            "chat:new-job:derived/orchestration/candidate_snapshot.json",
        )

    async def test_added_condition_rescreens_once_with_and_merged_predicates(self):
        previous_snapshot = _snapshot()
        routing = _screen_continuation_decision(
            "继续筛选并增加条件 换手率>5%", _routing(previous_snapshot)
        )
        assert routing is not None
        self.assertEqual(routing["snapshot_action"], "rescreen")
        receipt = {
            "as_of": "2026-09-08",
            "coverage": {
                "scanned": 100,
                "matched": 1,
                "returned": 1,
                "truncated": False,
                "truncated_count": 0,
                "per_predicate": [],
            },
            "results": [
                {
                    "symbol": "600001.SH",
                    "name": "候选一",
                    "score": 1.0,
                    "evidence": {"merged": True},
                }
            ],
        }
        captured = {}

        async def execute(spec, **_kwargs):
            captured.update(spec.model_dump(mode="json"))
            return receipt

        with (
            tempfile.TemporaryDirectory(prefix="chat-d3-condition-") as temp_dir,
            patch(
                "app.agent_orchestrator.execute_screen_spec", side_effect=execute
            ) as screen_execute,
        ):
            await _prepare_chat_screen_stage(
                {"run_id": "condition-job", "_chat_run_dir": Path(temp_dir)},
                routing,
            )

        screen_execute.assert_awaited_once()
        self.assertEqual(captured["logic"], "AND")
        self.assertEqual(len(captured["predicates"]), 2)

    async def test_added_condition_with_subset_narrows_new_screen_universe(self):
        routing = _screen_continuation_decision(
            "继续筛选并增加条件 换手率>5%，并指定子集",
            _routing(_snapshot()),
            subset_symbols=["600001.sh", "600002.SH", "600001.SH"],
        )
        assert routing is not None
        receipt = {
            "as_of": "2026-09-08",
            "coverage": {
                "scanned": 2,
                "matched": 1,
                "returned": 1,
                "truncated": False,
                "truncated_count": 0,
                "per_predicate": [],
            },
            "results": [
                {
                    "symbol": "600001.SH",
                    "name": "候选一",
                    "score": 1.0,
                    "evidence": {"subset": True},
                }
            ],
        }
        captured = {}

        async def execute(spec, **_kwargs):
            captured.update(spec.model_dump(mode="json"))
            return receipt

        with (
            tempfile.TemporaryDirectory(prefix="chat-d3-subset-") as temp_dir,
            patch("app.agent_orchestrator.execute_screen_spec", side_effect=execute),
        ):
            await _prepare_chat_screen_stage(
                {"run_id": "subset-job", "_chat_run_dir": Path(temp_dir)},
                routing,
            )

        self.assertEqual(captured["universe"]["mode"], "snapshot")
        self.assertEqual(captured["universe"]["symbols"], ["600001.SH", "600002.SH"])
        self.assertEqual(len(captured["predicates"]), 2)
        self.assertEqual(captured["predicates"][1]["field_id"], "turnover_rate")
        self.assertNotIn("pending_condition_text", routing)

    async def test_unresolved_subset_fails_closed_without_screen_call(self):
        routing = _screen_continuation_decision(
            "继续筛选并增加条件 换手率>5%，并指定子集",
            _routing(_snapshot()),
        )
        assert routing is not None
        execute = AsyncMock()
        with (
            tempfile.TemporaryDirectory(prefix="chat-d3-subset-missing-") as temp_dir,
            patch("app.agent_orchestrator.execute_screen_spec", new=execute),
            self.assertRaises(ChatScreenStageError) as caught,
        ):
            await _prepare_chat_screen_stage(
                {"run_id": "subset-missing-job", "_chat_run_dir": Path(temp_dir)},
                routing,
            )

        self.assertEqual(caught.exception.code, "screen_spec_compile_rejected")
        execute.assert_not_awaited()

    async def test_followup_reads_snapshot_without_calling_screen_client(self):
        snapshot = _snapshot()
        routing = _routing(snapshot)
        with tempfile.TemporaryDirectory(prefix="chat-d3-snapshot-") as temp_dir:
            run_root = Path(temp_dir)
            write_snapshot(snapshot, run_root)
            context = {
                "run_id": "new-job",
                "_candidate_snapshot_run_dirs": {snapshot.run_id: run_root},
            }
            with patch(
                "app.agent_orchestrator.execute_screen_spec",
                new=AsyncMock(side_effect=AssertionError("must not rescreen")),
            ) as execute:
                prepared = await _prepare_chat_screen_stage(context, routing)

        execute.assert_not_awaited()
        self.assertEqual(
            prepared["observation_symbols"],
            ["600001.SH", "600002.SH", "600003.SH"],
        )
        self.assertEqual(prepared["stage_context"]["analysis_topk"], 3)

    async def test_missing_and_expired_snapshots_return_typed_receipts(self):
        snapshot = _snapshot(age_hours=48)
        routing = _routing(snapshot)
        with tempfile.TemporaryDirectory(prefix="chat-d3-unavailable-") as temp_dir:
            run_root = Path(temp_dir)
            context = {
                "run_id": "new-job",
                "_candidate_snapshot_run_dirs": {snapshot.run_id: run_root},
            }
            with self.assertRaises(ChatScreenStageError) as missing:
                await _prepare_chat_screen_stage(context, dict(routing))
            self.assertEqual(missing.exception.code, "candidate_snapshot_unavailable")

            write_snapshot(snapshot, run_root)
            with self.assertRaises(ChatScreenStageError) as expired:
                await _prepare_chat_screen_stage(context, dict(routing))
            self.assertEqual(expired.exception.code, "candidate_snapshot_expired")

    async def test_screen_planner_failure_never_uses_global_single_fallback(self):
        snapshot = _snapshot()
        routing = _routing(snapshot)
        with tempfile.TemporaryDirectory(prefix="chat-d3-no-fallback-") as temp_dir:
            run_root = Path(temp_dir)
            write_snapshot(snapshot, run_root)
            context = {
                "run_id": "new-job",
                "_routing_decision": routing,
                "_candidate_snapshot_run_dirs": {snapshot.run_id: run_root},
                "_research_decision": {
                    "depth": "comprehensive",
                    "asset_research": True,
                    "required_dimensions": ["估值"],
                    "initial_child_count": 1,
                    "max_waves": 1,
                    "max_followup_children": 0,
                },
            }
            fallback = AsyncMock(side_effect=AssertionError("must not fallback"))
            with (
                patch.dict(os.environ, _CHAT_SCREEN_ENV),
                patch(
                    "app.agent_orchestrator._plan_orchestrated_chat",
                    new=AsyncMock(side_effect=RuntimeError("planner down")),
                ),
                patch(
                    "app.agent_orchestrator._fallback_single_after_planner_failure",
                    new=fallback,
                ),
                patch("app.agent_orchestrator.observe_guide_snapshots"),
            ):
                result = await run_orchestrated_chat(
                    "flash",
                    "把刚才前三只深入分析",
                    context=context,
                    symbols=["GLOBAL-LEAK"],
                )

        fallback.assert_not_awaited()
        self.assertEqual(result.finish_reason, "candidate_stage_planner_failed")
        self.assertIn("planner down", result.answer)
        self.assertEqual(
            context["_orchestration_summary"]["candidate_snapshot_ref"],
            routing["candidate_snapshot_ref"],
        )


class ChatJobScreenBoundaryTests(unittest.IsolatedAsyncioTestCase):
    async def test_non_screen_job_uses_one_normalized_symbol_list(self):
        captured: dict = {}

        async def fake_single(*args, **kwargs):
            captured["prompt"] = args[1]
            captured["symbols"] = kwargs.get("symbols")
            return AgentResult(
                answer="normalized-ok",
                usage={"input_tokens": 1, "output_tokens": 1},
                finish_reason="stop",
            )

        with tempfile.TemporaryDirectory(prefix="chat-symbol-boundary-") as temp_dir:
            root = Path(temp_dir)
            handle = JobHandle(
                job_id="symbol-boundary-job",
                log_path=root / "log.txt",
                status_path=root / "status.json",
            )
            with (
                self.assertLogs("app.asset_identity", level="WARNING"),
                patch("app.agent_runtime.run_agent", side_effect=fake_single),
            ):
                outcome = await _run_chat_agent_job(
                    handle,
                    message="分析标的",
                    symbols=[" 600519.sh ", "600519.SH", "bad symbol!", "aapl"],
                    model="flash",
                    persona=None,
                    user_id=None,
                    image_paths=None,
                )

        self.assertEqual(outcome.payload["answer"], "normalized-ok")
        self.assertEqual(captured["symbols"], ["600519.SH", "AAPL"])
        self.assertEqual(captured["prompt"].count("关联标的:"), 1)
        self.assertIn("关联标的: 600519.SH, AAPL", captured["prompt"])

    async def test_unsupported_free_text_template_returns_deterministic_receipt(self):
        match = match_free_text_screen("扫描全市场现金奶牛，经营现金流与净利润连续三年")
        assert match is not None
        routing = build_free_text_screen_routing_decision(match)
        with tempfile.TemporaryDirectory(
            prefix="chat-free-screen-terminal-"
        ) as temp_dir:
            root = Path(temp_dir)
            handle = JobHandle(
                job_id="free-screen-terminal-job",
                log_path=root / "log.txt",
                status_path=root / "status.json",
            )
            screen_execute = AsyncMock(
                side_effect=AssertionError("unsupported template must not execute")
            )
            with (
                patch.dict(
                    os.environ,
                    {"MYFUND_SCREEN_CHAT_BINDING_ENABLED": "0"},
                ),
                patch("app.agent_orchestrator.execute_screen_spec", new=screen_execute),
            ):
                outcome = await _run_chat_agent_job(
                    handle,
                    message="扫描全市场现金奶牛，经营现金流与净利润连续三年",
                    symbols=None,
                    model="flash",
                    persona=None,
                    user_id=None,
                    image_paths=None,
                    routing_decision=routing,
                )

        screen_execute.assert_not_awaited()
        self.assertIn("该筛选模板数据未齐", outcome.payload["answer"])
        self.assertEqual(
            outcome.payload["finish_reason"], "screen_template_c2_unsupported"
        )
        orchestration = outcome.payload["orchestration"]
        self.assertEqual(
            orchestration["routing_decision"]["terminal"]["reason"],
            "screen_template_c2_unsupported",
        )
        self.assertEqual(
            orchestration["finalization_method"], "deterministic_candidate_terminal"
        )

    async def test_start_chat_job_freezes_allowlist_snapshot(self):
        captured: dict = {}
        routing = {
            "schema_version": 1,
            "intent": "screen",
            "execution_kind": "screen_only",
            "template_id": "breakout_20d",
        }

        def fake_spawn(_slug, factory, **_kwargs):
            captured["factory"] = factory
            return captured["handle"]

        async def fake_run(*_args, **kwargs):
            captured["snapshot"] = kwargs["screen_chat_binding_enabled_snapshot"]
            return JobOutcome(exit_code=0, payload={"ok": True})

        with tempfile.TemporaryDirectory(prefix="chat-allowlist-freeze-") as temp_dir:
            root = Path(temp_dir)
            captured["handle"] = JobHandle(
                job_id="allowlist-freeze-job",
                log_path=root / "log.txt",
                status_path=root / "status.json",
            )
            with (
                patch.dict(
                    os.environ,
                    {
                        "MYFUND_SCREEN_CHAT_BINDING_ENABLED": "1",
                        "MYFUND_SCREEN_TASK_ALLOWLIST": "breakout_20d",
                        "MYFUND_SCREEN_KIND_ALLOWLIST": "screen_only",
                    },
                ),
                patch("app.jobs.spawn_coro_job", side_effect=fake_spawn),
                patch("app.chat._run_chat_agent_job", side_effect=fake_run),
                patch("app.chat.ChatTraceWriter"),
            ):
                start_chat_job("筛选", routing_decision=routing)
                os.environ["MYFUND_SCREEN_TASK_ALLOWLIST"] = "other_template"
                os.environ["MYFUND_SCREEN_KIND_ALLOWLIST"] = "screen_then_analyze"
                await captured["factory"](captured["handle"])

        snapshot = captured["snapshot"]
        self.assertIsInstance(snapshot, ScreenGateSnapshot)
        self.assertEqual(snapshot.task_allowlist, frozenset({"breakout_20d"}))
        self.assertEqual(snapshot.kind_allowlist, frozenset({"screen_only"}))
        self.assertIsNotNone(
            _active_screen_routing_decision(routing, gate_snapshot=snapshot)
        )

    async def test_screen_job_does_not_forward_global_symbols_to_orchestrator(self):
        captured: dict = {}

        async def fake_orchestrated(*args, **kwargs):
            captured["prompt"] = args[1]
            captured["symbols"] = kwargs.get("symbols")
            captured["routing"] = dict(kwargs["context"]["_routing_decision"])
            kwargs["context"]["_orchestration_summary"] = {
                "effective_mode": "orchestrated",
                "partial": False,
                "routing_decision": captured["routing"],
            }
            return AgentResult(
                answer="candidate-bound-ok",
                usage={
                    "input_tokens": 1,
                    "output_tokens": 1,
                    "cached_input_tokens": 0,
                    "prompt_cache_miss_tokens": 1,
                },
                finish_reason="orchestrated_stop",
            )

        routing = {
            "schema_version": 1,
            "intent": "screen",
            "execution_kind": "screen_then_analyze",
            "subject_type": "asset",
            "analysis_topk": 2,
            "snapshot_action": "rescreen",
            "screen_request": {
                "universe": {"mode": "screening", "asset_type": "stock"},
                "conditions": {"preset": "breakout_20d"},
            },
        }
        with tempfile.TemporaryDirectory(prefix="chat-d3-boundary-") as temp_dir:
            root = Path(temp_dir)
            handle = JobHandle(
                job_id="screen-boundary-job",
                log_path=root / "log.txt",
                status_path=root / "status.json",
            )
            with (
                patch.dict(os.environ, _CHAT_SCREEN_ENV),
                patch(
                    "app.agent_orchestrator.run_orchestrated_chat",
                    side_effect=fake_orchestrated,
                ),
            ):
                outcome = await _run_chat_agent_job(
                    handle,
                    message="筛选后分析候选",
                    symbols=[" 600519.sh ", "bad symbol!", "600519.SH"],
                    model="flash",
                    persona=None,
                    user_id=None,
                    image_paths=None,
                    routing_decision=routing,
                )

        self.assertEqual(outcome.payload["answer"], "candidate-bound-ok")
        self.assertIsNone(captured["symbols"])
        self.assertNotIn("关联标的:", captured["prompt"])
        self.assertEqual(captured["routing"]["execution_kind"], "screen_then_analyze")


if __name__ == "__main__":
    unittest.main()
