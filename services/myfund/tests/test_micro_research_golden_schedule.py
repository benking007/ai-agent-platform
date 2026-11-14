"""Scheduled golden regression: recorded outcome, alert payloads, recovery, health."""
from __future__ import annotations

import asyncio
import json
import os
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

from app import config
from app import micro_research_golden_schedule as schedule

PASSED = {"ok": True, "cases": 10, "regressions": [], "undecided": [], "duration_ms": 1200, "results": []}
REGRESSED = {
    "ok": False, "cases": 10, "regressions": ["neg_dead_refresh"], "undecided": [], "duration_ms": 1300,
    "results": [{"id": "neg_dead_refresh", "matched": False, "outcome": "pass", "failed_stage": None,
                 "expected": {"outcome": "fail", "stage": "test"}}],
}


class GoldenScheduleTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.workspace = mock.patch.object(config, "MICRO_RESEARCH_DIR", Path(self.tmp.name), create=True)
        self.workspace.start()
        self.preflight = mock.patch("app.micro_research_validation.browser_preflight", return_value={"ok": True})
        self.preflight.start()
        self.sent = []
        self.alert = mock.patch.object(schedule, "send_alert", side_effect=lambda text: self.sent.append(text) or True)
        self.alert.start()

    def tearDown(self):
        self.alert.stop()
        self.preflight.stop()
        self.workspace.stop()
        self.tmp.cleanup()

    def run_with(self, report=None, **patches):
        target = mock.AsyncMock(return_value=report) if report is not None else mock.AsyncMock(**patches)
        with mock.patch("app.micro_research_golden.run_all", new=target):
            return asyncio.run(schedule.run_scheduled())

    def test_pass_records_without_alert(self):
        record = self.run_with(PASSED)
        self.assertEqual(record["status"], "passed")
        self.assertEqual(self.sent, [])
        latest = schedule.last_result()
        self.assertEqual((latest["status"], latest["cases"], latest["stale"]), ("passed", 10, False))

    def test_regression_alerts_with_cases_then_recovery_alerts_once(self):
        record = self.run_with(REGRESSED)
        self.assertEqual(record["status"], "regression")
        self.assertIn("neg_dead_refresh", self.sent[0])
        self.assertIn("期望 fail@test，实际 pass", self.sent[0])
        self.run_with(PASSED)
        self.assertIn("已恢复", self.sent[1])
        self.run_with(PASSED)
        self.assertEqual(len(self.sent), 2)
        history = (Path(self.tmp.name) / "golden" / "history.jsonl").read_text(encoding="utf-8").splitlines()
        self.assertEqual([json.loads(line)["status"] for line in history], ["regression", "passed", "passed"])

    def test_browser_outage_and_crash_alert(self):
        with mock.patch("app.micro_research_validation.browser_preflight", return_value={"ok": False, "reason": "no chromium"}):
            record = self.run_with(PASSED)
        self.assertEqual((record["status"], record["detail"]), ("browser_unavailable", "no chromium"))
        self.assertIn("浏览器不可用", self.sent[-1])
        record = self.run_with(side_effect=RuntimeError("boom"))
        self.assertEqual(record["status"], "error")
        self.assertIn("RuntimeError: boom", self.sent[-1])

    def test_history_is_bounded_and_stale_results_are_flagged(self):
        for _ in range(schedule.HISTORY_LIMIT + 5):
            schedule.record_result({"status": "passed", "finished_at": datetime.now(timezone.utc).isoformat()})
        history = (Path(self.tmp.name) / "golden" / "history.jsonl").read_text(encoding="utf-8").splitlines()
        self.assertEqual(len(history), schedule.HISTORY_LIMIT)
        old = (datetime.now(timezone.utc) - timedelta(hours=40)).isoformat()
        schedule.record_result({"status": "passed", "finished_at": old})
        self.assertTrue(schedule.last_result()["stale"])

    def test_exit_codes(self):
        for report, code in ((PASSED, 0), (REGRESSED, 1)):
            with mock.patch("app.micro_research_golden.run_all", new=mock.AsyncMock(return_value=report)), \
                    mock.patch("builtins.print"):
                self.assertEqual(schedule.main(), code)


class AlertDeliveryTests(unittest.TestCase):
    def test_payload_matches_robot_kind(self):
        self.assertEqual(schedule._payload("https://open.feishu.cn/open-apis/bot/v2/hook/x", "t"),
                         {"msg_type": "text", "content": {"text": "t"}})
        self.assertEqual(schedule._payload("https://oapi.dingtalk.com/robot/send?access_token=x", "t"),
                         {"msgtype": "text", "text": {"content": "t"}})
        self.assertEqual(schedule._payload("https://hooks.example.com/ops", "t"), {"text": "t"})

    def test_send_requires_configured_webhook_and_swallows_errors(self):
        import httpx
        with mock.patch.dict(os.environ, {"MYBOT_MICRO_GOLDEN_ALERT_WEBHOOK": ""}), mock.patch("httpx.post") as post:
            self.assertFalse(schedule.send_alert("t"))
        post.assert_not_called()
        with mock.patch.dict(os.environ, {"MYBOT_MICRO_GOLDEN_ALERT_WEBHOOK": "https://hooks.example.com/ops"}), \
                mock.patch("httpx.post", side_effect=httpx.ConnectError("down")):
            self.assertFalse(schedule.send_alert("t"))
        response = mock.Mock()
        with mock.patch.dict(os.environ, {"MYBOT_MICRO_GOLDEN_ALERT_WEBHOOK": "https://hooks.example.com/ops"}), \
                mock.patch("httpx.post", return_value=response) as post:
            self.assertTrue(schedule.send_alert("t"))
        self.assertEqual(post.call_args.kwargs["json"], {"text": "t"})


if __name__ == "__main__":
    unittest.main()
