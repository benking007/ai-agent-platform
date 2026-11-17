"""Offline trend scanner tests: constructed bars, mocked GETs, no database writes."""

import gzip
import importlib.util
import io
import json
import math
import os
import sqlite3
import sys
import tempfile
import unittest
from collections import Counter
from contextlib import redirect_stdout
from datetime import date, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import ClassVar
from unittest.mock import Mock, patch
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[2]
SCRIPTS = ROOT / "templates/task_scripts"
with patch.object(sys, "path", [str(SCRIPTS), *sys.path]):
    SPEC = importlib.util.spec_from_file_location(
        "trend_scan_test", SCRIPTS / "trend_scan.py"
    )
    scan = importlib.util.module_from_spec(SPEC)
    SPEC.loader.exec_module(scan)


def bars(closes, volumes=None):
    return [
        {
            "date": (date(2025, 1, 1) + timedelta(days=i)).isoformat(),
            "open": c,
            "close": c,
            "high": c + 0.1,
            "low": c - 0.1,
            "vol": volumes[i] if volumes else 100.0,
        }
        for i, c in enumerate(closes)
    ]


def trigger(series):
    values = [scan.trend_values(series, i) for i in range(len(series))]
    rsi, j = scan.oscillators(series)
    return scan.event_triggers(series, len(series) - 1, values, rsi, j)[0]


def history(series):
    return scan.pattern_history(
        series, [scan.trend_values(series, i) for i in range(len(series))], 60
    )


class AlgorithmTests(unittest.TestCase):
    def test_port_matches_verified_research_algorithms(self):
        research = ROOT / "scripts/research"
        with patch.object(sys, "path", [str(research), *sys.path]):
            spec = importlib.util.spec_from_file_location(
                "verified_combo", research / "backtest_combo_filters.py"
            )
            verified = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(verified)
        for closes in (
            [100] * 120,
            list(range(100, 220)),
            list(range(220, 100, -1)),
            [100 + (i % 13) * 0.4 + i * 0.01 for i in range(120)],
        ):
            data = bars(closes)
            for i, bar in enumerate(data):
                bar["open"] += 0.05 if i % 2 else -0.05
                self.assertEqual(
                    scan.combined_condition(data, i),
                    verified.base.combined_condition(data, i),
                )
                expected, actual = (
                    verified.trend_values(data, i),
                    scan.trend_values(data, i),
                )
                self.assertEqual(
                    actual["medium"] == "medium_up", bool(expected["medium_up"])
                )
                self.assertEqual(
                    actual["recent"] == "recent_strong", bool(expected["recent_strong"])
                )
                for key in ("ma5", "ma20", "ma60", "ma60_lag20", "past_ret5"):
                    self.assertEqual(actual[key], expected[key])

    def test_oversold_exact_rsi_and_j_boundaries(self):
        data = bars([100] * 99 + [101])
        data[-1]["open"] = 100
        values = [scan.trend_values(data, i) for i in range(len(data))]
        rsi, j = [50] * 100, [50] * 100
        for previous_rsi, current_rsi, previous_j, expected in (
            (29, 34, 0, True),
            (29, 33.999, 0, False),
            (30, 35, 0, False),
            (30, 35, -0.001, True),
        ):
            with self.subTest(
                previous_rsi=previous_rsi,
                current_rsi=current_rsi,
                previous_j=previous_j,
            ):
                rsi[-2:] = [previous_rsi, current_rsi]
                j[-2] = previous_j
                result = scan.event_triggers(data, 99, values, rsi, j)[0]
                self.assertEqual(result["pat_oversold_fix"], expected)

    def test_pullback_confirmation_and_three_percent_invalidation(self):
        data = bars(list(range(100, 202)))
        data[100]["low"] = scan.trend_values(data, 100)["ma20"]
        event = next(e for e in history(data)[1] if e["kind"] == "pat_pullback_trend")
        self.assertEqual(event["status"], "confirmed")
        # Solve close = .97 * inclusive MA20, then cross the strict boundary.
        boundary = 0.97 * sum(b["close"] for b in data[-20:-1]) / (20 - 0.97)
        data[-1]["close"] = boundary + 0.00001
        event = next(e for e in history(data)[1] if e["kind"] == "pat_pullback_trend")
        self.assertNotEqual(event["status"], "invalidated")
        data[-1]["close"] = boundary - 0.00001
        event = next(e for e in history(data)[1] if e["kind"] == "pat_pullback_trend")
        self.assertEqual(event["status"], "invalidated")

    def test_ma_inclusive_and_lag20(self):
        data = bars(list(range(1, 101)))
        result = scan.trend_values(data, 99)
        self.assertEqual(result["ma5"], 98)
        self.assertEqual(result["ma20"], 90.5)
        self.assertEqual(result["ma60"], 70.5)
        self.assertEqual(result["ma60_lag20"], 50.5)
        self.assertAlmostEqual(result["past_ret5"], 100 / 95 - 1)
        self.assertIsNone(scan.trend_values(data, 78)["medium"])
        self.assertEqual(scan.trend_values(data, 79)["medium"], "medium_up")

    def test_medium_recent_and_volume_directions(self):
        for closes, medium, recent, volume in [
            (list(range(100, 200)), "medium_up", "recent_strong", "vol_price_strong"),
            (list(range(200, 100, -1)), "medium_down", "recent_weak", "vol_price_weak"),
            ([100] * 100, "medium_flat", "recent_unclear", "vol_price_neutral"),
        ]:
            with self.subTest(medium=medium):
                result = scan.analyze_bars(bars(closes))
                self.assertEqual(
                    result["labels"], [medium, recent, "phase_ongoing", volume]
                )

    def test_flat_ma60_slope_is_not_up(self):
        data = bars([10] * 40 + [8] * 40 + [10] * 20)
        t = scan.trend_values(data, 99)
        self.assertEqual(t["ma60"], t["ma60_lag20"])
        self.assertGreater(t["ma20"], t["ma60"])
        self.assertEqual(t["medium"], "medium_flat")

    def test_zero_five_day_return_is_unclear(self):
        data = bars([10] * 80 + [9] * 14 + [11] * 6)
        t = scan.trend_values(data, 99)
        self.assertGreater(t["ma5"], t["ma20"])
        self.assertEqual(t["past_ret5"], 0)
        self.assertEqual(t["recent"], "recent_unclear")

    def test_phase_new_turn(self):
        result = scan.analyze_bars(bars([100] * 80 + list(range(101, 121))))
        self.assertIn("phase_new_turn", result["labels"])
        self.assertTrue(result["transitions"])
        self.assertEqual(
            result["transitions"][0]["date"], bars([100] * 100)[80]["date"]
        )

    def test_volume_below_one_is_neutral(self):
        data = bars(list(range(100, 200)))
        data[-1]["vol"] = 99.99
        self.assertIn("vol_price_neutral", scan.analyze_bars(data)["labels"])

    def test_insufficient_never_neutral(self):
        for length in (0, 59, 60, 79, 80, 99):
            with (
                self.subTest(length=length),
                self.assertRaisesRegex(ValueError, "insufficient history"),
            ):
                scan.analyze_bars(bars([100] * length))
        with self.assertRaisesRegex(ValueError, "insufficient volume"):
            scan.analyze_bars(bars([100] * 100, [0] * 100))
        with self.assertRaisesRegex(ValueError, "insufficient history"):
            scan.analyze_bars(bars([100] * 100), 101)

    def test_first_red_fixed_threshold_and_rising_edge(self):
        data = bars([120] * 80 + [110] * 15 + [90] * 5 + [95])
        data[-1]["open"] = 94
        self.assertTrue(scan.combined_condition(data, 100))  # exactly five below
        self.assertTrue(trigger(data)["pat_first_redk"])
        data[-2]["close"] = 110  # four below
        self.assertFalse(scan.combined_condition(data, 100))
        data[-2]["close"] = 90
        data[-1]["open"] = 95  # doji
        self.assertFalse(trigger(data)["pat_first_redk"])
        data[-1]["open"] = 94
        data.append(
            {**data[-1], "date": "2025-04-12", "open": 94, "close": 96, "high": 97}
        )
        self.assertTrue(scan.combined_condition(data, 101))
        self.assertFalse(trigger(data)["pat_first_redk"])

    def test_breakout_excludes_today_and_is_strict(self):
        data = bars([100] * 99 + [100.1])
        self.assertFalse(trigger(data)["pat_breakout20"])
        data[-1]["close"] = 100.10001
        self.assertTrue(trigger(data)["pat_breakout20"])
        data[-1]["high"] = 1000
        self.assertTrue(trigger(data)["pat_breakout20"])

    def test_weak_volume_both_strict_boundaries(self):
        data = bars([100] * 99 + [101.0001], [21] * 99 + [16])
        self.assertFalse(trigger(data)["pat_weak_volume"])  # ratio == .8
        data[-1]["vol"] = 15.99
        self.assertTrue(trigger(data)["pat_weak_volume"])
        data[-1]["close"] = 101  # exactly 1%
        self.assertFalse(trigger(data)["pat_weak_volume"])

    def test_reversal_cross_equality_and_volume(self):
        up, down = bars([100] * 99 + [102]), bars([100] * 99 + [98])
        self.assertTrue(trigger(up)["pat_reversal_up"])
        self.assertTrue(trigger(down)["pat_reversal_down"])
        up[-1]["vol"] = 99.99
        self.assertFalse(trigger(up)["pat_reversal_up"])
        self.assertFalse(trigger(bars([100] * 100))["pat_reversal_up"])
        self.assertFalse(trigger(bars([100] * 100))["pat_reversal_down"])

    def test_pullback_two_percent_inclusive(self):
        data = bars(list(range(100, 200)))
        ma = scan.trend_values(data, 99)["ma20"]
        for factor, expected in (
            (0.98, True),
            (1.02, True),
            (0.97999, False),
            (1.02001, False),
        ):
            with self.subTest(factor=factor):
                data[-1]["low"] = ma * factor
                self.assertEqual(trigger(data)["pat_pullback_trend"], expected)
        self.assertFalse(trigger(bars(list(range(200, 100, -1))))["pat_pullback_trend"])

    def test_oversold_repair_requires_rsi_gain_and_red(self):
        data = bars([150 - i * 0.5 for i in range(99)] + [104])
        data[-1]["open"] = 101
        self.assertTrue(trigger(data)["pat_oversold_fix"])
        data[-1]["open"] = 104
        self.assertFalse(trigger(data)["pat_oversold_fix"])
        data[-1].update(open=100.99, close=101.001)
        self.assertFalse(trigger(data)["pat_oversold_fix"])

    def test_oscillator_initialization_and_flat_boundaries(self):
        rsi, j = scan.oscillators(bars([100] * 100))
        self.assertIsNone(rsi[5])
        self.assertEqual(rsi[6], 50)
        self.assertIsNone(j[7])
        self.assertAlmostEqual(j[8], 50)
        rsi, _ = scan.oscillators(bars(list(range(100, 200))))
        self.assertEqual(rsi[-1], 100)

    def test_breakout_lifecycle_and_false_break_three_day_boundary(self):
        for age, expected in ((1, True), (3, True), (4, False)):
            with self.subTest(age=age):
                data = bars([100] * 100 + [102] + [102] * (age - 1) + [99])
                data[100]["high"] = 104  # no repeated breakout while holding
                latest, events, _ = history(data)
                self.assertEqual(latest["pat_breakdown_false"], expected)
                event = next(e for e in events if e["kind"] == "pat_breakout20")
                self.assertEqual(event["status"], "invalidated")
                if age > 1:
                    self.assertEqual(event["confirmed_on"], data[101]["date"])
                self.assertTrue(event["late_registration"])
        data = bars([100] * 100 + [102, 102])
        data[100]["high"] = 104
        self.assertEqual(
            next(e for e in history(data)[1] if e["kind"] == "pat_breakout20")[
                "status"
            ],
            "confirmed",
        )

    def test_box_retest_and_lifecycle(self):
        data = bars([100] * 100 + [102, 102, 102, 99])
        data[100]["high"] = 104
        data[101]["low"] = 100.1  # exact prior box high
        self.assertTrue(history(data[:102])[0]["pat_box_retest"])
        event = next(e for e in history(data[:103])[1] if e["kind"] == "pat_box_retest")
        self.assertEqual(event["status"], "confirmed")
        event = next(e for e in history(data)[1] if e["kind"] == "pat_box_retest")
        self.assertEqual(event["status"], "invalidated")

    def test_reversal_confirmed_second_day_then_invalidated(self):
        for close, kind in ((102, "pat_reversal_up"), (98, "pat_reversal_down")):
            data = bars([100] * 100 + [close, close])
            event = next(e for e in history(data)[1] if e["kind"] == kind)
            self.assertEqual(event["valid_days"], 2)
            self.assertEqual(event["status"], "confirmed")
            data.append(
                {**data[-1], "date": "2025-04-13", "close": 90 if close > 100 else 110}
            )
            event = next(e for e in history(data)[1] if e["kind"] == kind)
            self.assertEqual(event["status"], "invalidated")

    def test_first_red_invalidated_only_below_trigger_low(self):
        data = bars([120] * 80 + [110] * 15 + [90] * 5 + [95])
        data[-1]["open"] = 94
        data.append({**data[-1], "date": "2025-04-12"})
        first = next(e for e in history(data)[1] if e["kind"] == "pat_first_redk")
        self.assertEqual(first["status"], "confirmed")
        data[-1]["low"] -= 0.001
        first = next(e for e in history(data)[1] if e["kind"] == "pat_first_redk")
        self.assertEqual(first["status"], "invalidated")

    def test_weak_volume_released_on_recovery(self):
        data = bars([100] * 100 + [102, 102], [100] * 100 + [10, 100])
        event = next(e for e in history(data)[1] if e["kind"] == "pat_weak_volume")
        self.assertEqual(event["status"], "released")

    def test_no_future_leakage(self):
        data = bars([100] * 100 + [102, 99])
        original = scan.analyze_bars(data[:101])
        scan.analyze_bars(data)
        self.assertEqual(scan.analyze_bars(data[:101]), original)
        self.assertTrue(original["patterns"]["pat_breakout20"])


