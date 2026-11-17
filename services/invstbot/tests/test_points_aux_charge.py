# -*- coding: utf-8 -*-
"""辅助 Agent 调用的点数计费：judge / summarize / build / generate。"""

from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

_db = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
_db.close()
_prev_db = os.environ.get("DB_PATH")
_prev_sched = os.environ.get("MYFUND_SCHEDULER_ENABLED")
os.environ["DB_PATH"] = _db.name
os.environ["MYFUND_AGIM_ENABLED"] = "0"
os.environ["MYFUND_SCHEDULER_ENABLED"] = "0"


def setUpModule():
    os.environ["DB_PATH"] = _db.name
    os.environ["MYFUND_AGIM_ENABLED"] = "0"
    os.environ["MYFUND_SCHEDULER_ENABLED"] = "0"


def tearDownModule():
    if _prev_db is None:
        os.environ.pop("DB_PATH", None)
    else:
        os.environ["DB_PATH"] = _prev_db
    if _prev_sched is None:
        os.environ.pop("MYFUND_SCHEDULER_ENABLED", None)
    else:
        os.environ["MYFUND_SCHEDULER_ENABLED"] = _prev_sched


from app.automation_creator import (  # noqa: E402
    fallback_task_draft_json,
    generate_task_prompt as creator_generate_task_prompt,
)
from app.automation_runner import (  # noqa: E402
    _summarize_for_push,
    charge_llm_result,
    generate_task_prompt as legacy_generate_task_prompt,
)
from app.build_planner import _extract_params, generate_prompt  # noqa: E402
from app.db import get_conn, init_db  # noqa: E402
from app.pending_charges import replay_pending_charges  # noqa: E402
from app.points import (  # noqa: E402
    InsufficientPointsError,
    adjust_points,
    get_balance,
    grant_signup,
)
from app.scripts_runner import run_task_with_scripts  # noqa: E402


USER_ID = 1
BUILD_STARTED_AT = "2026-08-28 12:00:00"
FOUR = (
    "## 目标\n生成任务\n"
    "## 任务内容\n读取数据\n"
    "## 自检方式\n核对结果\n"
    "## 输出约束\n中文 Markdown\n"
)


class _Proc:
    def __init__(self, stdout="", stderr="", returncode=0):
        self.stdout = stdout
        self.stderr = stderr
        self.returncode = returncode


def _llm_result(answer: str, *, model: str = "flash", usage=None) -> dict:
    return {"ok": True, "answer": answer, "model": model, "usage": usage}


def _consume_rows(ref_prefix: str = ""):
    with get_conn() as conn:
        if ref_prefix:
            return conn.execute(
                "SELECT * FROM user_point_transaction "
                "WHERE user_id = ? AND type = 'consume' AND ref_id LIKE ? ORDER BY id",
                (USER_ID, ref_prefix + "%"),
            ).fetchall()
        return conn.execute(
            "SELECT * FROM user_point_transaction "
            "WHERE user_id = ? AND type = 'consume' ORDER BY id",
            (USER_ID,),
        ).fetchall()


