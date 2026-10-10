"""Market aggregate factors: constructed payloads + insight wiring."""

from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

_db_fd, _db_path = tempfile.mkstemp(suffix=".db")
os.close(_db_fd)
os.environ["DB_PATH"] = _db_path
os.environ.setdefault("MYFUND_AGIM_ENABLED", "0")
os.environ.setdefault("MYFUND_SCHEDULER_ENABLED", "0")

from app.factor_catalog import (
    MARKET_AGG_FACTOR_COUNT,
    factor_lookup,
    is_market_agg_factor,
    load_factor_catalog,
    resolve_factor_requests,
)
from app.factor_insight import build_factor_insight, interpret_signal
from app.market_agg_factors import (
    MARKET_AGG_FACTOR_KEYS,
    classify_daily_breadth,
    compute_breadth_series,
    compute_limit_series,
    compute_market_agg_values,
    compute_moneyflow_series,
)


def _daily(date: str, rows: list[tuple[str, float, float]]) -> dict:
    return {
        "items": [
            {
                "ts_code": code,
                "trade_date": date,
                "pct_chg": pct,
                "vol": vol,
            }
            for code, pct, vol in rows
        ]
    }


class MarketLimitMathTests(unittest.TestCase):
    def test_limit_counts_height_boards_and_rates(self):
        payload = {
            "items": [
                {"trade_date": "20260911", "ts_code": "000001.SZ", "limit": "U", "limit_times": 1},
                {"trade_date": "20260911", "ts_code": "000002.SZ", "limit": "U", "limit_times": 3},
                {"trade_date": "20260911", "ts_code": "000003.SZ", "limit": "Z"},
                {"trade_date": "20260911", "ts_code": "000004.SZ", "limit": "D"},
                {"trade_date": "20260910", "ts_code": "000005.SZ", "limit": "U", "limit_times": 2},
            ]
        }
        dates = ["20260910", "20260911"]
        up = dict(compute_limit_series("mkt_limit_up_cnt", payload, trading_dates=dates))
        down = dict(
            compute_limit_series("mkt_limit_down_cnt", payload, trading_dates=dates)
        )
        height = dict(
            compute_limit_series("mkt_limit_height", payload, trading_dates=dates)
        )
        boards = dict(
            compute_limit_series("mkt_limit_board_cnt", payload, trading_dates=dates)
        )
        broken = dict(
            compute_limit_series("mkt_limit_break_rate", payload, trading_dates=dates)
        )
        sealed = dict(
            compute_limit_series("mkt_limit_seal_rate", payload, trading_dates=dates)
        )
        self.assertEqual(up["20260911"], 2.0)
        self.assertEqual(down["20260911"], 1.0)
        self.assertEqual(height["20260911"], 3.0)
        self.assertEqual(boards["20260911"], 1.0)
        self.assertAlmostEqual(broken["20260911"], 1.0 / 3.0)
        self.assertAlmostEqual(sealed["20260911"], 2.0 / 3.0)
        self.assertEqual(up["20260910"], 1.0)
        self.assertEqual(boards["20260910"], 1.0)

    def test_no_limit_up_is_zero_count_but_height_and_rate_missing(self):
        payload = {
            "items": [
                {"trade_date": "20260911", "ts_code": "000001.SZ", "limit": "D"}
            ]
        }
        dates = ["20260911"]
        self.assertEqual(
            compute_limit_series("mkt_limit_up_cnt", payload, trading_dates=dates),
            [("20260911", 0.0)],
        )
        self.assertEqual(
            compute_limit_series("mkt_limit_down_cnt", payload, trading_dates=dates),
            [("20260911", 1.0)],
        )
        self.assertEqual(
            compute_limit_series("mkt_limit_height", payload, trading_dates=dates),
            [],
        )
        self.assertEqual(
            compute_limit_series("mkt_limit_break_rate", payload, trading_dates=dates),
            [],
        )
        self.assertEqual(
            compute_limit_series("mkt_limit_board_cnt", payload, trading_dates=dates),
            [("20260911", 0.0)],
        )

    def test_empty_payload_without_calendar_is_missing(self):
        self.assertEqual(compute_limit_series("mkt_limit_up_cnt", {"items": []}), [])