class ParameterPoolTests(unittest.TestCase):
    def test_top_skips_funds_without_aborting_stock_scan(self):
        rows = [
            {"ts_code": "508009.SH"},
            {"ts_code": "159649.SZ"},
            {"ts_code": "000933.SZ"},
        ]
        with patch.object(scan, "fetch_json", return_value={"items": rows}):
            pool, _, limitations = scan.resolve_pool(
                scan.validate_params({"pool_type": "top"})
            )
        self.assertEqual([row["code"] for row in pool], ["000933.SZ"])
        self.assertIn("508009.SH,159649.SZ", limitations[0])

    def test_defaults(self):
        self.assertEqual(scan.validate_params({}), scan.DEFAULTS)

    def test_invalid_parameters(self):
        invalid = [
            {"pool_type": "bad"},
            {"pool_type": "list"},
            {"pool_type": "industry"},
            {"pool_codes": 933},
            {"top_by": "wrong"},
            {"window": 59},
            {"max_pool": 501},
            {"max_pool": 0},
            {"limit": True},
            {"limit": 1.5},
            {"top_limit": -1},
            {"min_market_cap_wan": -1},
            {"min_market_cap_wan": math.nan},
            {"min_market_cap_wan": math.inf},
            {"min_list_days": -1},
            {"index_code": "bad"},
            {"industry_code": "CI005001"},
            {"unexpected": 1},
        ]
        for params in invalid:
            with (
                self.subTest(params=params),
                self.assertRaises((ValueError, TypeError)),
            ):
                scan.validate_params(params)

    def test_code_normalization_dedup(self):
        self.assertEqual(
            scan.parse_codes("000933, 000933.sz,600519,300750.SZ,920001"),
            ["000933.SZ", "600519.SH", "300750.SZ", "920001.BJ"],
        )
        for value in (
            "",
            "933",
            "600519.SZ",
            "AAPL",
            "000933,",
            "510300",
            "９２０００１",
        ):
            with self.subTest(value=value), self.assertRaises(ValueError):
                scan.parse_codes(value)

    def test_list_pool_cap(self):
        rows, source, limits = scan.resolve_pool(
            scan.validate_params(
                {
                    "pool_type": "list",
                    "pool_codes": "000933,300750,600519",
                    "max_pool": 2,
                }
            )
        )
        self.assertEqual(len(rows), 2)
        self.assertEqual(source, "params.pool_codes")
        self.assertIn("3 -> 2", limits[0])

    def test_auto_top_industry_leaders_screen_routes(self):
        for kind, path, params, row in [
            (
                "auto",
                "/api/v1/kline/top",
                {"by": "consecutive", "limit": 100},
                {"code": "000933"},
            ),
            (
                "top",
                "/api/v1/kline/top",
                {"by": "consecutive", "limit": 100},
                {"ts_code": "000933.SZ"},
            ),
            (
                "industry",
                scan.CI,
                {"l1_code": "CI005001.CI", "limit": 1000},
                {"ts_code": "000933.SZ", "l1_code": "CI005001.CI"},
            ),
            (
                "leaders",
                "/api/v1/industry-leaders/leaders",
                {"limit": 500},
                {"stock_code": "000933", "stock_name": "样本"},
            ),
            ("screen", scan.BASIC, {"limit": 6000}, {"ts_code": "000933.SZ"}),
        ]:
            with (
                self.subTest(kind=kind),
                patch.object(
                    scan, "fetch_json", return_value={"items": [row]}
                ) as fetch,
            ):
                rows, _, _ = scan.resolve_pool(
                    scan.validate_params(
                        {
                            "market": "cn",
                            "pool_type": kind,
                            "industry_code": "CI005001.CI",
                        }
                    )
                )
                self.assertEqual(rows[0]["code"], "000933.SZ")
                fetch.assert_called_once_with(path, params)

    def test_index_latest_snapshot_and_con_code(self):
        rows = [
            {
                "index_code": "000300.SH",
                "con_code": "000933.SZ",
                "trade_date": "20260901",
            },
            {"con_code": "300750.SZ", "trade_date": "20260916"},
        ]
        with patch.object(scan, "fetch_json", return_value={"items": rows}):
            pool, source, limitations = scan.resolve_pool(
                scan.validate_params({"market": "cn", "pool_type": "index"})
            )
        self.assertEqual([r["code"] for r in pool], ["300750.SZ"])
        self.assertTrue(source.endswith("weight"))
        self.assertFalse(limitations)

    def test_index_fallback_on_empty_or_unavailable(self):
        for first in ({"items": []}, RuntimeError("unavailable")):
            with (
                self.subTest(first=first),
                patch.object(
                    scan,
                    "fetch_json",
                    side_effect=[first, {"items": [{"ts_code": "000933.SZ"}]}],
                ) as fetch,
            ):
                _, source, limitations = scan.resolve_pool(
                    scan.validate_params({"market": "cn", "pool_type": "index"})
                )
                self.assertIn("l1_code=CI005001.CI", source)
                self.assertIn("not 000300.SH", limitations[0])
                self.assertEqual(fetch.call_args.args[1]["l1_code"], "CI005001.CI")

    def test_empty_pool_fails(self):
        with (
            patch.object(scan, "fetch_json", return_value={"items": []}),
            self.assertRaisesRegex(ValueError, "empty pool"),
        ):
            scan.resolve_pool(scan.validate_params({}))


