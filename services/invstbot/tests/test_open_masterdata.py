"""主数据和财务报表适配：游标、原类型、不能当查询参数的字段。"""
from __future__ import annotations

import json
import unittest
from unittest.mock import AsyncMock, patch

from app.open_financedb import DatasetRows, OpenFinanceDbError
from app.open_masterdata import fetch_all_rows, fetch_point


def _page(dataset_id, rows, cursor):
    return DatasetRows(
        dataset_id=dataset_id,
        rows=rows,
        fields=list(rows[0]) if rows else [],
        next_cursor=cursor,
        page_count=len(rows),
        raw={"rows": rows, "next_cursor": cursor},
    )


class _Pages:
    def __init__(self, pages, *, fail_on_cursor=False):
        self.pages = list(pages)
        self.calls = []
        self.fail_on_cursor = fail_on_cursor

    def get_rows(self, dataset_id, **kwargs):
        self.calls.append((dataset_id, dict(kwargs)))
        if self.fail_on_cursor and kwargs.get("cursor"):
            raise OpenFinanceDbError(
                "cursor expired", status=409, error_code="cursor_conflict"
            )
        if not self.pages:
            raise AssertionError("unexpected extra page")
        return self.pages.pop(0)


class OpenBasicSelectionTests(unittest.TestCase):
    def test_listed_filter_drops_delisted_and_otc(self):
        from app.security_master import _map_row, select_open_basic_rows

        stocks = select_open_basic_rows(
            "stock",
            [
                {"ts_code": "600000.SH", "name": "浦发银行", "list_status": "L"},
                {"ts_code": "600001.SH", "name": "退市", "list_status": "D"},
                {"ts_code": "600002.SH", "name": "暂停", "list_status": "P"},
            ],
        )
        self.assertEqual([row["ts_code"] for row in stocks], ["600000.SH"])
        funds = select_open_basic_rows(
            "fund",
            [
                {"ts_code": "501018.SH", "market": "E", "status": "L", "name": "南方原油"},
                {"ts_code": "510000.SH", "market": "E", "status": "D", "name": "摘牌"},
                {"ts_code": "000001.OF", "market": "O", "status": "L", "name": "场外"},
            ],
        )
        self.assertEqual([row["ts_code"] for row in funds], ["501018.SH", "510000.SH"])
        mapped = _map_row(
            funds[0], "fund", 1, source="open_financedb/fund_basic"
        )
        self.assertEqual(mapped[5], "fund")
        self.assertEqual(mapped[6], "open_financedb/fund_basic")
        self.assertIsNone(_map_row(funds[1], "fund", 1, source="open_financedb/fund_basic"))


class OpenMasterdataTests(unittest.TestCase):
    def test_point_keeps_decimal_strings_and_uses_code(self):
        client = _Pages(
            [
                _page(
                    "daily_basic",
                    [
                        {
                            "ts_code": "600000.SH",
                            "trade_date": "20261204",
                            "close": "10.50",
                            "pe": "6.25",
                            "total_mv": "300000.0000",
                        }
                    ],
                    None,
                )
            ]
        )
        payload = fetch_point(
            "daily_basic",
            code="600000.SH",
            start="20261204",
            end="20261204",
            limit=5,
            client=client,
        )
        row = payload["items"][0]
        self.assertEqual(row["close"], "10.50")
        self.assertIsInstance(row["close"], str)
        self.assertIsInstance(row["pe"], str)
        self.assertEqual(client.calls[0][1]["code"], "600000.SH")
        self.assertNotIn("ts_code", client.calls[0][1])
        self.assertNotIn("period", client.calls[0][1])
        self.assertIn("total_mv", payload["not_aligned"])

    def test_full_scan_follows_cursor_past_one_page(self):
        first = [{"ts_code": f"{600000 + n}.SH", "list_status": "L"} for n in range(1000)]
        second = [{"ts_code": "600999.SH", "list_status": "L"}]
        client = _Pages(
            [
                _page("stock_basic", first, "cursor-2"),
                _page("stock_basic", second, None),
            ]
        )
        rows = fetch_all_rows("stock_basic", client=client)
        self.assertEqual(len(rows), 1001)
        self.assertEqual(client.calls[1][1]["cursor"], "cursor-2")
        self.assertNotIn("code", client.calls[0][1])

    def test_expired_cursor_is_not_a_complete_catalog(self):
        client = _Pages(
            [_page("fund_basic", [{"ts_code": "000001.OF"}], "cursor-2")],
            fail_on_cursor=True,
        )
        with self.assertRaises(OpenFinanceDbError) as ctx:
            fetch_all_rows("fund_basic", client=client)
        self.assertEqual(ctx.exception.status, 409)
        self.assertEqual(ctx.exception.error_code, "cursor_conflict")

    def test_page_cap_does_not_return_a_short_catalog(self):
        client = _Pages(
            [_page("fund_basic", [{"ts_code": "000001.OF"}], "again") for _ in range(3)]
        )
        with self.assertRaises(OpenFinanceDbError) as ctx:
            fetch_all_rows("fund_basic", client=client, page_cap=2)
        self.assertEqual(ctx.exception.error_code, "page_cap")

    def test_fund_nav_date_field_is_not_trade_date(self):
        client = _Pages(
            [
                _page(
                    "fund_nav",
                    [
                        {
                            "ts_code": "000001.OF",
                            "nav_date": "20261204",
                            "unit_nav": "1.2340",
                        }
                    ],
                    None,
                )
            ]
        )
        payload = fetch_point("fund_nav", code="000001.OF", limit=1, client=client)
        self.assertEqual(payload["date_field"], "nav_date")
        self.assertEqual(payload["items"][0]["unit_nav"], "1.2340")
        self.assertNotIn("trade_date", payload["items"][0])


