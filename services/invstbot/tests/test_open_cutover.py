"""开放库对得上就读样本字段；对不上返回 None，调用方临时仍读 fin-data。"""

from __future__ import annotations

import unittest

import httpx

from app.open_cutover import partition_realtime, try_read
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

    def test_realtime_partition_keeps_symbols_without_a_live_table(self) -> None:
        opened, pending = partition_realtime(
            ["sh600519", "hk00700", "usAAPL", "hf_XAU"]
        )
        self.assertIn("sh600519", opened)
        self.assertIn("hk00700", opened)
        self.assertIn("usAAPL", pending)
        self.assertIn("hf_XAU", pending)


if __name__ == "__main__":
    unittest.main()