class WatchlistTests(unittest.TestCase):
    def setUp(self):
        self.conn = sqlite3.connect(":memory:")
        self.conn.row_factory = sqlite3.Row
        self.addCleanup(self.conn.close)
        self.conn.execute(
            "CREATE TABLE watchlist_item "
            "(id INTEGER PRIMARY KEY, user_id INTEGER, type TEXT, "
            "symbol TEXT, name TEXT, market TEXT)"
        )
        self.conn.executemany(
            "INSERT INTO watchlist_item (user_id, type, symbol, name, market) "
            "VALUES (?, ?, ?, ?, ?)",
            [
                (15, "fund", "000001", "基金", "CN"),
                (15, "hk", "00700", "港股", "HK"),
                (15, "us", "AAPL", "美股", "US"),
                (15, "stock", "600519", "贵州茅台", "CN"),
                (15, "stock", "000933.SZ", "神火股份", "A"),
                (15, "stock", "600519", "错误市场", "HK"),
                (15, "stock", "000933", "未知市场", None),
                (16, "stock", "300750", "其他用户", "CN"),
            ],
        )
        self.conn.commit()
        self.get_conn = Mock(return_value=self.conn)
        self.enterContext(
            patch.dict(sys.modules, {"app.db": SimpleNamespace(get_conn=self.get_conn)})
        )

    def test_default_auto_watchlist_mixes_stocks_and_excludes_funds_and_us(self):
        self.conn.executemany(
            "INSERT INTO watchlist_item (user_id, type, symbol, name, market) "
            "VALUES (15, ?, ?, ?, ?)",
            [
                ("hk", "00939", "建设银行", None),
                ("stock", "00100", "MINIMAX-W", "HK"),
                ("hk", "00700.HK", "重复", "HK"),
                ("fund", "02800", "港股基金", "HK"),
            ],
        )
        self.conn.commit()
        with (
            patch.object(scan, "fetch_json", return_value={"items": []}),
            patch.object(scan, "load_bars", return_value=bars([100] * 100)) as load,
        ):
            result = scan.scan(
                scan.validate_params({"pool_type": "watchlist", "user_id": 15}),
                datetime(2025, 4, 11, 17, tzinfo=ZoneInfo("Asia/Shanghai")),
            )
        self.assertEqual(result["market"], "auto")
        self.assertEqual(result["pool_size"], 5)
        self.assertEqual(result["filtered_count"], 5)
        self.assertEqual(result["summary"]["cn_eligible"], 2)
        self.assertEqual(result["summary"]["hk_eligible"], 3)
        self.assertEqual(
            {c.args[0]: c.kwargs.get("market", "cn") for c in load.call_args_list},
            {
                "600519.SH": "cn",
                "000933.SZ": "cn",
                "00700.HK": "hk",
                "00939.HK": "hk",
                "00100.HK": "hk",
            },
        )
        disclosure = result["summary"]["limitations"][0]
        self.assertIn("watchlist_total=11; watchlist_excluded=4", disclosure)
        self.assertIn("watchlist_a_share_entries=2; watchlist_hk_entries=5", disclosure)
        # Market metadata determines asset inclusion; canonical codes route the data.
        # A mislabeled duplicate is deduplicated after code normalization.
        self.assertEqual(
            self.conn.execute("SELECT COUNT(*) FROM watchlist_item").fetchone()[0], 12
        )

    def test_auto_empty_watchlist_discloses_supported_assets(self):
        with self.assertRaisesRegex(
            ValueError, "自选池无可用 A 股/港股股票.*watchlist_total=0"
        ):
            scan.resolve_pool(
                scan.validate_params({"pool_type": "watchlist", "user_id": 999})
            )

    def test_scan_filters_assets_and_scopes_user(self):
        with (
            patch.object(scan, "fetch_json", return_value={"items": []}),
            patch.object(scan, "load_bars", return_value=bars([100] * 100)) as load,
        ):
            result = scan.scan(
                scan.validate_params(
                    {"market": "cn", "pool_type": "watchlist", "user_id": "15"}
                ),
                datetime(2025, 4, 11, 16, tzinfo=ZoneInfo("Asia/Shanghai")),
            )
        self.assertEqual(result["actual_source"], "watchlist")
        self.assertEqual(result["summary"]["actual_source"], "watchlist")
        self.assertEqual(result["pool_size"], 2)
        self.assertEqual(result["eligible_size"], 2)
        self.assertEqual(result["insufficient_count"], 0)
        self.assertEqual(
            {call.args[0] for call in load.call_args_list}, {"600519.SH", "000933.SZ"}
        )
        disclosure = result["summary"]["limitations"][0]
        self.assertIn("watchlist_total=7", disclosure)
        self.assertIn("watchlist_excluded=5", disclosure)
        self.assertIn("watchlist_a_share_entries=2", disclosure)
        self.assertEqual(
            self.conn.execute("SELECT COUNT(*) FROM watchlist_item").fetchone()[0], 8
        )

    def test_hk_watchlist_accepts_type_or_market_and_rejects_invalid_codes(self):
        self.conn.executemany(
            "INSERT INTO watchlist_item (user_id, type, symbol, name, market) "
            "VALUES (?, ?, ?, ?, ?)",
            [
                (15, "hk", "00939", "建设银行", None),
                (15, "stock", "00100", "MINIMAX-W", "HK"),
                (15, "hk", "00700.HK", "重复", "HK"),
                (16, "hk", "01810", "其他用户", "HK"),
            ],
        )
        self.conn.commit()
        with (
            patch.object(scan, "fetch_json", return_value={"items": []}),
            patch.object(scan, "load_bars", return_value=bars([100] * 100)) as load,
        ):
            result = scan.scan(
                scan.validate_params(
                    {"market": "hk", "pool_type": "watchlist", "user_id": 15}
                ),
                datetime(2025, 4, 11, 17, tzinfo=ZoneInfo("Asia/Shanghai")),
            )
        self.assertEqual(result["market"], "hk")
        self.assertEqual(result["pool_size"], 3)
        self.assertEqual(result["eligible_size"], 3)
        self.assertEqual(result["insufficient_count"], 0)
        self.assertEqual(
            {call.args[0] for call in load.call_args_list},
            {"00700.HK", "00939.HK", "00100.HK"},
        )
        self.assertTrue(all(c.kwargs == {"market": "hk"} for c in load.call_args_list))
        limitations = result["summary"]["limitations"]
        self.assertIn("watchlist_total=10; watchlist_excluded=5", limitations[0])
        self.assertIn("watchlist_hk_entries=5", limitations[0])
        self.assertIn("excluded non-HK/invalid pool codes: 600519", limitations)
        self.assertEqual(
            self.conn.execute("SELECT COUNT(*) FROM watchlist_item").fetchone()[0], 12
        )

    def test_hk_watchlist_empty_and_pool_limit(self):
        stocks, _, limitations = scan.resolve_pool(
            scan.validate_params(
                {"market": "hk", "pool_type": "watchlist", "user_id": 15, "max_pool": 1}
            )
        )
        self.assertEqual([s["code"] for s in stocks], ["00700.HK"])
        self.assertIn("watchlist_excluded=5", limitations[0])
        with self.assertRaisesRegex(ValueError, "自选池无可用 港股.*watchlist_total=0"):
            scan.resolve_pool(
                scan.validate_params(
                    {"market": "hk", "pool_type": "watchlist", "user_id": 999}
                )
            )

    def test_max_pool_applies_after_asset_filtering(self):
        stocks, source, limitations = scan.resolve_pool(
            scan.validate_params(
                {"market": "cn", "pool_type": "watchlist", "user_id": 15, "max_pool": 1}
            )
        )
        self.assertEqual(source, "watchlist")
        self.assertEqual([s["code"] for s in stocks], ["600519.SH"])
        self.assertEqual(stocks[0]["name"], "贵州茅台")
        self.assertIn("watchlist_excluded=5", limitations[0])
        self.assertIn("2 -> 1", limitations[-1])

    def test_invalid_codes_and_duplicates_use_existing_pool_rules(self):
        self.conn.executemany(
            "INSERT INTO watchlist_item (user_id, type, symbol, name, market) "
            "VALUES (15, 'stock', ?, '', 'CN')",
            [("600519.SH",), ("AAPL",)],
        )
        self.conn.commit()
        stocks, _, limitations = scan.resolve_pool(
            scan.validate_params(
                {"market": "cn", "pool_type": "watchlist", "user_id": 15}
            )
        )
        self.assertEqual(len(stocks), 2)
        self.assertIn("watchlist_excluded=5", limitations[0])
        self.assertIn("excluded non-A-share/invalid pool codes: AAPL", limitations)

    def test_missing_or_invalid_user_id_emits_error_before_db_read(self):
        for user_id in (None, "", "bad", 0, -1, True, 15.5):
            with self.subTest(user_id=user_id):
                out = io.StringIO()
                params = {"pool_type": "watchlist"}
                if user_id is not None:
                    params["user_id"] = user_id
                with (
                    patch.object(sys, "argv", ["trend_scan", "--task-id", "0"]),
                    patch.object(scan, "load_params", return_value=params),
                    redirect_stdout(out),
                ):
                    self.assertEqual(scan.main(), 1)
                envelope = json.loads(out.getvalue())
                self.assertFalse(envelope["ok"])
                self.assertIn("缺少 user_id", envelope["error"])
        self.get_conn.assert_not_called()

    def test_empty_and_non_a_only_watchlists_report_counts(self):
        self.conn.execute(
            "DELETE FROM watchlist_item WHERE user_id = 15 AND type = 'stock'"
        )
        self.conn.commit()
        for user_id, total in ((15, 3), (999, 0)):
            with (
                self.subTest(user_id=user_id),
                self.assertRaisesRegex(
                    ValueError,
                    f"自选池无可用 A 股股票.*watchlist_total={total}; watchlist_excluded={total}",
                ),
            ):
                scan.resolve_pool(
                    scan.validate_params(
                        {"market": "cn", "pool_type": "watchlist", "user_id": user_id}
                    )
                )

    def test_runner_user_id_is_accepted_for_existing_pools(self):
        stocks, source, _ = scan.resolve_pool(
            scan.validate_params(
                {"pool_type": "list", "pool_codes": "600519", "user_id": 15}
            )
        )
        self.assertEqual(source, "params.pool_codes")
        self.assertEqual(stocks[0]["code"], "600519.SH")
        self.get_conn.assert_not_called()