class MarketBreadthMathTests(unittest.TestCase):
    def test_advance_decline_flat_and_halt_excluded(self):
        payload = _daily(
            "20260911",
            [
                ("000001.SZ", 1.2, 100),
                ("000002.SZ", -0.5, 80),
                ("000003.SZ", 0.0, 50),
                ("000004.SZ", 2.0, 0),
                ("000005.SZ", -1.0, None),
            ],
        )
        classified = classify_daily_breadth(payload)
        self.assertEqual(classified, ("20260911", 1, 1, 1))
        self.assertEqual(
            compute_breadth_series("mkt_adv_cnt", [payload]),
            [("20260911", 1.0)],
        )
        self.assertEqual(
            compute_breadth_series("mkt_dec_cnt", [payload]),
            [("20260911", 1.0)],
        )
        self.assertEqual(
            compute_breadth_series("mkt_flat_cnt", [payload]),
            [("20260911", 1.0)],
        )

    def test_empty_or_all_halted_day_is_missing(self):
        empty = _daily("20260911", [])
        halted = _daily(
            "20260911",
            [("000001.SZ", 0.0, 0), ("000002.SZ", 1.0, 0)],
        )
        self.assertIsNone(classify_daily_breadth(empty))
        self.assertIsNone(classify_daily_breadth(halted))
        self.assertEqual(compute_breadth_series("mkt_adv_cnt", [empty, halted]), [])

    def test_adl_is_window_cumsum(self):
        day1 = _daily(
            "20260910",
            [("000001.SZ", 1.0, 10), ("000002.SZ", -1.0, 10), ("000003.SZ", 1.0, 10)],
        )
        day2 = _daily(
            "20260911",
            [("000001.SZ", -1.0, 10), ("000002.SZ", -1.0, 10), ("000003.SZ", -1.0, 10)],
        )
        values = dict(compute_breadth_series("mkt_adl", [day2, day1]))
        self.assertEqual(values["20260910"], 1.0)
        self.assertEqual(values["20260911"], 1.0 - 3.0)


class MarketMoneyflowMathTests(unittest.TestCase):
    def test_large_is_elg_plus_lg_and_missing_leg_is_gap(self):
        payload = {
            "items": [
                {
                    "trade_date": "20260911",
                    "buy_elg_amount": -100.0,
                    "buy_lg_amount": -50.0,
                    "buy_md_amount": 20.0,
                    "buy_sm_amount": 80.0,
                },
                {
                    "trade_date": "20260910",
                    "buy_elg_amount": 10.0,
                    "buy_md_amount": 1.0,
                    "buy_sm_amount": 2.0,
                },
            ]
        }
        large = dict(compute_moneyflow_series("mkt_mf_lg_net", payload))
        mid = dict(compute_moneyflow_series("mkt_mf_md_net", payload))
        small = dict(compute_moneyflow_series("mkt_mf_sm_net", payload))
        self.assertEqual(large["20260911"], -150.0)
        self.assertNotIn("20260910", large)
        self.assertEqual(mid["20260911"], 20.0)
        self.assertEqual(small["20260910"], 2.0)

    def test_dispatch_covers_all_market_keys(self):
        limit_payload = {
            "items": [
                {"trade_date": "20260911", "limit": "U", "limit_times": 2, "ts_code": "1"},
                {"trade_date": "20260911", "limit": "Z", "ts_code": "2"},
            ]
        }
        daily = _daily(
            "20260911",
            [("000001.SZ", 1.0, 10), ("000002.SZ", -1.0, 10)],
        )
        money = {
            "items": [
                {
                    "trade_date": "20260911",
                    "buy_elg_amount": 1.0,
                    "buy_lg_amount": 2.0,
                    "buy_md_amount": 3.0,
                    "buy_sm_amount": 4.0,
                }
            ]
        }
        for key in MARKET_AGG_FACTOR_KEYS:
            values = compute_market_agg_values(
                key,
                limit_payload=limit_payload,
                daily_payloads=[daily],
                moneyflow_payload=money,
                trading_dates=["20260911"],
            )
            self.assertTrue(values, msg=key)


def _factor_value_body(factor_name: str, value: float, trade_date: str = "20260911") -> dict:
    return {
        "as_of": trade_date,
        "count": 1,
        "note": "市场级因子为全市场单一值，无个股横截面分位",
        "items": [
            {
                "factor_name": factor_name,
                "ts_code": "",
                "trade_date": trade_date,
                "factor_value": value,
            }
        ],
    }


