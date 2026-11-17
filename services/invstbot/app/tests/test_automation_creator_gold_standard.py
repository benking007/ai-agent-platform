"""Run 864 / task 76 gold-standard clone in isolated DB and artifact roots."""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import tempfile
import threading
import time
import unittest
from dataclasses import replace
from datetime import datetime
from pathlib import Path
from unittest.mock import patch
from zoneinfo import ZoneInfo

_DB_FD, _DB_PATH = tempfile.mkstemp(suffix=".db")
os.close(_DB_FD)
_TASKS = tempfile.mkdtemp(prefix="myfund-gold-tasks-")
_ARTIFACTS = tempfile.mkdtemp(prefix="myfund-gold-artifacts-")
_PREVIOUS_ENV = {
    name: os.environ.get(name)
    for name in (
        "DB_ENGINE",
        "DB_PATH",
        "MYFUND_TASKS_ROOT",
        "MYFUND_ARTIFACTS_ROOT",
        "MYFUND_AGIM_ENABLED",
        "MYFUND_SCHEDULER_ENABLED",
    )
}
os.environ.update(
    {
        "DB_ENGINE": "sqlite",
        "DB_PATH": _DB_PATH,
        "MYFUND_TASKS_ROOT": _TASKS,
        "MYFUND_ARTIFACTS_ROOT": _ARTIFACTS,
        "MYFUND_AGIM_ENABLED": "0",
        "MYFUND_SCHEDULER_ENABLED": "0",
    }
)

from app.automation import insert_automation
from app.automation_config import AutomationEngineConfig
from app.automation_orchestrator import orchestrate_async
from app.automation_runner import _load_task
from app.build_service import run_build
from app.db import get_conn, init_db
from app.run_workspace import create_run_workspace, record_tool_output
from app.scripts_runner import (
    build_run_context,
    load_task_package,
    run_task_with_scripts,
)

RUN_864_REPORTED_INPUT_TOKENS = 479_000
RUN_DATE = datetime(2026, 9, 6, 18, 0, 0, tzinfo=ZoneInfo("Asia/Shanghai"))
TASK_76_TEXT = "第一手关于金银的新闻"


def tearDownModule() -> None:
    for name, value in _PREVIOUS_ENV.items():
        if value is None:
            os.environ.pop(name, None)
        else:
            os.environ[name] = value
    try:
        os.unlink(_DB_PATH)
    except FileNotFoundError:
        pass
    shutil.rmtree(_TASKS, ignore_errors=True)
    shutil.rmtree(_ARTIFACTS, ignore_errors=True)


def _source_value(value, source="user", confidence=1.0):
    return {"value": value, "source": source, "confidence": confidence}


def _creator_draft() -> dict:
    """One-dimension creator payload; normalization must enrich it for news."""
    return {
        "schema_version": 1,
        "contract": "TaskDraft",
        "objective": _source_value("收集第一手关于金银的新闻"),
        "scope": {
            "included": _source_value(["运行日金银新闻与检索结果"]),
            "excluded": _source_value(["把历史新闻写成当日结论"]),
        },
        "universe": {
            "symbols": _source_value(None, None, 0.0),
            "semantics": _source_value("金银与贵金属新闻主题", "inferred", 0.9),
        },
        "schedule": {
            "type": _source_value("daily"),
            "value": _source_value("18:00"),
            "timezone": _source_value("Asia/Shanghai", "system_default", 1.0),
        },
        "dimensions": {
            "required": [
                {
                    "question": "运行日当天有哪些金银新闻？逐条给出时间、来源与要点",
                    "source": "user",
                    "confidence": 1.0,
                }
            ],
            "optional": [],
        },
        "completion_criteria": [
            _source_value("逐条核验金银新闻的发布时间与第一手来源")
        ],
        "output_contract": {
            "format": _source_value("markdown", "system_default", 1.0),
            "skeleton": [],
            "template": _source_value(None, None, 0.0),
        },
        "data_requirements": [_source_value("新闻必须记录发布时间、来源与检索时间")],
        "parameters": [
            {
                "name": "通知渠道",
                "operator": None,
                "value": None,
                "unit": None,
                "source": None,
                "confidence": 0.0,
            }
        ],
        "thresholds": [],
        "unresolved": [
            {
                "field": "parameters.通知渠道",
                "reason": "用户未提供",
                "blocking": False,
            }
        ],
        "clarification": None,
    }