class HKTests(unittest.TestCase):
    def params(self, **extra):
        return scan.validate_params(
            {"market": "hk", "pool_type": "list", "pool_codes": "00700", **extra}
        )

    def test_market_and_code_normalization(self):
        self.assertEqual(scan.validate_params({})["market"], "auto")
        self.assertEqual(self.params(market=" HK ")["market"], "hk")
        self.assertEqual(scan.validate_params({"market": " CN "})["market"], "cn")
        self.assertEqual(
            scan.parse_codes("00700, 00700.hk,00939.HK", "hk"),
            ["00700.HK", "00939.HK"],
        )
        self.assertEqual(
            scan.parse_codes("600519,000933.SZ"), ["600519.SH", "000933.SZ"]
        )
        for code in ("700", "600519", "00700.SH", "AAPL", "００７００", ""):
            with self.subTest(code=code), self.assertRaises(ValueError):
                self.params(pool_codes=code)
        for market in ("us", "", None, 1):
            with (
                self.subTest(market=market),
                self.assertRaises((ValueError, TypeError)),
            ):
                self.params(market=market)
        with self.assertRaises(ValueError):
            scan.validate_params(
                {"market": "cn", "pool_type": "list", "pool_codes": "00700.HK"}
            )

    def test_unsupported_pools_emit_error_before_fetch(self):
        for kind in ("auto", "top", "index", "industry", "leaders"):
            out = io.StringIO()
            with (
                self.subTest(kind=kind),
                patch.object(sys, "argv", ["trend_scan", "--task-id", "0"]),
                patch.object(
                    scan,
                    "load_params",
                    return_value={"market": "hk", "pool_type": kind},
                ),
                patch.object(scan, "fetch_json") as fetch,
                redirect_stdout(out),
            ):
                self.assertEqual(scan.main(), 1)
            result = json.loads(out.getvalue())
            self.assertFalse(result["ok"])
            self.assertIn(f"market=hk 暂不支持 pool_type={kind}", result["error"])
            fetch.assert_not_called()

    def test_hk_daily_endpoint_limit_sort_and_cache_isolation(self):
        data = bars([100] * 3)
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "00700.HK.json.gz"
            with gzip.open(path, "wt") as handle:
                json.dump(
                    {
                        "version": 1,
                        "endpoint": scan.DAILY,
                        "ts_code": "00700.HK",
                        "adjustment": "none",
                        "start": "2025-01-01",
                        "end": "2025-01-03",
                        "bars": bars([200] * 3),
                    },
                    handle,
                )
            before = path.read_bytes()
            with (
                patch.dict(os.environ, {"MYFUND_TREND_CACHE_DIR": folder}),
                patch.object(
                    scan, "fetch_json", return_value={"items": data[::-1]}
                ) as fetch,
            ):
                result = scan.load_bars(
                    "00700.HK", date(2025, 1, 1), date(2025, 1, 3), market="hk"
                )
            self.assertEqual(result, data)
            fetch.assert_called_once_with(
                scan.HK_DAILY,
                {
                    "ts_code": "00700.HK",
                    "start_date": "20250101",
                    "end_date": "20250103",
                    "limit": 3,
                },
            )
            self.assertEqual(path.read_bytes(), before)

    def test_hk_screen_listing_filter_and_cap_disclosure(self):
        rows = [
            {"ts_code": "00700.HK", "name": "腾讯", "list_date": "20250101"},
            {"ts_code": "00939.HK", "list_date": "20250102"},
            {"ts_code": "00100.HK"},
        ]
        with (
            patch.object(scan, "fetch_json", return_value={"items": rows}) as fetch,
            patch.object(scan, "load_bars", return_value=bars([100] * 100)) as load,
        ):
            result = scan.scan(
                self.params(
                    pool_type="screen", min_list_days=100, min_market_cap_wan=1e10
                ),
                datetime(2025, 4, 11, 17, tzinfo=ZoneInfo("Asia/Shanghai")),
            )
        fetch.assert_called_once_with(
            scan.HK_BASIC, {"list_status": "L", "limit": 15000}
        )
        self.assertEqual(result["actual_source"], scan.HK_BASIC)
        self.assertEqual(
            (
                result["pool_size"],
                result["eligible_size"],
                result["insufficient_count"],
            ),
            (3, 1, 1),
        )
        self.assertEqual(
            result["summary"]["filtered"],
            [{"code": "00939.HK", "reason": "min_list_days"}],
        )
        self.assertIn(
            "min_market_cap_wan filter skipped",
            " ".join(result["summary"]["limitations"]),
        )
        load.assert_called_once()

    def test_hk_screen_truncation_is_reported(self):
        with patch.object(
            scan,
            "fetch_json",
            return_value={"items": [{"ts_code": "00700.HK"}] * 15000},
        ):
            _, _, limitations = scan.resolve_pool(self.params(pool_type="screen"))
        self.assertIn("hk/basic reached 15000; universe may be truncated", limitations)

    def test_hk_missing_name_remains_empty_in_picks(self):
        data = bars(
            [50 + i for i in range(80)] + [130 - i / 10 for i in range(20)] + [135]
        )
        data[-1]["open"] = 134
        for response in ({"items": []}, RuntimeError("unavailable")):
            with (
                self.subTest(response=response),
                patch.object(scan, "fetch_json", side_effect=[response]),
                patch.object(scan, "load_bars", return_value=data),
            ):
                result = scan.scan(self.params())
            self.assertEqual(result["picks"][0]["name"], "")
            self.assertIn(
                "HK missing names=1; name remains empty",
                result["summary"]["limitations"],
            )

    def test_hk_short_history_remains_insufficient(self):
        with (
            patch.object(scan, "fetch_json", return_value={"items": []}),
            patch.object(scan, "load_bars", return_value=bars([100] * 99)),
        ):
            result = scan.scan(self.params())
        self.assertEqual(
            (result["eligible_size"], result["insufficient_count"]), (0, 1)
        )
        self.assertEqual(result["insufficient_pct"], 100)
        self.assertEqual(
            result["summary"]["insufficient"][0]["reason"],
            "insufficient history: 99 < 100",
        )
        self.assertTrue(all(result[k] == 0 for k in scan.COUNTS))

    def test_hk_close_gate_and_cn_unchanged(self):
        for market, hour, minute, expected in (
            ("hk", 15, 30, 10),
            ("hk", 16, 9, 10),
            ("hk", 16, 10, 11),
            ("cn", 14, 59, 10),
            ("cn", 15, 0, 11),
        ):
            with (
                self.subTest(market=market, hour=hour, minute=minute),
                patch.object(scan, "fetch_json", return_value={"items": []}),
                patch.object(scan, "load_bars", return_value=bars([100] * 100)) as load,
            ):
                scan.scan(
                    self.params(
                        market=market,
                        pool_codes="00700" if market == "hk" else "600519",
                    ),
                    datetime(
                        2025, 4, 11, hour, minute, tzinfo=ZoneInfo("Asia/Shanghai")
                    ),
                )
            self.assertEqual(load.call_args.args[2], date(2025, 4, expected))

    def test_explicit_cn_matches_default_full_output_and_requests(self):
        results, requests = [], []
        for extra in ({}, {"market": "cn"}):
            with (
                patch.object(scan, "fetch_json", return_value={"items": []}) as fetch,
                patch.object(scan, "load_bars", return_value=bars([100] * 100)) as load,
            ):
                results.append(
                    scan.scan(
                        scan.validate_params(
                            {"pool_type": "list", "pool_codes": "600519", **extra}
                        ),
                        datetime(2025, 4, 11, 16, tzinfo=ZoneInfo("Asia/Shanghai")),
                    )
                )
                requests.append((fetch.call_args_list, load.call_args_list))
            fetch.assert_called_once_with(scan.BASIC, {"limit": 6000})
            self.assertFalse(load.call_args.kwargs)
        self.assertEqual(results[0].pop("market"), "auto")
        self.assertEqual(results[1].pop("market"), "cn")
        results[0]["summary"].pop("fetch_ranges")
        self.assertEqual(results[0], results[1])
        self.assertEqual(requests[0], requests[1])