class AuxiliaryChargeSetup(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        init_db()
        with get_conn() as conn:
            conn.execute(
                "INSERT OR IGNORE INTO user (id, username, password_hash) "
                "VALUES (?, ?, ?)",
                (USER_ID, "aux_charge_user", "not-a-real-password-hash"),
            )
            grant_signup(USER_ID, conn=conn)


class ChargeHelperTests(AuxiliaryChargeSetup):
    def test_missing_usage_uses_character_estimate_and_same_ref_is_idempotent(self):
        prompt = "提问" * 2000
        result = _llm_result("回答" * 2000, usage=None)
        charge_llm_result(USER_ID, result, prompt, "judge:42:fixed")
        charge_llm_result(USER_ID, result, prompt, "judge:42:fixed")

        rows = _consume_rows("judge:42:fixed")
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["tokens_input"], 1000)
        self.assertEqual(rows[0]["tokens_output"], 1000)
        # 缺省价 1/2：round(1000/2000*1)+round(1000/2000*2)=0+1
        self.assertEqual(rows[0]["points"], 1)

    def test_charge_exception_is_swallowed(self):
        result = _llm_result(
            "摘要", usage={"input_tokens": 1000, "output_tokens": 1000}
        )
        with patch(
            "app.automation_runner.consume_points",
            side_effect=RuntimeError("database unavailable"),
        ):
            self.assertIsNone(
                charge_llm_result(USER_ID, result, "prompt", "sum:exception")
            )

    def test_insufficient_points_is_raised_and_replayed_after_top_up(self):
        result = _llm_result(
            "摘要", usage={"input_tokens": 1000, "output_tokens": 1000}
        )
        adjust_points(USER_ID, -get_balance(USER_ID), "清空余额")
        with self.assertRaises(InsufficientPointsError):
            charge_llm_result(USER_ID, result, "prompt", "aux-replay-1")
        self.assertEqual(_consume_rows("aux-replay-1"), [])
        adjust_points(USER_ID, 20, "充值后补扣")
        replayed = replay_pending_charges(USER_ID)
        self.assertGreaterEqual(replayed, 1)
        rows = _consume_rows("aux-replay-1")
        self.assertEqual(len(rows), 1)
        self.assertEqual(
            charge_llm_result(USER_ID, result, "prompt", "aux-replay-1"),
            get_balance(USER_ID),
        )
        self.assertEqual(len(_consume_rows("aux-replay-1")), 1)


class JudgeChargeTests(AuxiliaryChargeSetup):
    def setUp(self):
        need = 1000 - get_balance(USER_ID)
        if need > 0:
            adjust_points(USER_ID, need, "judge 用例补点")

    def test_deterministic_judge_miss_does_not_call_or_charge_agent(
        self,
    ):
        task = {
            "id": 42,
            "user_id": USER_ID,
            "name": "judge test",
            "description": "demo",
        }
        pkg = {
            "pipeline": ["fetch.py"],
            "judge": "judge.py",
            "needs_harness": True,
            "_dir": tempfile.mkdtemp(prefix="aux-judge-"),
        }
        scripts = {
            "ok": True,
            "data": {"hit": False, "detail": "deterministic miss"},
        }
        verdict = _llm_result(
            '{"hit": false, "reason": "not enough"}',
            usage={"input_tokens": 1000, "output_tokens": 1000},
        )
        with (
            tempfile.TemporaryDirectory(prefix="aux-judge-artifacts-") as artifacts,
            patch("app.config.ARTIFACTS_ROOT", artifacts),
            patch("app.scripts_runner.load_task_package", return_value=pkg),
            patch("app.automation_runner._load_task", return_value=task),
            patch("app.scripts_runner.run_script", return_value=scripts),
            patch("app.automation_runner._insert_run", return_value=701),
            patch(
                "app.automation_runner._now_local",
                return_value=datetime(2026, 8, 28, 12, 34, 56),
            ),
            patch("app.automation_runner._notify_run_result"),
            patch(
                "app.automation_runner.invoke_agent", return_value=verdict
            ) as mock_agent,
        ):
            first = run_task_with_scripts(42, "schedule")
            second = run_task_with_scripts(42, "schedule")

        self.assertEqual(first["status"], "silent")
        self.assertEqual(second["status"], "silent")
        mock_agent.assert_not_called()
        self.assertEqual(_consume_rows("judge:42:2026-08-28 12:34:56"), [])


class SummarizeChargeTests(AuxiliaryChargeSetup):
    def test_summarize_success_is_charged_once_per_run_and_charge_failure_keeps_answer(
        self,
    ):
        result = _llm_result(
            "这是完整摘要。" * 20,
            usage={"input_tokens": 1000, "output_tokens": 1000},
        )
        with patch("app.automation_runner.invoke_agent", return_value=result):
            first = _summarize_for_push("报告正文", USER_ID, 801)
            second = _summarize_for_push("报告正文", USER_ID, 801)
        self.assertEqual(first, second)
        self.assertEqual(len(_consume_rows("sum:801")), 1)

        with (
            patch("app.automation_runner.invoke_agent", return_value=result),
            patch(
                "app.automation_runner.consume_points",
                side_effect=RuntimeError("points down"),
            ),
        ):
            unchanged = _summarize_for_push("报告正文", USER_ID, 802)
        self.assertEqual(unchanged, result["answer"])

        with (
            patch("app.automation_runner.get_balance", return_value=0),
            patch("app.automation_runner.invoke_agent") as mock_agent,
        ):
            skipped = _summarize_for_push(
                "报告正文已经写完。结论已出，请按摘要推送。", USER_ID, 803
            )
        mock_agent.assert_not_called()
        self.assertTrue(skipped)


