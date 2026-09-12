# -*- coding: utf-8 -*-
"""D 类：上游 4xx 无损翻译、分类文案、设施故障不计入调用失败率。"""
from __future__ import annotations

import os
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

os.environ.setdefault("DB_ENGINE", "sqlite")
os.environ.setdefault("MYFUND_DB_NAME", "myfund_test")
os.environ.setdefault("ALLOW_DEV_SECRET", "1")
os.environ.setdefault("MYFUND_SCHEDULER_ENABLED", "0")
os.environ.setdefault("MYFUND_AGIM_ENABLED", "0")
os.environ.setdefault("MYFUND_PROPOSAL_ENABLED", "0")

from fastapi import HTTPException  # noqa: E402

from app.agent_tools import _fail_code_for_proxy_http  # noqa: E402
from app.proxy import _upstream_http_payload  # noqa: E402
from app.screen_badcase_store import counts_as_call_failure  # noqa: E402

_CONTRACT_KEYS = ("error_code", "upstream_status", "retryable", "detail", "message")
_LEGACY_CATCHALL = "参数/路径不合法，请修正后重试，勿原样重复"


def _days_overflow_detail() -> list[dict]:
    return [
        {
            "type": "less_than_equal",
            "loc": ["query", "days"],
            "msg": "Input should be less than or equal to 365",
            "input": "400",
            "ctx": {"le": 365},
        }
    ]


def _missing_trade_date_detail() -> list[dict]:
    return [
        {
            "type": "missing",
            "loc": ["query", "trade_date"],
            "msg": "Field required",
            "input": None,
        }
    ]


class TestPydanticTranslation(unittest.TestCase):
    def test_days_overflow_maps_range_fields_and_hint(self):
        payload = _upstream_http_payload(422, _days_overflow_detail())
        self.assertEqual(payload["error_code"], "value_out_of_range")
        self.assertEqual(payload["fields"], ["days"])
        self.assertIn("365", payload["hint"])
        self.assertIn("days", payload["hint"])
        self.assertIn("取值越界", payload["message"])
        self.assertIn("days", payload["message"])
        self.assertIn("365", payload["message"])
        self.assertFalse(payload["retryable"])
        self.assertNotIn(_LEGACY_CATCHALL, payload["message"])

    def test_missing_trade_date_maps_missing_param(self):
        payload = _upstream_http_payload(422, {"detail": _missing_trade_date_detail()})
        self.assertEqual(payload["error_code"], "missing_param")
        self.assertEqual(payload["fields"], ["trade_date"])
        self.assertIn("必填", payload["hint"])
        self.assertIn("trade_date", payload["hint"])
        self.assertIn("缺参", payload["message"])
        self.assertIn("trade_date", payload["message"])
        self.assertFalse(payload["retryable"])

    def test_int_parsing_maps_invalid_format(self):
        payload = _upstream_http_payload(
            422,
            [
                {
                    "type": "int_parsing",
                    "loc": ["query", "days"],
                    "msg": "Input should be a valid integer",
                    "input": "abc",
                }
            ],
        )
        self.assertEqual(payload["error_code"], "invalid_format")
        self.assertEqual(payload["fields"], ["days"])
        self.assertIn("整数", payload["hint"])
        self.assertIn("格式非法", payload["message"])
        self.assertIn("days", payload["message"])
        self.assertNotIn(_LEGACY_CATCHALL, payload["message"])

    def test_literal_error_maps_bad_enum(self):
        payload = _upstream_http_payload(
            422,
            [
                {
                    "type": "literal_error",
                    "loc": ["query", "metric"],
                    "msg": "Input should be 'gsr' or 'xau'",
                    "input": "foo",
                    "ctx": {"expected": "'gsr' or 'xau'"},
                }
            ],
        )
        self.assertEqual(payload["error_code"], "bad_enum")
        self.assertEqual(payload["fields"], ["metric"])
        self.assertIn("枚举非法", payload["message"])
        self.assertIn("metric", payload["hint"])


class TestPlaintextAndStructuredMessages(unittest.TestCase):
    def test_plaintext_404_is_data_not_found(self):
        payload = _upstream_http_payload(404, "标的未收录")
        self.assertEqual(payload["error_code"], "data_not_found")
        self.assertIn("数据不存在", payload["message"])
        self.assertIn("标的未收录", payload["message"])
        self.assertIn("标的未收录", payload["detail"])
        self.assertFalse(payload["retryable"])
        self.assertNotIn(_LEGACY_CATCHALL, payload["message"])
        self.assertTrue(payload.get("hint"))

    def test_structured_missing_codes_keeps_code_and_class_prefix(self):
        payload = _upstream_http_payload(
            400,
            {
                "error_code": "missing_codes",
                "message": "缺少 codes 参数，须带 .SH/.SZ 后缀",
            },
        )
        self.assertEqual(payload["error_code"], "missing_codes")
        self.assertIn("缺参", payload["message"])
        self.assertIn("缺少 codes 参数", payload["message"])
        self.assertIn("codes 为必填", payload["hint"])
        self.assertNotIn(_LEGACY_CATCHALL, payload["message"])

    def test_structured_invalid_date_uses_format_class(self):
        payload = _upstream_http_payload(
            400,
            {
                "error_code": "invalid_date",
                "message": "trade_date 须为 YYYYMMDD",
            },
        )
        self.assertEqual(payload["error_code"], "invalid_date")
        self.assertIn("格式非法", payload["message"])
        self.assertIn("YYYYMMDD", payload["message"])
        self.assertNotIn(_LEGACY_CATCHALL, payload["message"])

    def test_structured_bad_metric_uses_enum_class(self):
        payload = _upstream_http_payload(
            400,
            {"error_code": "bad_metric", "message": "metric 仅支持 gsr/xau"},
        )
        self.assertEqual(payload["error_code"], "bad_metric")
        self.assertIn("枚举非法", payload["message"])
        self.assertIn("gsr/xau", payload["message"])

    def test_hint_does_not_invent_numbers_without_ctx(self):
        payload = _upstream_http_payload(
            422,
            [
                {
                    "type": "less_than_equal",
                    "loc": ["query", "days"],
                    "msg": "Input should be less than or equal",
                    "input": "400",
                }
            ],
        )
        self.assertEqual(payload["error_code"], "value_out_of_range")
        self.assertNotRegex(payload["hint"], r"\d+")
        self.assertIn("days", payload["hint"])