class AutoMarketTests(unittest.TestCase):
    def params(self, **extra):
        return scan.validate_params(
            {"pool_type": "list", "pool_codes": "000933,00700", **extra}
        )

    def test_mixed_code_identification_and_schema(self):
        self.assertEqual(
            scan.parse_codes("000933,00700,00700.HK,600519.SH,00939.hk", "auto"),
            ["000933.SZ", "00700.HK", "600519.SH", "00939.HK"],
        )
        for code, market in (("000933", "cn"), ("00700", "hk"), ("00700.HK", "hk")):
            self.assertEqual(scan.infer_market(code), market)
        for code in ("AAPL", "700", "00700.SH", "600519.HK", "510300", "００７００"):
            with self.subTest(code=code), self.assertRaises(ValueError):
                self.params(pool_codes=code)
        prop = json.loads((SCRIPTS / "trend_scan.json").read_text())["paramsSchema"][
            "properties"
        ]["market"]
        self.assertEqual(prop["enum"], ["auto", "cn", "hk"])
        self.assertEqual(prop["enumNames"], ["自动（A股+港股）", "A股", "港股"])
        self.assertEqual(prop["enumNamesEn"], ["Auto (CN+HK)", "A-shares", "HK stocks"])
        self.assertEqual(prop["default"], "auto")
        self.assertEqual(prop["title"], "市场")

    def test_mixed_daily_routes_and_independent_close_gates(self):
        for hour, minute, cn_day, hk_day in (
            (14, 59, 10, 10),
            (15, 0, 11, 10),
            (16, 9, 11, 10),
            (16, 10, 11, 11),
        ):
            calls = []

            def fetch(path, params, calls=calls):
                calls.append((path, params))
                if path in (scan.BASIC, scan.HK_BASIC):
                    return {"items": []}
                self.assertEqual(
                    path,
                    scan.HK_DAILY if params["ts_code"].endswith(".HK") else scan.DAILY,
                )
                return {"items": bars([100] * 100)}

            with (
                self.subTest(hour=hour, minute=minute),
                tempfile.TemporaryDirectory() as folder,
                patch.dict(os.environ, {"MYFUND_TREND_CACHE_DIR": folder}),
                patch.object(scan, "fetch_json", side_effect=fetch),
            ):
                result = scan.scan(
                    self.params(),
                    datetime(
                        2025, 4, 11, hour, minute, tzinfo=ZoneInfo("Asia/Shanghai")
                    ),
                )
            self.assertEqual(result["eligible_size"], 2)
            daily = {
                path: params
                for path, params in calls
                if path in (scan.DAILY, scan.HK_DAILY)
            }
            self.assertEqual(daily[scan.DAILY]["end_date"], f"202504{cn_day}")
            self.assertEqual(daily[scan.HK_DAILY]["end_date"], f"202504{hk_day}")
            self.assertIn("limit", daily[scan.HK_DAILY])
            self.assertNotIn("limit", daily[scan.DAILY])
            self.assertEqual({p["market"] for p in result["picks"]}, {"cn", "hk"})
            for market, day in (("cn", cn_day), ("hk", hk_day)):
                self.assertEqual(result["summary"][f"{market}_eligible"], 1)
                self.assertEqual(
                    result["summary"]["fetch_ranges"][market]["end"], f"2025-04-{day}"
                )

    def test_auto_screen_combines_basics_and_only_cn_filters_market_cap(self):
        calls = []

        def fetch(path, params):
            calls.append((path, params))
            if path == scan.BASIC:
                return {"items": [{"ts_code": "000933.SZ", "list_date": "20200101"}]}
            if path == scan.HK_BASIC:
                return {
                    "items": [
                        {"ts_code": "00700.HK", "list_date": "20200101"},
                        {"ts_code": "00939.HK", "list_date": "20250410"},
                    ]
                }
            self.assertEqual(path, "/api/v1/findata/stock/daily-basic")
            self.assertEqual(params["ts_code"], "000933.SZ")
            return {"items": [{"total_mv": 99}]}

        with (
            patch.object(scan, "fetch_json", side_effect=fetch),
            patch.object(scan, "load_bars", return_value=bars([100] * 100)),
        ):
            result = scan.scan(
                self.params(
                    pool_type="screen", min_market_cap_wan=100, min_list_days=100
                ),
                datetime(2025, 4, 11, 17, tzinfo=ZoneInfo("Asia/Shanghai")),
            )
        self.assertEqual(result["pool_size"], 3)
        self.assertEqual(result["eligible_size"], 1)
        self.assertEqual(result["picks"][0]["code"], "00700.HK")
        self.assertEqual(result["summary"]["cn_filtered"], 1)
        self.assertEqual(result["summary"]["hk_filtered"], 1)
        self.assertEqual(result["summary"]["cn_eligible"], 0)
        self.assertEqual(result["summary"]["hk_eligible"], 1)
        self.assertEqual(
            Counter(path for path, _ in calls),
            Counter(
                {
                    scan.BASIC: 1,
                    scan.HK_BASIC: 1,
                    "/api/v1/findata/stock/daily-basic": 1,
                }
            ),
        )
        self.assertIn((scan.HK_BASIC, scan.HK_BASIC_PARAMS), calls)
        self.assertIn(scan.BASIC, result["actual_source"])
        self.assertIn(scan.HK_BASIC, result["actual_source"])
        self.assertIn(
            "min_market_cap_wan filter skipped",
            " ".join(result["summary"]["limitations"]),
        )

    def test_auto_screen_truncation_and_upstream_failure_are_explicit(self):
        with patch.object(
            scan,
            "fetch_json",
            side_effect=[
                {"items": [{"ts_code": "000933.SZ"}]},
                {"items": [{"ts_code": "00700.HK"}] * 15000},
            ],
        ):
            stocks, _, limits = scan.resolve_pool(self.params(pool_type="screen"))
        self.assertEqual(len(stocks), 2)
        self.assertIn("hk/basic reached 15000; universe may be truncated", limits)
        with (
            patch.object(
                scan,
                "fetch_json",
                side_effect=[{"items": []}, RuntimeError("hk unavailable")],
            ),
            self.assertRaisesRegex(RuntimeError, "hk unavailable"),
        ):
            scan.resolve_pool(self.params(pool_type="screen"))

    def test_auto_screen_pool_cap_keeps_both_markets(self):
        with patch.object(
            scan,
            "fetch_json",
            side_effect=[
                {"items": [{"ts_code": "000933.SZ"}, {"ts_code": "600519.SH"}]},
                {"items": [{"ts_code": "00700.HK"}, {"ts_code": "00939.HK"}]},
            ],
        ):
            stocks, _, limits = scan.resolve_pool(
                self.params(pool_type="screen", max_pool=2)
            )
        self.assertEqual([s["code"] for s in stocks], ["000933.SZ", "00700.HK"])
        self.assertIn("4 -> 2", " ".join(limits))

    def test_auto_cn_only_pools_disclose_and_keep_cn_scope(self):
        for kind in ("auto", "top", "index", "industry", "leaders"):
            with (
                self.subTest(kind=kind),
                patch.object(
                    scan,
                    "fetch_json",
                    return_value={
                        "items": [
                            {"ts_code": "000933.SZ"},
                            {"ts_code": "00700.HK"},
                        ]
                    },
                ),
            ):
                stocks, _, limits = scan.resolve_pool(
                    self.params(pool_type=kind, industry_code="CI005001.CI")
                )
            self.assertEqual([s["code"] for s in stocks], ["000933.SZ"])
            self.assertIn("该池仅 A 股", " ".join(limits))

    def test_basic_failure_is_isolated_to_its_market(self):
        with (
            patch.object(
                scan,
                "fetch_json",
                side_effect=[
                    RuntimeError("cn unavailable"),
                    {
                        "items": [
                            {
                                "ts_code": "00700.HK",
                                "name": "腾讯",
                                "list_date": "20200101",
                            }
                        ]
                    },
                ],
            ),
            patch.object(scan, "load_bars", return_value=bars([100] * 100)),
        ):
            result = scan.scan(
                self.params(min_list_days=100),
                datetime(2025, 4, 11, 17, tzinfo=ZoneInfo("Asia/Shanghai")),
            )
        self.assertEqual(result["summary"]["cn_insufficient"], 1)
        self.assertEqual(result["summary"]["hk_eligible"], 1)
        self.assertEqual(result["picks"][0]["name"], "腾讯")

    def test_mixed_filter_counts_precede_pick_limit(self):
        with (
            patch.object(scan, "fetch_json", return_value={"items": []}),
            patch.object(
                scan,
                "load_bars",
                side_effect=lambda code, *a, **kw: (
                    bars(list(range(100, 200)))
                    if code.endswith(".HK")
                    else bars([100] * 100)
                ),
            ),
        ):
            result = scan.scan(
                self.params(
                    pool_codes="000933,00700,00939", filter_medium="up", limit=1
                )
            )
        self.assertEqual(
            (
                result["pool_size"],
                result["eligible_size"],
                result["filtered_count"],
                len(result["picks"]),
            ),
            (3, 3, 2, 1),
        )
        self.assertEqual(result["summary"]["cn_eligible"], 1)
        self.assertEqual(result["summary"]["hk_eligible"], 2)
        self.assertEqual(result["summary"]["hk_filtered_count"], 2)
        self.assertEqual(result["summary"]["cn_filtered_count"], 0)


