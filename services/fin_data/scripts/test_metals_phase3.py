"""Offline phase-3 regressions: spread caliber, NULL passthrough, aggregate filter, degrade."""

from __future__ import annotations

import json
import sys
import unittest
from datetime import date
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from composite_routes.metals_common import (
    cached_collect,
    empty_payload,
    member_bundle,
    warehouse_bundle,
)
from composite_routes.metals_etf_flow import collect_metals_etf_flow
from composite_routes.metals_futures import collect_metals_futures
from composite_routes.metals_import_spread import collect_metals_import_spread
from scripts.metals_store import import_cost, spread_rows

PHASE1 = {
    "AG": [
        ("2026-09-10", 16418.0, 63.346, 6.7080, 15737.67, 680.33),
        ("2026-09-09", 16224.0, 63.408, 6.7101, 15757.62, 466.38),
        ("2026-09-08", 16125.0, 67.085, 6.7110, 16656.19, -531.19),
        ("2026-09-07", 15990.0, 65.570, 6.7108, 16286.34, -296.34),
        ("2026-09-04", 16250.0, 66.023, 6.7178, 16413.57, -163.57),
    ],
    "AU": [
        ("2026-09-10", 957.18, 4320.79, 6.7080, 933.8527, 23.3273),
        ("2026-09-09", 952.22, 4316.88, 6.7101, 933.3009, 18.9191),
        ("2026-09-08", 953.12, 4400.85, 6.7110, 951.5435, 1.5765),
        ("2026-09-07", 950.78, 4355.76, 6.7108, 941.7867, 8.9933),
        ("2026-09-03", 958.38, 4430.15, 6.7190, 959.0048, -0.6248),
    ],
}