class BuildChargeTests(AuxiliaryChargeSetup):
    def test_build_prompt_and_param_calls_have_distinct_idempotent_refs(self):
        task = {
            "id": 900,
            "user_id": USER_ID,
            "name": "构建测试",
            "description": "抽取阈值",
            "task_type": "W3_CONDITION",
            "symbols": ["000001.SZ"],
            "prompt": "",
            "notify_channel": "wechat",
            "schedule_type": "interval",
            "schedule_value": "30m",
            "timezone": "Asia/Shanghai",
            "build_started_at": BUILD_STARTED_AT,
        }
        params_answer = json.dumps(
            {
                "symbol": "000001.SZ",
                "market": "A",
                "field": "last",
                "operator": "below",
                "threshold": 10,
                "interval": "30m",
            },
            ensure_ascii=False,
        )
        result_prompt = _llm_result(
            fallback_task_draft_json(task),
            usage={"input_tokens": 1000, "output_tokens": 1000},
        )
        result_params = _llm_result(
            params_answer, usage={"input_tokens": 1000, "output_tokens": 1000}
        )
        with patch(
            "app.automation_runner.invoke_agent",
            side_effect=[result_prompt, result_params, result_prompt, result_params],
        ):
            self.assertIn("## 执行指引", generate_prompt(task))
            self.assertEqual(_extract_params(task)["symbol"], "000001.SZ")
            self.assertIn("## 执行指引", generate_prompt(task))
            self.assertEqual(_extract_params(task)["symbol"], "000001.SZ")

        rows = _consume_rows("build:900:" + BUILD_STARTED_AT)
        self.assertEqual(
            [row["ref_id"] for row in rows],
            [
                "build:900:" + BUILD_STARTED_AT + ":prompt",
                "build:900:" + BUILD_STARTED_AT + ":params",
            ],
        )


class GenerateChargeTests(AuxiliaryChargeSetup):
    def test_creator_generate_and_legacy_generate_are_charged_on_success_only(self):
        req = {
            "name": "生成测试",
            "description": "测试",
            "task_type": "W6_SCHEDULED_REPORT",
            "symbols": ["000001.SZ"],
            "request_id": "http-request-1",
        }
        creator_answer = fallback_task_draft_json(
            {**req, "schedule_type": "daily", "schedule_value": "18:00"}
        )
        with patch(
            "app.automation_runner.invoke_agent",
            return_value={
                "ok": True,
                "answer": creator_answer,
                "model": "creator-model",
                "usage": {"input_tokens": 1000, "output_tokens": 1000},
            },
        ):
            generated = creator_generate_task_prompt(req, user_id=USER_ID)
            self.assertIn("## 执行指引", generated)
            self.assertIn("## 汇报指引", generated)

        with patch(
            "app.automation_runner.invoke_agent",
            return_value=_llm_result(
                FOUR,
                model="legacy-model",
                usage={"input_tokens": 1000, "output_tokens": 1000},
            ),
        ):
            self.assertIn(
                "## 目标",
                legacy_generate_task_prompt(
                    "生成测试", "测试", "W6_SCHEDULED_REPORT", ["000001.SZ"], USER_ID
                ),
            )

        self.assertEqual(len(_consume_rows("gen:")), 2)
        with patch(
            "app.automation_runner.invoke_agent",
            return_value={
                "ok": True,
                "answer": creator_answer,
                "model": "creator-model",
                "usage": {"input_tokens": 1000, "output_tokens": 1000},
            },
        ):
            creator_generate_task_prompt(req, user_id=USER_ID)
        self.assertEqual(len(_consume_rows("gen:http-request-1")), 1)
        with patch(
            "app.automation_runner.invoke_agent",
            return_value={"ok": False, "answer": "", "error": "down"},
        ):
            creator_generate_task_prompt(req, user_id=USER_ID)
        self.assertEqual(len(_consume_rows("gen:")), 2)


if __name__ == "__main__":
    unittest.main()