class CombinationFilterTests(unittest.TestCase):
    # Explicit expected mappings keep schema and implementation drift visible.
    OPTIONS: ClassVar = {
        "filter_medium": {
            "up": "medium_up",
            "down": "medium_down",
            "flat": "medium_flat",
        },
        "filter_recent": {
            "strong": "recent_strong",
            "weak": "recent_weak",
            "unclear": "recent_unclear",
        },
        "filter_phase": {"ongoing": "phase_ongoing", "turn": "phase_new_turn"},
        "filter_volprice": {
            "strong": "vol_price_strong",
            "weak": "vol_price_weak",
            "neutral": "vol_price_neutral",
        },
        "filter_pattern": {
            "first_redk": "pat_first_redk",
            "breakout20": "pat_breakout20",
            "breakdown_false": "pat_breakdown_false",
            "reversal_up": "pat_reversal_up",
            "reversal_down": "pat_reversal_down",
            "pullback_trend": "pat_pullback_trend",
            "oversold_fix": "pat_oversold_fix",
            "weak_volume": "pat_weak_volume",
        },
    }

    def run_pool(self, params=None, analyses=None):
        params = params or {}
        codes = (
            ["00700.HK", "00939.HK", "01810.HK", "00005.HK", "02318.HK"]
            if params.get("market") == "hk"
            else ["000933.SZ", "300750.SZ", "600519.SH", "601899.SH", "002466.SZ"]
        )
        red = bars(
            [50 + i for i in range(80)] + [130 - i / 10 for i in range(20)] + [135]
        )
        red[-1]["open"] = 134
        series = [
            bars(list(range(100, 201))),
            bars(list(range(201, 100, -1))),
            bars([100] * 101),
            red,
            bars([100] * 99),  # Insufficient history must not pass any filters.
        ]
        data = dict(zip(codes, analyses if analyses is not None else series))
        p = scan.validate_params(
            {"pool_type": "list", "pool_codes": ",".join(codes), **params}
        )
        analyzer = (
            {"side_effect": lambda value, window: value}
            if analyses is not None
            else {"wraps": scan.analyze_bars}
        )
        with (
            patch.object(scan, "analyze_bars", **analyzer),
            patch.object(
                scan, "load_bars", side_effect=lambda code, *a, **kw: data[code]
            ),
            patch.object(
                scan,
                "fetch_json",
                return_value={
                    "items": [{"ts_code": c, "name": f"Stock {c}"} for c in codes]
                },
            ),
        ):
            return scan.scan(
                p, datetime(2025, 4, 11, 17, tzinfo=ZoneInfo("Asia/Shanghai"))
            )

    def test_all_any_returns_every_computable_stock_and_limit_only_caps_picks(self):
        baseline = self.run_pool()
        explicit = self.run_pool(dict.fromkeys(self.OPTIONS, "any"))
        self.assertEqual(explicit, baseline)
        self.assertEqual(baseline["eligible_size"], 4)
        self.assertEqual(baseline["insufficient_count"], 1)
        self.assertEqual(baseline["filtered_count"], 4)
        self.assertEqual(baseline["filter_summary"], "未设置条件（全池）")
        self.assertEqual(len(baseline["picks"]), 4)
        self.assertGreater(baseline["filtered_count"], baseline["combo_triple"])
        limited = self.run_pool({"limit": 1})
        self.assertEqual(limited["filtered_count"], 4)
        self.assertEqual(limited["picks"], baseline["picks"][:1])
        for pick in baseline["picks"]:
            self.assertTrue(pick["code"])
            self.assertTrue(pick["name"])
            self.assertEqual(len(pick["labels"]), 4)
            self.assertEqual(pick["first_seen"], "2025-04-11")
            self.assertTrue(pick["patterns"])

    def test_each_single_filter_matches_full_pool_counter_in_cn_and_hk(self):
        for market in ("cn", "hk"):
            baseline = self.run_pool({"market": market})
            for key, options in self.OPTIONS.items():
                for value, tag in options.items():
                    with self.subTest(market=market, key=key, value=value):
                        result = self.run_pool({"market": market, key: value})
                        expected = [
                            p
                            for p in baseline["picks"]
                            if tag in p["labels"] or p["patterns"].get(tag, False)
                        ]
                        self.assertEqual(result["picks"], expected)
                        self.assertEqual(result["filtered_count"], baseline[tag])
                        self.assertTrue(
                            result["filter_summary"].endswith(
                                f" → 共 {baseline[tag]} 只"
                            )
                        )
                        for counter in scan.COUNTS:
                            self.assertEqual(result[counter], baseline[counter])

    def test_multiple_conditions_and_compatible_triple(self):
        result = self.run_pool(
            {
                "filter_medium": "up",
                "filter_recent": "strong",
                "filter_pattern": "first_redk",
            }
        )
        self.assertEqual(result["filtered_count"], 1)
        self.assertEqual(result["filtered_count"], result["combo_triple"])
        self.assertEqual([p["code"] for p in result["picks"]], ["601899.SH"])
        self.assertEqual(
            result["filter_summary"],
            "中期方向: 上升；近期走势: 偏强；形态信号: 下跌后首次红K → 共 1 只",
        )

    def test_all_five_conditions_are_required(self):
        result = self.run_pool(
            {
                "filter_medium": "up",
                "filter_recent": "strong",
                "filter_phase": "ongoing",
                "filter_volprice": "strong",
                "filter_pattern": "breakout20",
            }
        )
        self.assertEqual(result["filtered_count"], 2)
        self.assertEqual(
            result["filter_summary"],
            "中期方向: 上升；近期走势: 偏强；变化过程: 持续中；"
            "量价强弱: 偏强待确认；形态信号: 20日高点突破 → 共 2 只",
        )
        # Change each dimension in isolation: every one must constrain the result.
        original = {
            "filter_medium": "up",
            "filter_recent": "strong",
            "filter_phase": "ongoing",
            "filter_volprice": "strong",
            "filter_pattern": "breakout20",
        }
        for key, value in (
            ("filter_medium", "down"),
            ("filter_recent", "weak"),
            ("filter_phase", "turn"),
            ("filter_volprice", "weak"),
            ("filter_pattern", "reversal_down"),
        ):
            with self.subTest(key=key):
                empty = self.run_pool({**original, key: value})
                self.assertEqual(empty["filtered_count"], 0)
                self.assertEqual(empty["picks"], [])
                self.assertTrue(empty["filter_summary"].endswith(" → 共 0 只"))

    def test_every_pattern_uses_today_trigger_not_historical_event(self):
        for value, tag in self.OPTIONS["filter_pattern"].items():
            with self.subTest(pattern=value):
                base = scan.analyze_bars(bars([100] * 101))
                past = {
                    **base,
                    "events": [{"kind": tag, "first_seen": "2025-04-10"}],
                }
                today = {**base, "patterns": {**base["patterns"], tag: True}}
                result = self.run_pool(
                    {"filter_pattern": value}, [past, today, base, base, base]
                )
                self.assertEqual(result["filtered_count"], 1)
                self.assertEqual(result[tag], 1)
                self.assertEqual([p["code"] for p in result["picks"]], ["300750.SZ"])

    def test_invalid_filters_fail_before_fetch(self):
        for key in self.OPTIONS:
            for invalid in ("invalid", "", "UP", None, 1, True, [], {}):
                with self.subTest(key=key, invalid=invalid):
                    out = io.StringIO()
                    with (
                        patch.object(sys, "argv", ["trend_scan", "--task-id", "0"]),
                        patch.object(scan, "load_params", return_value={key: invalid}),
                        patch.object(scan, "fetch_json") as fetch,
                        redirect_stdout(out),
                    ):
                        self.assertEqual(scan.main(), 1)
                    self.assertIn(key, json.loads(out.getvalue())["error"])
                    fetch.assert_not_called()

    def test_filter_schema_and_output_roles(self):
        meta = json.loads((SCRIPTS / "trend_scan.json").read_text())
        for key, options in self.OPTIONS.items():
            prop = meta["paramsSchema"]["properties"][key]
            self.assertEqual(prop["enum"], ["any", *options])
            self.assertEqual(prop["default"], "any")
            self.assertEqual(prop["enumNames"][0], "不限")
            self.assertEqual(prop["enumNamesEn"][0], "Any")
            self.assertEqual(prop["type"], "string")
            self.assertTrue(prop["title"])
            self.assertTrue(prop["titleEn"])
            for names in ("enumNames", "enumNamesEn"):
                self.assertEqual(len(prop[names]), len(prop["enum"]))
        fields = {f["path"]: f for f in meta["outputs"]}
        self.assertEqual(fields["filtered_count"]["role"], "threshold")
        self.assertEqual(fields["filtered_count"]["type"], "integer")
        self.assertEqual(fields["filter_summary"]["role"], "meta")
        self.assertEqual(fields["filter_summary"]["type"], "string")