class MarketInsightTests(unittest.IsolatedAsyncioTestCase):
    async def test_insight_reads_factor_value_without_with_pct(self):
        calls: list[tuple[str, dict]] = []
        values = {
            "mkt_limit_up_cnt": 1.0,
            "mkt_limit_break_rate": 0.5,
            "mkt_mf_lg_net": -15.0,
        }

        async def fetch(path, params):
            calls.append((path, dict(params)))
            self.assertEqual(path, "/api/v1/tushare/factor/value")
            self.assertNotIn("with_pct", params)
            self.assertNotIn("ts_code", params)
            self.assertNotIn("start_date", params)
            name = params["factor_name"]
            return _factor_value_body(name, values[name])

        result = await build_factor_insight(
            "600519.SH",
            ["mkt_limit_up_cnt", "mkt_limit_break_rate", "mkt_mf_lg_net"],
            fetcher=fetch,
            trade_date="20260911",
        )
        self.assertEqual(
            [params["factor_name"] for _path, params in calls],
            ["mkt_limit_up_cnt", "mkt_limit_break_rate", "mkt_mf_lg_net"],
        )
        by_key = {item["factor_key"]: item for item in result["insights"]}
        self.assertEqual(by_key["mkt_limit_up_cnt"]["current"], 1.0)
        self.assertEqual(by_key["mkt_limit_up_cnt"]["scope"], "market")
        self.assertEqual(by_key["mkt_limit_up_cnt"]["source"], "market")
        self.assertEqual(by_key["mkt_limit_up_cnt"]["source_status"], "primary")
        self.assertFalse(by_key["mkt_limit_up_cnt"]["degraded"])
        self.assertIsNone(by_key["mkt_limit_up_cnt"]["pct_rank_market"])
        self.assertAlmostEqual(by_key["mkt_limit_break_rate"]["current"], 0.5)
        self.assertEqual(by_key["mkt_mf_lg_net"]["current"], -15.0)
        self.assertEqual(by_key["mkt_limit_up_cnt"]["signal"], "涨停家数可读")
        self.assertNotIn("MARKET_AGG_FALLBACK", by_key["mkt_limit_up_cnt"]["flags"])

    async def test_insight_labels_market_agg_fallback_when_factor_value_fails(self):
        calls: list[str] = []

        async def fetch(path, params):
            calls.append(path)
            if path == "/api/v1/tushare/factor/value":
                raise RuntimeError("upstream /factor/value down")
            if path.endswith("/index/quote/daily"):
                return {
                    "items": [
                        {"ts_code": "000001.SH", "trade_date": "20260910", "close": 1},
                        {"ts_code": "000001.SH", "trade_date": "20260911", "close": 1},
                    ]
                }
            if path.endswith("/stock/limit/list"):
                return {
                    "items": [
                        {
                            "trade_date": "20260911",
                            "limit": "U",
                            "limit_times": 4,
                            "ts_code": "000001.SZ",
                        },
                        {"trade_date": "20260911", "limit": "Z", "ts_code": "000002.SZ"},
                    ]
                }
            if path.endswith("/raw/moneyflow_mkt_dc"):
                return {
                    "items": [
                        {
                            "trade_date": "20260911",
                            "buy_elg_amount": -10.0,
                            "buy_lg_amount": -5.0,
                            "buy_md_amount": 3.0,
                            "buy_sm_amount": 8.0,
                        }
                    ]
                }
            raise AssertionError((path, params))

        result = await build_factor_insight(
            "600519.SH",
            ["mkt_limit_up_cnt", "mkt_limit_break_rate", "mkt_mf_lg_net"],
            fetcher=fetch,
            trade_date="20260911",
        )
        self.assertIn("/api/v1/tushare/factor/value", calls)
        by_key = {item["factor_key"]: item for item in result["insights"]}
        self.assertEqual(by_key["mkt_limit_up_cnt"]["current"], 1.0)
        self.assertEqual(by_key["mkt_limit_up_cnt"]["source"], "local")
        self.assertEqual(by_key["mkt_limit_up_cnt"]["source_status"], "fallback")
        self.assertTrue(by_key["mkt_limit_up_cnt"]["degraded"])
        self.assertIn("MARKET_AGG_FALLBACK", by_key["mkt_limit_up_cnt"]["flags"])
        self.assertEqual(by_key["mkt_limit_up_cnt"]["fallback"]["from"], "market")
        self.assertIn("market_agg_factors", by_key["mkt_limit_up_cnt"]["pct_rank_market_note"])
        self.assertAlmostEqual(by_key["mkt_limit_break_rate"]["current"], 0.5)
        self.assertEqual(by_key["mkt_mf_lg_net"]["current"], -15.0)

    async def test_insight_gap_for_empty_factor_value_does_not_recompute(self):
        calls: list[str] = []

        async def fetch(path, params):
            calls.append(path)
            self.assertEqual(path, "/api/v1/tushare/factor/value")
            self.assertNotIn("with_pct", params)
            return {"as_of": "20260911", "items": []}

        result = await build_factor_insight(
            "600519.SH",
            ["mkt_limit_break_rate", "mkt_limit_height", "mkt_adv_cnt"],
            fetcher=fetch,
            trade_date="20260911",
        )
        self.assertTrue(calls)
        self.assertTrue(all(path == "/api/v1/tushare/factor/value" for path in calls))
        for insight in result["insights"]:
            self.assertIsNone(insight["current"])
            self.assertNotEqual(insight["current"], 0)
            self.assertIn("DATA_GAP", insight["flags"])
            self.assertNotIn("MARKET_AGG_FALLBACK", insight["flags"])
            self.assertEqual(insight["source"], "unavailable")

    async def test_breadth_counts_come_from_factor_value(self):
        values = {"mkt_adv_cnt": 1.0, "mkt_dec_cnt": 1.0, "mkt_flat_cnt": 1.0}

        async def fetch(path, params):
            self.assertEqual(path, "/api/v1/tushare/factor/value")
            self.assertNotIn("with_pct", params)
            return _factor_value_body(params["factor_name"], values[params["factor_name"]])

        result = await build_factor_insight(
            "600519.SH",
            ["mkt_adv_cnt", "mkt_dec_cnt", "mkt_flat_cnt"],
            fetcher=fetch,
            trade_date="20260911",
        )
        by_key = {item["factor_key"]: item for item in result["insights"]}
        self.assertEqual(by_key["mkt_adv_cnt"]["current"], 1.0)
        self.assertEqual(by_key["mkt_adv_cnt"]["source"], "market")
        self.assertEqual(by_key["mkt_dec_cnt"]["current"], 1.0)
        self.assertEqual(by_key["mkt_flat_cnt"]["current"], 1.0)

    async def test_zero_limit_up_on_trading_day_is_zero_not_gap(self):
        values = {"mkt_limit_up_cnt": 0.0, "mkt_limit_down_cnt": 1.0}

        async def fetch(path, params):
            self.assertEqual(path, "/api/v1/tushare/factor/value")
            self.assertNotIn("with_pct", params)
            return _factor_value_body(params["factor_name"], values[params["factor_name"]])

        result = await build_factor_insight(
            "000001.SZ",
            ["mkt_limit_up_cnt", "mkt_limit_down_cnt"],
            fetcher=fetch,
            trade_date="20260911",
        )
        by_key = {item["factor_key"]: item for item in result["insights"]}
        self.assertEqual(by_key["mkt_limit_up_cnt"]["current"], 0.0)
        self.assertEqual(by_key["mkt_limit_up_cnt"]["source"], "market")
        self.assertNotIn("DATA_GAP", by_key["mkt_limit_up_cnt"]["flags"])
        self.assertEqual(by_key["mkt_limit_down_cnt"]["current"], 1.0)


