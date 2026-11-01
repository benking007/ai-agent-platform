# -*- coding: utf-8 -*-
from __future__ import annotations

import unittest

from app import mybot
from app.mybot_failure import (
    FAILURE_INSUFFICIENT_POINTS,
    failure_code_for_run,
    failure_code_from_envelope,
    insufficient_points_error_text,
)


class MybotFailureTests(unittest.TestCase):
    def test_failure_code_from_envelope(self):
        envelope = {
            "status": "insufficient_points",
            "error": {"code": "insufficient_points", "detail": "预估消耗 100 点"},
        }
        self.assertEqual(failure_code_from_envelope(envelope), FAILURE_INSUFFICIENT_POINTS)

    def test_failure_code_from_stored_error(self):
        self.assertEqual(
            failure_code_for_run(
                status="failed",
                error=insufficient_points_error_text("余额不足"),
            ),
            FAILURE_INSUFFICIENT_POINTS,
        )

    def test_expert_finish_values_tag_insufficient_points(self):
        values = mybot._expert_finish_values(
            {
                "status": "insufficient_points",
                "error": {
                    "code": "insufficient_points",
                    "detail": "预估消耗 2713 点，当前余额 474 点，请充值后再试",
                },
            }
        )
        self.assertEqual(values["status"], "failed")
        self.assertTrue(values["error"].startswith("insufficient_points:"))

    def test_run_dict_exposes_failure_code_not_public_error(self):
        row = {
            "id": 1,
            "bot_id": 2,
            "user_id": 3,
            "status": "failed",
            "user_message": "分析茅台",
            "answer": "",
            "error": insufficient_points_error_text("余额不足"),
            "created_at": "2026-01-01",
            "finished_at": "2026-01-01",
            "origin": "message",
            "progress_json": None,
            "proposal_id": None,
        }
        public = mybot._run_dict(row, turn_plan=None)
        self.assertEqual(public["failure_code"], FAILURE_INSUFFICIENT_POINTS)
        self.assertEqual(public["error"], "")


if __name__ == "__main__":
    unittest.main()