class RoutedSameNameTests(unittest.TestCase):
    def test_margin_keeps_integer_strings_and_drops_trade_date(self):
        from app.open_same_name import open_read_or_none

        client = _Pages(
            [
                _page(
                    "margin",
                    [{"trade_date": "20261204", "exchange_id": "SSE", "rzye": "100"}],
                    None,
                )
            ]
        )
        payload = open_read_or_none(
            "/api/v1/findata/flow/margin",
            {"trade_date": "20261204", "limit": 1},
            client=client,
        )
        self.assertIsNotNone(payload)
        self.assertNotIn("trade_date", client.calls[0][1])
        self.assertEqual(payload["items"][0]["rzye"], "100")
        self.assertIsInstance(payload["items"][0]["rzye"], str)

    def test_limit_exchange_and_auction_stay_unrouted(self):
        from app.open_same_name import open_read_or_none

        self.assertIsNone(
            open_read_or_none(
                "/api/v1/findata/stock/limit/list",
                {"trade_date": "20261204", "exchange": "SH"},
            )
        )
        self.assertIsNone(
            open_read_or_none(
                "/api/v1/findata/stock/auction/open",
                {"ts_code": "600000.SH", "trade_date": "20261204"},
            )
        )
        self.assertIsNone(
            open_read_or_none(
                "/api/v1/findata/fx/daily",
                {"ts_code": "XAUUSD.FXCM", "limit": 1},
            )
        )

    def test_limit_type_is_filtered_locally(self):
        from app.open_same_name import open_read_or_none

        client = _Pages(
            [
                _page(
                    "limit_list_d",
                    [
                        {"trade_date": "20261204", "limit": "D", "close": "9.10"},
                        {"trade_date": "20261204", "limit": "U", "close": "11.20"},
                    ],
                    None,
                )
            ]
        )
        payload = open_read_or_none(
            "/api/v1/findata/stock/limit/list",
            {"trade_date": "20261204", "limit_type": "U", "limit": 1},
            client=client,
        )
        self.assertNotIn("limit_type", client.calls[0][1])
        self.assertEqual(payload["items"][0]["close"], "11.20")
        self.assertIsInstance(payload["items"][0]["close"], str)


