# -*- coding: utf-8 -*-
"""A 股日线与实时报价适配：代码、分批、字符串小数、未对齐字段。"""
from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path

_TMP = tempfile.mkdtemp(prefix="a-share-open-")
os.environ["DB_ENGINE"] = "sqlite"
os.environ["DB_PATH"] = str(Path(_TMP) / "test.db")
os.environ.pop("FINANCEDB_API_KEY", None)

import httpx  # noqa: E402

from app.a_share_open import (  # noqa: E402
    a_share_equity_open_code,
    fetch_daily_rows,
    fetch_realtime_quotes,
)
from app.open_financedb import OpenFinanceDbClient  # noqa: E402

FIXTURE_KEY = "fixture-key-not-a-secret"


def _json(status: int, payload: dict, headers: dict | None = None) -> httpx.Response:
    return httpx.Response(status, json=payload, headers=headers or {})


class AShareOpenTests(unittest.TestCase):
    def test_code_boundary_leaves_index_hk_and_etf(self) -> None:
        self.assertEqual(a_share_equity_open_code("sh600519"), "600519.SH")
        self.assertEqual(a_share_equity_open_code("000001"), "000001.SZ")
        self.assertEqual(a_share_equity_open_code("430047"), "430047.BJ")
        self.assertIsNone(a_share_equity_open_code("sh000001"))
        self.assertIsNone(a_share_equity_open_code("sz399001"))
        self.assertIsNone(a_share_equity_open_code("hk00700"))
        self.assertIsNone(a_share_equity_open_code("588200"))

    def test_daily_keeps_decimal_strings_and_uses_code(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            self.assertEqual(request.url.path, "/v1/datasets/daily/rows")
            self.assertEqual(request.url.params["code"], "600000.SH")
            self.assertNotIn("ts_code", request.url.params)
            return _json(
                200,
                {
                    "dataset_id": "daily",
                    "fields": ["close"],
                    "rows": [{"trade_date": "20261204", "close": "10.25", "vol": "100"}],
                    "next_cursor": None,
                    "page_count": 1,
                },
            )

        rows = fetch_daily_rows(
            "600000.SH",
            limit=2,
            client=OpenFinanceDbClient(
                api_key=FIXTURE_KEY, transport=httpx.MockTransport(handler)
            ),
        )
        self.assertEqual(rows[0]["close"], "10.25")
        self.assertIsInstance(rows[0]["close"], str)

    def test_realtime_batches_and_does_not_hide_partial(self) -> None:
        seen: list[str] = []

        def handler(request: httpx.Request) -> httpx.Response:
            codes = request.url.params["codes"]
            seen.append(codes)
            self.assertLessEqual(len(codes.split(",")), 20)
            self.assertEqual(request.url.path, "/v1/realtime/rt_k")
            if codes.startswith("000001.SZ"):
                return _json(
                    429,
                    {"error_code": "rate_limited", "message": "稍后重试"},
                    {"Retry-After": "1"},
                )
            first = codes.split(",")[0]
            return _json(
                200,
                {
                    "dataset_id": "rt_k",
                    "status": "partial",
                    "rows": [{"ts_code": first, "close": 10.5, "source_time": "2026-12-07T07:00:00Z"}],
                    "missing_codes": ["600001.SH"],
                },
            )

        codes = [f"{600000 + i}.SH" for i in range(20)] + ["000001.SZ"]
        result = fetch_realtime_quotes(
            codes,
            client=OpenFinanceDbClient(
                api_key=FIXTURE_KEY, transport=httpx.MockTransport(handler)
            ),
        )
        self.assertEqual(len(seen), 2)
        self.assertTrue(result["partial"])
        self.assertIn("600001.SH", result["missing_codes"])
        self.assertEqual(result["failed_batches"][0]["error_code"], "rate_limited")
        self.assertIsNone(result["items"][0]["change"])
        self.assertEqual(result["items"][0]["last"], 10.5)
        self.assertEqual(result["items"][0]["last_from"], "close")
        self.assertIn("源没有该字段", result["unavailable_fields"]["change_percent"])
        self.assertNotIn(FIXTURE_KEY, str(result))


if __name__ == "__main__":
    unittest.main()