class MarketCatalogTests(unittest.TestCase):
    def test_catalog_entries_declare_market_scope(self):
        items = [item for item in load_factor_catalog() if is_market_agg_factor(item)]
        self.assertEqual(len(items), MARKET_AGG_FACTOR_COUNT)
        self.assertEqual(
            {item["factor_key"] for item in items}, set(MARKET_AGG_FACTOR_KEYS)
        )
        resolved = resolve_factor_requests(sorted(MARKET_AGG_FACTOR_KEYS)[:6])
        self.assertEqual(len(resolved), 6)
        for item in items:
            self.assertEqual(item["scope"], "market")
            self.assertEqual(item["source"], "market")
            self.assertIn("不支持横截面分位", item["local_fallback"]["note"])
            self.assertIn("非主路径", item["local_fallback"]["note"])
            self.assertEqual(factor_lookup(item["display_name"])["factor_key"], item["factor_key"])

    def test_interpret_signal_zero_count_is_not_gap(self):
        signal, _ = interpret_signal("mkt_limit_up_cnt", 0.0, None, source="local")
        self.assertEqual(signal, "涨停家数可读")
        gap, _ = interpret_signal("mkt_limit_up_cnt", None, None, source="local")
        self.assertEqual(gap, "数据缺口")
        self.assertEqual(
            interpret_signal("mkt_limit_break_rate", 0.8, None, source="local")[0],
            "炸板率可读",
        )
        self.assertEqual(
            interpret_signal("mkt_mf_sm_net", -1.0, None, source="local")[0],
            "小单净流出",
        )


if __name__ == "__main__":
    unittest.main()
