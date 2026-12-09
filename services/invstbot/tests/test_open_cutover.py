"""开放库对得上就读样本字段；对不上返回 None，调用方临时仍读 fin-data。"""

from __future__ import annotations

import unittest

import httpx

from app.open_cutover import _realtime_target, partition_realtime, try_read
from app.open_financedb import OpenFinanceDbClient


class _Rows:
    def __init__(self) -> None:
        self.paths: list[str] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.paths.append(request.url.path)
        return httpx.Response(
            200,
            json={
                "dataset_id": "hk_daily",
                "fields": ["ts_code", "close"],
                "rows": [{"ts_code": "00700.HK", "close": "380.500"}],
                "next_cursor": None,
                "page_count": 1,
            },
        )


class OpenCutoverTests(unittest.TestCase):
    def test_mapped_daily_keeps_the_upstream_string(self) -> None:
        handler = _Rows()
        client = OpenFinanceDbClient(
            api_key="fixture-key",
            transport=httpx.MockTransport(handler),
        )
        payload = try_read(
            "/api/v1/findata/hk/quote/daily",
            {"ts_code": "700"},
            client=client,
        )
        self.assertIsNotNone(payload)
        assert payload is not None
        self.assertEqual(payload["rows"][0]["close"], "380.500")
        self.assertIsInstance(payload["rows"][0]["close"], str)
        self.assertEqual(payload["source"], "open:hk_daily")
        self.assertEqual(handler.paths, ["/v1/datasets/hk_daily/rows"])

    def test_symbol_dataset_without_a_code_stays_on_fin_data(self) -> None:
        handler = _Rows()
        client = OpenFinanceDbClient(
            api_key="fixture-key",
            transport=httpx.MockTransport(handler),
        )
        self.assertIsNone(
            try_read(
                "/api/v1/sources/tushare_finance/stock-info",
                {},
                client=client,
            )
        )
        self.assertEqual(handler.paths, [])

    def test_missing_dataset_stays_out_of_the_open_client(self) -> None:
        for path in (
            "/api/v1/composite/a-share-overview",
            "/api/v1/paper-trade/positions",
            "/api/v1/screen/execute",
            "/api/v1/realtime/precious-metals",
            "/api/v1/realtime/sge",
            "/api/v1/web/quote",
            "/api/v1/instruments",
        ):
            with self.subTest(path=path):
                self.assertIsNone(try_read(path, {"symbols": "usAAPL"}))

    def test_shenzhen_000_is_a_stock_and_shanghai_000_is_an_index(self) -> None:
        self.assertEqual(_realtime_target("sz000001"), ("rt_k", "000001.SZ"))
        self.assertEqual(_realtime_target("000001.SZ"), ("rt_k", "000001.SZ"))
        self.assertEqual(_realtime_target("sh000001"), ("rt_idx_k", "000001.SH"))
        self.assertEqual(_realtime_target("000001.SH"), ("rt_idx_k", "000001.SH"))
        self.assertEqual(_realtime_target("sz399006"), ("rt_idx_k", "399006.SZ"))
        self.assertEqual(_realtime_target("sh600519"), ("rt_k", "600519.SH"))
        self.assertEqual(_realtime_target("sh510300"), ("rt_etf_k", "510300.SH"))
        self.assertEqual(_realtime_target("sh518880"), ("rt_etf_k", "518880.SH"))
        self.assertEqual(_realtime_target("sz159915"), ("rt_etf_k", "159915.SZ"))
        self.assertEqual(_realtime_target("sh501018"), ("rt_etf_k", "501018.SH"))
        self.assertEqual(_realtime_target("sh508000"), ("rt_etf_k", "508000.SH"))
        self.assertEqual(_realtime_target("sz180101"), ("rt_etf_k", "180101.SZ"))
        self.assertIsNone(_realtime_target("sh880001"))
        self.assertIsNone(_realtime_target("sh881001"))
        self.assertIsNone(_realtime_target("sh900901"))
        self.assertIsNone(_realtime_target("sz200001"))
        self.assertIsNone(_realtime_target("sh204001"))
        self.assertIsNone(_realtime_target("sz131810"))
        self.assertIsNone(_realtime_target("bj830001"))
        self.assertEqual(_realtime_target("bj920001"), ("rt_k", "920001.BJ"))
        self.assertEqual(_realtime_target("801010.SI"), ("rt_sw_k", "801010.SI"))

    def test_rows_over_1000_page_with_cursor_and_restart_after_409(self) -> None:
        calls: list[tuple[str | None, str | None]] = []
        state = {"n": 0}

        def handler(request: httpx.Request) -> httpx.Response:
            limit = request.url.params.get("limit")
            cursor = request.url.params.get("cursor")
            calls.append((limit, cursor))
            self.assertLessEqual(int(limit or "0"), 1000)
            state["n"] += 1
            if state["n"] == 1:
                rows = [{"ts_code": "AAPL", "close": "190.10"} for _ in range(1000)]
                return httpx.Response(
                    200,
                    json={
                        "dataset_id": "us_daily",
                        "fields": ["ts_code", "close"],
                        "rows": rows,
                        "next_cursor": "page-2",
                        "page_count": 2,
                    },
                )
            if state["n"] == 2:
                return httpx.Response(
                    409,
                    json={"error_code": "cursor_expired", "message": "cursor expired"},
                )
            if cursor is None:
                rows = [{"ts_code": "AAPL", "close": "190.10"} for _ in range(1000)]
                return httpx.Response(
                    200,
                    json={
                        "dataset_id": "us_daily",
                        "fields": ["ts_code", "close"],
                        "rows": rows,
                        "next_cursor": "page-2b",
                        "page_count": 2,
                    },
                )
            rows = [{"ts_code": "AAPL", "close": "191.20"} for _ in range(200)]
            return httpx.Response(
                200,
                json={
                    "dataset_id": "us_daily",
                    "fields": ["ts_code", "close"],
                    "rows": rows,
                    "next_cursor": None,
                    "page_count": 2,
                },
            )

        client = OpenFinanceDbClient(
            api_key="fixture-open-key",
            transport=httpx.MockTransport(handler),
        )
        payload = try_read(
            "/api/v1/findata/us/quote/daily",
            {"ts_code": "AAPL", "limit": 1500},
            client=client,
        )
        assert payload is not None
        self.assertEqual(
            calls,
            [("1000", None), ("500", "page-2"), ("1000", None), ("500", "page-2b")],
        )
        self.assertEqual(len(payload["rows"]), 1200)
        self.assertEqual(payload["rows"][0]["close"], "190.10")
        self.assertIsInstance(payload["rows"][0]["close"], str)
        self.assertEqual(payload["rows"][-1]["close"], "191.20")
        self.assertIsInstance(payload["rows"][-1]["close"], str)
        self.assertIsNone(payload["next_cursor"])

    def test_realtime_partition_keeps_symbols_without_a_live_table(self) -> None:
        opened, pending = partition_realtime(
            ["sh600519", "hk00700", "usAAPL", "hf_XAU"]
        )
        self.assertIn("sh600519", opened)
        self.assertIn("hk00700", opened)
        self.assertIn("usAAPL", pending)
        self.assertIn("hf_XAU", pending)

    def test_hk_adjfactor_and_daily_adj_normalize_bare_codes(self) -> None:
        seen: list[tuple[str, str | None]] = []

        def handler(request: httpx.Request) -> httpx.Response:
            seen.append((request.url.path, request.url.params.get("code")))
            return httpx.Response(
                200,
                json={
                    "dataset_id": request.url.path.split("/")[3],
                    "fields": ["ts_code", "cum_adjfactor"],
                    "rows": [{"ts_code": "00700.HK", "cum_adjfactor": "1.5"}],
                    "next_cursor": None,
                    "page_count": 1,
                },
            )

        client = OpenFinanceDbClient(
            api_key="fixture-open-key",
            transport=httpx.MockTransport(handler),
        )
        try_read("/api/v1/findata/hk/quote/adj-factor", {"ts_code": "700"}, client=client)
        try_read("/api/v1/findata/hk/quote/daily-adj", {"ts_code": "00700"}, client=client)
        self.assertEqual(
            seen,
            [
                ("/v1/datasets/hk_adjfactor/rows", "00700.HK"),
                ("/v1/datasets/hk_daily_adj/rows", "00700.HK"),
            ],
        )


if __name__ == "__main__":
    unittest.main()