class TestInfrastructureNotCallFailure(unittest.TestCase):
    def test_503_504_are_unavailable_and_excluded_from_call_failure_rate(self):
        payload_503 = _upstream_http_payload(503, "unavailable")
        payload_504 = _upstream_http_payload(504, "gateway timeout")
        self.assertEqual(payload_503["error_code"], "upstream_fault")
        self.assertTrue(payload_503["retryable"])
        self.assertIn("上游不可用、可重试", payload_503["message"])
        self.assertEqual(payload_504["error_code"], "upstream_fault")
        self.assertTrue(payload_504["retryable"])
        self.assertIn("上游不可用、可重试", payload_504["message"])

        timeout = HTTPException(
            status_code=504,
            detail={"error_code": "upstream_timeout", "message": "超时"},
        )
        fault = HTTPException(
            status_code=502,
            detail={"error_code": "upstream_fault", "message": "故障"},
        )
        unavailable = HTTPException(
            status_code=503,
            detail={"error_code": "upstream_unavailable", "message": "不可用"},
        )
        self.assertEqual(_fail_code_for_proxy_http(timeout), "upstream_timeout")
        self.assertEqual(_fail_code_for_proxy_http(fault), "upstream_http_error")
        self.assertEqual(_fail_code_for_proxy_http(unavailable), "upstream_http_error")
        self.assertFalse(counts_as_call_failure("upstream_timeout"))
        self.assertFalse(counts_as_call_failure("upstream_http_error"))
        self.assertFalse(counts_as_call_failure("upstream_unreachable"))
        self.assertFalse(counts_as_call_failure("upstream_fault"))
        self.assertFalse(counts_as_call_failure("upstream_unavailable"))
        self.assertTrue(counts_as_call_failure("upstream_reject"))
        self.assertTrue(counts_as_call_failure("validation"))
        self.assertTrue(counts_as_call_failure("value_out_of_range"))
        self.assertFalse(counts_as_call_failure("policy_blocked"))

    def test_client_errors_still_count_as_call_failure(self):
        overflow = HTTPException(
            status_code=422,
            detail=_upstream_http_payload(422, _days_overflow_detail()),
        )
        missing = HTTPException(
            status_code=422,
            detail=_upstream_http_payload(422, _missing_trade_date_detail()),
        )
        not_found = HTTPException(
            status_code=404,
            detail=_upstream_http_payload(404, "标的未收录"),
        )
        self.assertEqual(_fail_code_for_proxy_http(overflow), "value_out_of_range")
        self.assertEqual(_fail_code_for_proxy_http(missing), "validation")
        self.assertEqual(_fail_code_for_proxy_http(not_found), "upstream_reject")
        self.assertTrue(counts_as_call_failure(_fail_code_for_proxy_http(overflow)))
        self.assertTrue(counts_as_call_failure(_fail_code_for_proxy_http(missing)))
        self.assertTrue(counts_as_call_failure(_fail_code_for_proxy_http(not_found)))


class TestContractCompatibility(unittest.TestCase):
    def test_required_fields_never_dropped(self):
        samples = (
            _upstream_http_payload(422, _days_overflow_detail()),
            _upstream_http_payload(422, _missing_trade_date_detail()),
            _upstream_http_payload(
                422,
                [
                    {
                        "type": "int_parsing",
                        "loc": ["query", "limit"],
                        "msg": "Input should be a valid integer",
                        "input": "x",
                    }
                ],
            ),
            _upstream_http_payload(404, "标的未收录"),
            _upstream_http_payload(400, "query_is_empty"),
            _upstream_http_payload(503, "unavailable"),
            _upstream_http_payload(504, "timeout"),
            _upstream_http_payload(
                400,
                {
                    "error_code": "missing_codes",
                    "message": "缺少 codes 参数，须带 .SH/.SZ 后缀",
                },
            ),
            _upstream_http_payload(
                400,
                {"detail": {"error": "invalid_parameters", "message": "缺参"}},
            ),
            _upstream_http_payload(
                503,
                {
                    "error": "realtime_conditions_busy",
                    "error_code": "queue_full",
                    "retryable": True,
                    "message": "条件选股在途请求已满，请稍后重试",
                },
            ),
        )
        for payload in samples:
            with self.subTest(error_code=payload.get("error_code")):
                for key in _CONTRACT_KEYS:
                    self.assertIn(key, payload)
                self.assertIsInstance(payload["error_code"], str)
                self.assertTrue(payload["error_code"])
                self.assertIsInstance(payload["retryable"], bool)
                self.assertIn("upstream_status", payload)
                self.assertIsInstance(payload["message"], str)
                self.assertNotIn(_LEGACY_CATCHALL, payload["message"])


if __name__ == "__main__":
    unittest.main()