class SameNameReadTests(unittest.TestCase):
    def test_shibor_omits_code_and_keeps_decimal_strings(self):
        client = _Pages(
            [_page("shibor", [{"date": "20261204", "on": "1.3200"}], None)]
        )
        payload = fetch_point(
            "shibor", start="20261201", end="20261204", limit=1, client=client
        )
        self.assertIsNone(client.calls[0][1]["code"])
        self.assertNotIn("date", client.calls[0][1])
        self.assertEqual(payload["items"][0]["on"], "1.3200")
        self.assertIsInstance(payload["items"][0]["on"], str)

    def test_curve_term_is_filtered_without_sending_it(self):
        from app.open_masterdata import same_decimal_text

        client = _Pages(
            [
                _page(
                    "yc_cb",
                    [
                        {"trade_date": "20261204", "curve_term": "0", "yield": "1"},
                        {"trade_date": "20261204", "curve_term": "10", "yield": "1.80"},
                    ],
                    None,
                )
            ]
        )
        payload = fetch_point(
            "yc_cb",
            code="1001.CB",
            limit=1,
            client=client,
            match=lambda row: same_decimal_text(row.get("curve_term"), 10),
        )
        self.assertNotIn("curve_term", client.calls[0][1])
        self.assertEqual(payload["items"][0]["yield"], "1.80")
        self.assertIsInstance(payload["items"][0]["yield"], str)


class OpenToolRoutingTests(unittest.IsolatedAsyncioTestCase):
    async def test_daily_basic_tool_keeps_decimal_strings(self):
        from app import agent_tools as at

        with patch(
            "app.open_masterdata.fetch_point",
            return_value={
                "dataset_id": "daily_basic",
                "items": [{"ts_code": "600000.SH", "close": "10.50", "pe": "6.25"}],
                "query": {"code": "600000.SH"},
                "decimal_json": "passthrough",
            },
        ) as opened:
            text = await at._h_daily_basic({"symbol": "600000", "limit": 1})
        payload = json.loads(text)
        self.assertEqual(payload["items"][0]["close"], "10.50")
        self.assertIsInstance(payload["items"][0]["pe"], str)
        self.assertEqual(opened.call_args.kwargs["code"], "600000.SH")

    async def test_margin_query_uses_open_rows(self):
        from app import agent_tools as at

        with patch(
            "app.open_same_name.fetch_point",
            return_value={"dataset_id": "margin", "items": [{"rzye": "100"}]},
        ) as opened:
            text = await at._h_fin_data_query(
                {
                    "path": "/api/v1/findata/flow/margin",
                    "params": {"trade_date": "20261204", "limit": 1},
                }
            )
        self.assertEqual(opened.call_args.args[0], "margin")
        self.assertEqual(opened.call_args.kwargs["start"], "20261204")
        self.assertIn("100", text)

    async def test_auction_query_stays_on_fin_data(self):
        from app import agent_tools as at

        with patch.object(
            at, "_fin_get", new=AsyncMock(return_value={"items": []})
        ) as mocked:
            await at._h_fin_data_query(
                {
                    "path": "/api/v1/findata/stock/auction/open",
                    "params": {"ts_code": "600000.SH", "trade_date": "20261204"},
                }
            )
        self.assertEqual(
            mocked.await_args.args[0], "/api/v1/findata/stock/auction/open"
        )

    async def test_shibor_tool_uses_start_end(self):
        from app import agent_tools as at

        with patch(
            "app.open_masterdata.fetch_point",
            return_value={"dataset_id": "shibor", "items": [{"on": "1.3200"}]},
        ) as opened:
            text = await at._h_rate_shibor({"date": "20261204", "limit": 1})
        self.assertEqual(opened.call_args.args[0], "shibor")
        self.assertEqual(opened.call_args.kwargs["start"], "20261204")
        self.assertEqual(opened.call_args.kwargs["end"], "20261204")
        self.assertIn("1.3200", text)

    async def test_hk_block_trade_stays_on_fin_data(self):
        from app import agent_tools as at

        with patch.object(
            at, "_fin_get", new=AsyncMock(return_value={"items": []})
        ) as mocked:
            await at._h_flow_trade(
                {"symbol": "00700", "type": "block-trade", "trade_date": "20261204"}
            )
        self.assertEqual(mocked.await_args.args[0], "/api/v1/findata/flow/block-trade")

    async def test_etf_daily_stays_on_fin_data(self):
        from app import agent_tools as at

        with patch.object(
            at, "_fin_get", new=AsyncMock(return_value={"items": []})
        ) as mocked:
            await at._h_etf_daily({"ts_code": "510300.SH", "limit": 2})
        self.assertEqual(mocked.await_args.args[0], "/api/v1/findata/etf/daily")


if __name__ == "__main__":
    unittest.main()