class MetalsPhase3Tests(unittest.TestCase):
    def test_spread_phase1_silver_five_days(self):
        for day, domestic, usd, fx, cost, profit in PHASE1["AG"]:
            got = import_cost("AG", usd, fx)
            self.assertAlmostEqual(got, cost, places=2, msg=day)
            self.assertAlmostEqual(domestic - got, profit, places=2, msg=day)

    def test_spread_phase1_gold_five_days(self):
        for day, domestic, usd, fx, cost, profit in PHASE1["AU"]:
            got = import_cost("AU", usd, fx)
            self.assertAlmostEqual(got, cost, places=4, msg=day)
            self.assertAlmostEqual(domestic - got, profit, places=4, msg=day)

    def test_spread_rows_null_when_fx_or_cny_missing(self):
        domestics = [
            {
                "trade_date": "2026-09-10",
                "metal": "AG",
                "close": 16418,
                "ts_code": "AG.SHF",
            },
            {
                "trade_date": "2026-09-04",
                "metal": "AU",
                "close": 950,
                "ts_code": "AU.SHF",
            },
        ]
        foreigns = {("2026-09-10", "AG"): {"bid_close": 63.346}}
        cny = {"2026-09-10": {"value": 6.708, "source": "tencent"}}
        ag, au = spread_rows(domestics, foreigns, cny)
        self.assertAlmostEqual(ag["cost"], 15737.67, places=2)
        self.assertIsNone(au["foreign_usd_oz"])
        self.assertIsNone(au["usdcny"])
        self.assertIsNone(au["cost"])
        self.assertIsNone(au["profit"])
        self.assertIsNone(au["profit_rate"])
        flags = json.loads(au["quality_flags"])
        self.assertIn("missing_foreign_price", flags)
        self.assertIn("missing_usdcny", flags)
        self.assertIn("asynchronous_date_match", flags)

    def test_warehouse_aggregate_rows_are_not_summed(self):
        rows = [
            {
                "trade_date": "2026-09-10",
                "warehouse_name": "深圳威豹",
                "quantity": 232490,
                "change_qty": 2906,
                "unit": "kg",
                "quality_flags": '["registered_receipts_not_inventory"]',
            },
            {
                "trade_date": "2026-09-10",
                "warehouse_name": "合计",
                "quantity": 779267,
                "quality_flags": (
                    '["registered_receipts_not_inventory",'
                    ' "aggregate_do_not_sum_with_details"]'
                ),
            },
            {
                "trade_date": "2026-09-10",
                "warehouse_name": "上期所交割库",
                "quantity": 90426,
                "quality_flags": (
                    '["registered_receipts_not_inventory",'
                    ' "duplicate_alias_do_not_sum"]'
                ),
            },
        ]
        bundle = warehouse_bundle(rows)
        self.assertEqual(bundle["total_quantity"], 232490)
        self.assertEqual(bundle["excluded_aggregate_rows"], 2)
        self.assertEqual(bundle["warehouse_count"], 1)
        self.assertEqual(bundle["top_warehouses"][0]["warehouse_name"], "深圳威豹")

    def test_member_null_passthrough_and_independent_ranks(self):
        rows = [
            {
                "trade_date": "2026-09-10",
                "contract_code": "AG2610.SHF",
                "broker": "国泰君安",
                "long_hld": 14848,
                "short_hld": 17702,
                "long_chg": 1,
                "short_chg": -2,
                "long_rank": 1,
                "short_rank": 1,
            },
            {
                "trade_date": "2026-09-10",
                "contract_code": "AG2610.SHF",
                "broker": "宏源期货",
                "long_hld": None,
                "short_hld": 5584,
                "long_chg": None,
                "short_chg": 0,
                "long_rank": None,
                "short_rank": 5,
            },
        ]
        bundle = member_bundle(rows)
        self.assertEqual(bundle["long_top5"][0]["broker"], "国泰君安")
        self.assertEqual(bundle["short_top5"][0]["hld"], 17702)
        self.assertEqual(len(bundle["long_top5"]), 1)
        short5 = bundle["short_top5"][1]
        self.assertEqual(short5["broker"], "宏源期货")
        self.assertIsNone(short5.get("long_hld"))
        self.assertEqual(short5["hld"], 5584)

    def test_futures_payload_structure_and_source(self):
        daily = [
            {
                "trade_date": date(2026, 9, 10),
                "metal": "AG",
                "ts_code": "AG.SHF",
                "contract_code": "AG2610.SHF",
                "open": 1,
                "high": 2,
                "low": 0.5,
                "close": 16418,
                "vol": 10,
                "oi": 20,
                "price_unit": "CNY/kg",
                "source": "tushare.fut_daily",
            }
        ]
        members = [
            {
                "trade_date": date(2026, 9, 10),
                "contract_code": "AG2610.SHF",
                "broker": "A",
                "long_hld": 100,
                "short_hld": None,
                "long_chg": 0,
                "short_chg": None,
                "long_rank": 1,
                "short_rank": None,
            }
        ]
        warehouses = [
            {
                "trade_date": date(2026, 9, 10),
                "warehouse_name": "合计",
                "quantity": 999,
                "change_qty": 0,
                "unit": "kg",
                "quality_flags": '["aggregate_do_not_sum_with_details"]',
            },
            {
                "trade_date": date(2026, 9, 10),
                "warehouse_name": "外运华东虹桥",
                "quantity": 212608,
                "change_qty": -586,
                "unit": "kg",
                "quality_flags": '["registered_receipts_not_inventory"]',
            },
        ]

        def fake_query(sql, params=()):
            if "FROM metal_futures_daily" in sql:
                return daily
            if "MAX(trade_date) AS d FROM metal_member_position" in sql:
                return [{"d": date(2026, 9, 10)}]
            if "FROM metal_member_position WHERE" in sql:
                return members
            if "MAX(trade_date) AS d FROM metal_warehouse_daily" in sql:
                return [{"d": date(2026, 9, 10)}]
            if "FROM metal_warehouse_daily" in sql:
                return warehouses
            return []

        with patch("composite_routes.metals_futures.query", side_effect=fake_query):
            payload = collect_metals_futures("AG", 60, None)
        self.assertTrue(payload["success"])
        self.assertEqual(payload["items"][0]["as_of"], "2026-09-10")
        self.assertEqual(payload["items"][0]["source"], payload["source"])
        self.assertEqual(payload["items"][0]["daily"][0]["contract_code"], "AG2610.SHF")
        self.assertEqual(payload["items"][0]["members"]["long_top5"][0]["hld"], 100)
        self.assertEqual(len(payload["items"][0]["members"]["short_top5"]), 0)
        self.assertEqual(payload["items"][0]["warehouse"]["total_quantity"], 212608)
        self.assertEqual(payload["items"][0]["warehouse"]["excluded_aggregate_rows"], 1)

    def test_etf_null_flow_passthrough(self):
        holdings = [
            {
                "ticker": "GLD",
                "metal": "AU",
                "as_of": date(2026, 9, 10),
                "tons": 1050.28,
                "ounces": None,
                "shares": None,
                "nav_usd": None,
                "nav_per_share": None,
                "source": "spdr.historical_archive",
                "revision": 1,
            }
        ]
        flows = [
            {
                "ticker": "GLD",
                "as_of": date(2026, 9, 4),
                "previous_as_of": date(2026, 9, 3),
                "method": "tonnage_price_proxy",
                "delta_tons": 1.0,
                "delta_shares": None,
                "flow_usd": None,
                "split_factor": None,
                "metal_price_usd_oz": None,
                "nav_per_share": None,
                "is_estimate": True,
                "source": "spdr.historical_archive",
            },
            {
                "ticker": "GLD",
                "as_of": date(2026, 9, 4),
                "previous_as_of": date(2026, 9, 3),
                "method": "shares_nav_proxy",
                "delta_tons": None,
                "delta_shares": None,
                "flow_usd": None,
                "split_factor": None,
                "metal_price_usd_oz": None,
                "nav_per_share": None,
                "is_estimate": True,
                "source": "spdr.historical_archive",
            },
        ]

        def fake_query(sql, params=()):
            if "global_metal_etp_holdings" in sql:
                return holdings
            return flows

        with patch("composite_routes.metals_etf_flow.query", side_effect=fake_query):
            payload = collect_metals_etf_flow("AU", 5, "2026-09-10")
        gld = next(i for i in payload["items"] if i["ticker"] == "GLD")
        self.assertEqual(gld["as_of"], "2026-09-10")
        self.assertIsNone(gld["holdings"]["shares"])
        self.assertTrue(all(row["flow_usd"] is None for row in gld["flow"]))
        self.assertEqual(
            {row["method"] for row in gld["flow"]},
            {"tonnage_price_proxy", "shares_nav_proxy"},
        )
        self.assertTrue(all(row["method_label"] for row in gld["flow"]))

    def test_empty_data_degrades(self):
        with patch("composite_routes.metals_futures.query", return_value=[]):
            payload = collect_metals_futures("AG", 60, None)
        self.assertTrue(payload["success"])
        self.assertTrue(payload["degraded"])
        self.assertEqual(payload["items"], [])
        self.assertEqual(payload["error"], "no_data")
        empty = empty_payload("db:x")
        self.assertEqual(empty["items"], [])
        self.assertTrue(empty["degraded"])

    def test_import_spread_payload_and_cu_empty(self):
        rows = [
            {
                "valuation_date": date(2026, 9, 10),
                "metal": "AG",
                "benchmark": "XAGUSD.FXCM",
                "domestic_price": 16418,
                "foreign_usd_oz": 63.346,
                "usdcny": 6.708,
                "cost": 15737.6701,
                "profit": 680.3299,
                "profit_rate": 4.3229,
                "vat_rate": 0.13,
                "fee": 300,
                "method": "bid_close_tax_inclusive",
                "source": "derived.import_spread",
            }
        ]
        with patch("composite_routes.metals_import_spread.query", return_value=rows):
            payload = collect_metals_import_spread("AG", 5, None)
        self.assertTrue(payload["success"])
        self.assertIn("同日异步报价", payload["alignment"])
        item = payload["items"][0]
        self.assertEqual(item["as_of"], "2026-09-10")
        self.assertEqual(item["source"], payload["source"])
        self.assertAlmostEqual(item["latest"]["cost"], 15737.6701, places=4)
        cu = collect_metals_import_spread("CU", 5, None)
        self.assertEqual(cu["items"], [])
        self.assertTrue(cu["degraded"])

    def test_db_failure_degrades_without_raising(self):
        def boom():
            raise RuntimeError("db down")

        payload = cached_collect("phase3-fail", boom)
        self.assertFalse(payload["success"])
        self.assertTrue(payload["degraded"])
        self.assertEqual(payload["error"], "db_error")
        self.assertEqual(payload["items"], [])


if __name__ == "__main__":
    unittest.main(verbosity=2)