class DataAndContractTests(unittest.TestCase):
    def test_triple_picks_limit_does_not_truncate_counts(self):
        closes = [50 + i for i in range(80)] + [130 - i / 10 for i in range(20)] + [135]
        data = bars(closes)
        data[-1]["open"] = 134
        p = scan.validate_params(
            {
                "pool_type": "list",
                "pool_codes": "000933,300750",
                "limit": 1,
                "filter_medium": "up",
                "filter_recent": "strong",
                "filter_pattern": "first_redk",
            }
        )
        with (
            patch.object(scan, "fetch_json", return_value={"items": []}),
            patch.object(scan, "load_bars", return_value=data),
        ):
            result = scan.scan(
                p, datetime(2025, 4, 11, 16, tzinfo=ZoneInfo("Asia/Shanghai"))
            )
        self.assertEqual(result["combo_triple"], 2)
        self.assertEqual(result["filtered_count"], 2)
        self.assertTrue(result["filter_summary"].endswith(" → 共 2 只"))
        self.assertEqual(len(result["picks"]), 1)
        pick = result["picks"][0]
        self.assertEqual(pick["first_seen"], data[-1]["date"])
        self.assertEqual(pick["code"], "000933.SZ")
        self.assertTrue(pick["name"])
        self.assertIn("pat_first_redk", pick["label_summary"])
        self.assertTrue(pick["events"])

    def test_normalization_sort_and_compact_dates(self):
        data = bars([100] * 2)
        data[0]["trade_date"] = "20250101"
        normalized = scan.normalize_bars(
            data[::-1], "000933.SZ", date(2025, 1, 1), date(2025, 1, 2)
        )
        self.assertEqual([r["date"] for r in normalized], ["2025-01-01", "2025-01-02"])

    def test_bad_bars_rejected_not_deleted(self):
        for change in (
            {"vol": None},
            {"close": math.nan},
            {"high": 90},
            {"vol": -1},
            {"ts_code": "600519.SH"},
        ):
            with (
                self.subTest(change=change),
                self.assertRaises((ValueError, TypeError)),
            ):
                scan.normalize_bars(
                    [{**bars([100])[0], **change}],
                    "000933.SZ",
                    date(2025, 1, 1),
                    date(2025, 1, 2),
                )
        with self.assertRaises(ValueError):
            scan.normalize_bars(
                bars([100]) * 2, "000933.SZ", date(2025, 1, 1), date(2025, 1, 2)
            )

    def test_cache_read_and_missing_range_without_write(self):
        data = bars([100] * 3)
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "000933.SZ.json.gz"
            entry = {
                "version": 1,
                "ts_code": "000933.SZ",
                "endpoint": scan.DAILY,
                "adjustment": "none",
                "start": "2025-01-01",
                "end": "2025-01-02",
                "bars": data[:2],
            }
            with gzip.open(path, "wt") as handle:
                json.dump(entry, handle)
            before = path.read_bytes()
            with (
                patch.dict(os.environ, {"MYFUND_TREND_CACHE_DIR": folder}),
                patch.object(
                    scan, "fetch_json", return_value={"items": data[2:]}
                ) as fetch,
            ):
                result = scan.load_bars("000933.SZ", date(2025, 1, 1), date(2025, 1, 3))
            self.assertEqual(len(result), 3)
            self.assertEqual(fetch.call_args.args[1]["start_date"], "20250103")
            self.assertEqual(path.read_bytes(), before)

    def test_retry_twice_timeout_and_pacing(self):
        response = io.StringIO('{"items": []}')
        with (
            patch.object(
                scan, "urlopen", side_effect=[OSError("x"), OSError("y"), response]
            ) as request,
            patch.object(scan, "pace_request") as pace,
            patch.object(scan.time, "sleep"),
        ):
            self.assertEqual(scan.fetch_json("/test", {}), {"items": []})
        self.assertEqual(request.call_count, 3)
        self.assertEqual(pace.call_count, 3)
        self.assertEqual(request.call_args.kwargs["timeout"], 10)
        with (
            patch.object(scan, "NEXT_REQUEST", 10.15),
            patch.object(scan.time, "monotonic", return_value=10),
            patch.object(scan.time, "sleep") as sleep,
        ):
            scan.pace_request()
            self.assertAlmostEqual(sleep.call_args.args[0], 0.15)

    def test_error_envelope_is_not_empty_success(self):
        with (
            patch.object(
                scan,
                "urlopen",
                side_effect=lambda *a, **k: io.StringIO('{"error":"failed"}'),
            ),
            patch.object(scan, "pace_request"),
            patch.object(scan.time, "sleep"),
            self.assertRaises(RuntimeError),
        ):
            scan.fetch_json("/test", {})

    def run_mock_scan(self, params=None, daily=None, basic=None):
        p = scan.validate_params(
            {"pool_type": "list", "pool_codes": "000933,300750", **(params or {})}
        )
        with (
            patch.object(
                scan,
                "load_bars",
                side_effect=daily or [bars(list(range(100, 200))), bars([100] * 99)],
            ) as load,
            patch.object(scan, "fetch_json", side_effect=basic or [{"items": []}]),
        ):
            result = scan.scan(
                p, datetime(2025, 4, 11, 14, tzinfo=ZoneInfo("Asia/Shanghai"))
            )
        self.assertEqual(load.call_args.args[2], date(2025, 4, 10))
        return result

    def test_counts_coverage_and_contract(self):
        result = self.run_mock_scan()
        self.assertEqual(
            (
                result["pool_size"],
                result["eligible_size"],
                result["insufficient_count"],
            ),
            (2, 1, 1),
        )
        self.assertEqual(result["insufficient_pct"], 50)
        for group in (
            ("medium_up", "medium_down", "medium_flat"),
            ("recent_strong", "recent_weak", "recent_unclear"),
            ("phase_ongoing", "phase_new_turn"),
            ("vol_price_strong", "vol_price_weak", "vol_price_neutral"),
        ):
            self.assertEqual(sum(result[k] for k in group), 1)
        meta = json.loads((SCRIPTS / "trend_scan.json").read_text())
        self.assertEqual({f["path"] for f in meta["outputs"]}, set(result))
        self.assertEqual(len(meta["outputs"]), 32)
        self.assertTrue(meta["watchVisible"])
        for field in meta["outputs"]:
            self.assertTrue(field["label"])
            self.assertTrue(field["labelEn"])
            self.assertIn(field["role"], ("threshold", "meta", "state"))
            self.assertIn(field["type"], ("integer", "number", "string", "object"))
        self.assertEqual(
            next(f for f in meta["outputs"] if f["path"] == "picks")["type"], "object"
        )
        self.assertEqual(
            {k: v["default"] for k, v in meta["paramsSchema"]["properties"].items()},
            scan.DEFAULTS,
        )
        for prop in meta["paramsSchema"]["properties"].values():
            self.assertTrue(prop["descriptionEn"])
            self.assertTrue(prop["title"])
            self.assertLessEqual(len(prop["title"]), 8)
            self.assertTrue(prop["titleEn"])
            if "enum" in prop:
                for key in ("enumNames", "enumNamesEn"):
                    self.assertEqual(len(prop[key]), len(prop["enum"]))
                    self.assertTrue(all(isinstance(v, str) and v for v in prop[key]))
        pool = meta["paramsSchema"]["properties"]["pool_type"]
        self.assertEqual(
            pool["enum"],
            [
                "auto",
                "list",
                "top",
                "index",
                "industry",
                "leaders",
                "screen",
                "watchlist",
            ],
        )
        self.assertEqual(pool["enumNames"][-1], "自选池")
        self.assertEqual(pool["enumNamesEn"][-1], "Watchlist")

    def test_filters_fail_closed_and_equality_passes(self):
        result = self.run_mock_scan(
            {"min_market_cap_wan": 100},
            daily=[bars([100] * 100)] * 2,
            basic=[{"items": []}, {"items": [{"total_mv": 100}]}, {"items": []}],
        )
        self.assertEqual(result["eligible_size"], 1)
        self.assertEqual(result["insufficient_count"], 1)
        result = self.run_mock_scan(
            {"min_market_cap_wan": 100},
            daily=[bars([100] * 100)] * 2,
            basic=[
                {"items": []},
                {"items": [{"total_mv": 99}]},
                {"items": [{"total_mv": 100}]},
            ],
        )
        self.assertEqual(len(result["summary"]["filtered"]), 1)
        self.assertEqual(result["eligible_size"], 1)

    def test_listing_filter_boundary_and_missing(self):
        p = scan.validate_params(
            {
                "pool_type": "list",
                "pool_codes": "000933,300750,600519",
                "min_list_days": 100,
            }
        )
        basic = [
            {"ts_code": "000933.SZ", "list_date": "20250101"},
            {"ts_code": "300750.SZ", "list_date": "20250102"},
        ]
        with (
            patch.object(scan, "fetch_json", return_value={"items": basic}),
            patch.object(scan, "load_bars", return_value=bars([100] * 100)),
        ):
            r = scan.scan(
                p, datetime(2025, 4, 11, 16, tzinfo=ZoneInfo("Asia/Shanghai"))
            )
        self.assertEqual(r["eligible_size"], 1)
        self.assertEqual(r["insufficient_count"], 1)
        self.assertEqual(len(r["summary"]["filtered"]), 1)

    def test_main_single_line_json_success_and_invalid_params(self):
        for params, status in (({}, 0), ({"limit": 0}, 1)):
            out = io.StringIO()
            with (
                patch.object(sys, "argv", ["trend_scan", "--task-id", "0"]),
                patch.object(scan, "load_params", return_value=params),
                patch.object(scan, "scan", return_value={"pool_size": 20}),
                redirect_stdout(out),
            ):
                self.assertEqual(scan.main(), status)
            self.assertEqual(len(out.getvalue().splitlines()), 1)
            self.assertEqual(json.loads(out.getvalue())["ok"], status == 0)


if __name__ == "__main__":
    unittest.main()