class Run864Task76GoldStandardTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        init_db()
        with get_conn() as conn:
            cls.user_id = int(
                conn.execute(
                    "INSERT INTO user (username, password_hash) VALUES (?, ?)",
                    ("run864_task76_gold", "test-only"),
                ).lastrowid
            )
        from app.tests import set_points_balance

        set_points_balance(cls.user_id, 1_000_000)

    def _build_clone(self) -> tuple[dict, dict]:
        task = insert_automation(
            self.user_id,
            name=TASK_76_TEXT,
            description=TASK_76_TEXT,
            task_type="CUSTOM",
            schedule_type="daily",
            schedule_value="18:00",
            symbols=[],
            enabled=False,
            status="building",
            timezone="Asia/Shanghai",
            prompt="",
        )
        fenced = (
            "```json\n" + json.dumps(_creator_draft(), ensure_ascii=False) + "\n```"
        )
        with patch(
            "app.automation_runner.invoke_agent",
            return_value={
                "ok": True,
                "answer": fenced,
                "error": "",
                "usage": {"input_tokens": 1_000, "output_tokens": 500},
                "model": "pro",
            },
        ) as creator:
            run_build(task["id"])
        self.assertEqual(creator.call_count, 1)
        built = _load_task(task["id"])
        self.assertIsNotNone(built)
        package = load_task_package(task["id"])
        self.assertIsNotNone(package)
        return built, package

    def test_task76_single_round_stalled_run_and_truthful_terminal_state(self):
        task, package = self._build_clone()

        # 1/2 — real build output, including the Lane 1 contract improvements.
        package_path = Path(_TASKS) / str(task["id"]) / "task.json"
        package_disk = json.loads(package_path.read_text(encoding="utf-8"))
        required = list(package_disk.get("required_dimensions") or [])
        self.assertEqual(task["status"], "active")
        self.assertEqual(
            required,
            ["运行日当天有哪些金银新闻？逐条给出时间、来源与要点"],
        )
        self.assertFalse(
            any("当前证据支持的核心结论是什么" in item for item in required)
        )
        requirements = "\n".join(package_disk.get("data_requirements") or [])
        self.assertIn("运行日当日新闻", requirements)
        self.assertIn("时间窗", requirements)

        package["run_context"] = build_run_context(task, package, RUN_DATE)
        run_root = create_run_workspace(
            self.user_id,
            task["id"],
            "gold-stalled",
            task_definition=package,
            config_snapshot={},
        )
        config = replace(
            AutomationEngineConfig.defaults(),
            wall_timeout_sec=10,
            orchestrator_rounds=3,
            child_timeout_soft=1,
            child_timeout_hard=2,
            final_reserve_sec=0.1,
            child_count=1,
        )
        call_counts = {
            "plan": 0,
            "child": 0,
            "verdict": 0,
            "synthesis": 0,
            "web_search": 0,
        }

        async def stalled_news_invoke(prompt, **kwargs):
            mode = str(kwargs.get("mode") or "")
            role = str(kwargs.get("role") or "")
            if mode == "plan":
                call_counts["plan"] += 1
                return {
                    "ok": True,
                    "answer": json.dumps(
                        {
                            "schema_version": 1,
                            "tasks": [
                                {
                                    "objective": "核验运行日金银新闻与新闻源新鲜度",
                                    "required_dimensions": required,
                                    "target_gap_ids": ["initial:news"],
                                }
                            ],
                        },
                        ensure_ascii=False,
                    ),
                    "usage": {"input_tokens": 10_000, "output_tokens": 500},
                    "model": "gold-mock",
                }
            if role == "automation_child":
                call_counts["child"] += 1
                internal_evidence = record_tool_output(
                    kwargs["context"]["_run_workspace"],
                    sequence=1,
                    tool_name="news",
                    content=json.dumps(
                        {
                            "query": "金 银 贵金属",
                            "latest_index_date": "2026-08-29",
                            "items_in_run_window": [],
                        },
                        ensure_ascii=False,
                    ),
                )
                call_counts["web_search"] += 1
                record_tool_output(
                    kwargs["context"]["_run_workspace"],
                    sequence=2,
                    tool_name="web_search",
                    content=json.dumps(
                        {
                            "source": "web_search",
                            "query": "2026-09-06 金银 贵金属 新闻",
                            "items": [
                                {
                                    "title": "贵金属市场关注当日避险需求",
                                    "published_at": "2026-09-06 09:30:00",
                                    "publisher": "Reuters",
                                    "url": "https://www.reuters.com/markets/commodities/",
                                }
                            ],
                        },
                        ensure_ascii=False,
                    ),
                )
                covered = required[:1]
                missing = [item for item in required if item not in covered]
                return {
                    "ok": True,
                    "answer": json.dumps(
                        {
                            "schema_version": 1,
                            "status": "partial",
                            "coverage": {
                                "required_dimensions": required,
                                "covered_dimensions": covered,
                                "missing_dimensions": missing,
                                "score": len(covered) / len(required),
                            },
                            "facts": [
                                {
                                    "id": "news_source_stalled",
                                    "subject": "金银新闻源",
                                    "metric": "latest_index_date",
                                    "value": "2026-08-29",
                                    "unit": "date",
                                    "as_of": "2026-09-06",
                                    "evidence_path": internal_evidence["path"],
                                    "evidence_locator": "/latest_index_date",
                                    "source_type": "internal_data",
                                    "confidence": 1.0,
                                }
                            ],
                            "calculations": [],
                            "gaps": [
                                {
                                    "id": "news_source_stalled",
                                    "dimension": missing[0]
                                    if missing
                                    else required[-1],
                                    "description": "新闻源停滞，运行日时间窗内没有新证据",
                                    "severity": "non_blocking",
                                    "retryable": call_counts["child"] == 1,
                                    "attempted_request_hashes": [],
                                }
                            ],
                            "errors": [],
                            "summary": (
                                "内部新闻源仍停滞且当日无新增金银新闻；"
                                "已强制补查 web_search 并取得运行日外部新闻来源"
                            ),
                        },
                        ensure_ascii=False,
                    ),
                    "usage": {
                        "input_tokens": 40_000,
                        "cached_input_tokens": 20_000,
                        "output_tokens": 1_000,
                    },
                    "model": "gold-mock",
                    "tool_names": ["news", "web_search"],
                }
            if mode == "verdict":
                call_counts["verdict"] += 1
                gate = json.loads(prompt.split("\n\n", 1)[1])
                gap = gate["unresolved_gaps"][0]
                return {
                    "ok": True,
                    "answer": json.dumps(
                        {
                            "schema_version": 1,
                            "action": "retry",
                            "reason": "再核验一次停滞新闻源",
                            "retry_tasks": [
                                {
                                    "objective": "再次核验运行日金银新闻源",
                                    "required_dimensions": required,
                                    "target_gap_ids": [gap["gap_id"]],
                                }
                            ],
                        },
                        ensure_ascii=False,
                    ),
                    "usage": {"input_tokens": 10_000, "output_tokens": 500},
                    "model": "gold-mock",
                }
            if mode == "synthesis":
                call_counts["synthesis"] += 1
                return {
                    "ok": True,
                    "answer": (
                        "# 金银当日新闻核验\n\n"
                        "## 核心结论\n\n部分新闻数据当日未能取得。公开新闻显示贵金属市场"
                        "仍在关注当日避险需求，不能用历史报道替代当日结论。\n\n"
                        "## 新闻依据\n\n"
                        "- 搜索关键词：金、银、黄金、白银、贵金属\n"
                        "- 资料来源：同花顺财经资讯、全球财经快讯（当日数据未能取得）\n"
                        "- 外部新闻来源：Reuters，2026-09-06，"
                        "https://www.reuters.com/markets/commodities/\n"
                        "- 时间窗：2026-09-06 00:00 至 18:00（Asia/Shanghai）\n\n"
                        "上述判断限于当日公开新闻，其他来源的信息尚待补充。"
                    ),
                    "usage": {"input_tokens": 15_000, "output_tokens": 1_500},
                    "model": "gold-mock",
                }
            raise AssertionError(f"unexpected invoke mode={mode} role={role}")

        result = asyncio.run(
            orchestrate_async(
                task,
                package,
                run_root,
                str(package["agent_prompt_markdown"]),
                self.user_id,
                {
                    "run_id": "gold-stalled",
                    "task_id": task["id"],
                    "_automation_deadline_monotonic": time.monotonic() + 10,
                    "_cancel_event": threading.Event(),
                },
                config=config,
                invoke=stalled_news_invoke,
            )
        )

        # 3/5 — even legacy configs finalize after one round with truthful gaps.
        self.assertTrue(result["ok"], result.get("error"))
        self.assertEqual(len(result["orchestration"]["rounds"]), 1)
        self.assertEqual(
            call_counts,
            {
                "plan": 1,
                "child": 1,
                "verdict": 1,
                "synthesis": 1,
                "web_search": 1,
            },
        )
        self.assertEqual(result["final_action"], "finalize_partial")
        self.assertEqual(result["orchestration"]["finalization_method"], "harness_llm")
        self.assertGreaterEqual(call_counts["web_search"], 1)
        self.assertIn("Reuters", result["answer"])
        for marker in ("搜索关键词", "资料来源", "外部新闻来源", "时间窗"):
            self.assertIn(marker, result["answer"])
        self.assertNotRegex(result["answer"], r"主代理|子代理|编排|轮次|web_search|ths_flash")
        self.assertNotIn("2026-08", result["answer"])
        reported_input = int(result["usage"]["input_tokens"])
        self.assertEqual(reported_input, 75_000)
        self.assertLessEqual(reported_input, int(RUN_864_REPORTED_INPUT_TOKENS * 0.60))
        first_gate = json.loads(
            (run_root / "derived/orchestration/round_01_gate.json").read_text(
                encoding="utf-8"
            )
        )
        self.assertTrue(first_gate["unresolved_gaps"])
        verdict = json.loads(
            (run_root / "derived/orchestration/round_01_verdict.json").read_text()
        )
        self.assertEqual(verdict["action"], "finalize_partial")
        self.assertEqual(verdict["retry_tasks"], [])
        self.assertFalse(
            (run_root / "derived/orchestration/round_02_gate.json").exists()
        )
        finalization = json.loads(
            (run_root / "derived/orchestration/finalization.json").read_text(
                encoding="utf-8"
            )
        )
        self.assertFalse(
            any(
                "token reserve unavailable" in str(item)
                for item in finalization.get("errors") or []
            )
        )
        self.assertNotEqual(finalization["method"], "emergency")
        persisted_text = "\n".join(
            path.read_text(encoding="utf-8", errors="ignore")
            for path in run_root.rglob("*")
            if path.is_file()
        )
        self.assertNotIn(
            "token budget exhausted before child dispatch", persisted_text
        )

        # 4 — persist through the normal runner into the isolated DB and verify API fields.
        with (
            patch(
                "app.automation_orchestrator.run_orchestrated_agent_phase",
                return_value=result,
            ),
            patch("app.automation_runner._notify_run_result") as notify,
            patch("app.automation_runner.charge_automation_run"),
            patch("app.points.get_balance", return_value=1000),
        ):
            terminal = run_task_with_scripts(task["id"], "schedule", started=RUN_DATE)
        self.assertEqual(terminal["status"], "partial")
        self.assertEqual(terminal["outcome_status"], "partial")
        self.assertEqual(terminal["outcome_status"], terminal["status"])
        self.assertTrue(terminal["warning"])
        self.assertIsNotNone(terminal["report_quality_band"])
        self.assertEqual(notify.call_args.kwargs["outcome_status"], "partial")
        with get_conn() as conn:
            stored = conn.execute(
                "SELECT status, outcome_status, report_quality_score, "
                "report_quality_band FROM automation_run WHERE id = ?",
                (terminal["run_id"],),
            ).fetchone()
        self.assertEqual(stored["status"], "partial")
        self.assertEqual(stored["outcome_status"], "partial")
        self.assertIsNotNone(stored["report_quality_band"])


if __name__ == "__main__":
    unittest.main()
