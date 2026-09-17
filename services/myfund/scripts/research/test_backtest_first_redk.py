"""Deterministic boundary checks; no service or database access."""

import unittest
from datetime import date, timedelta
from unittest.mock import patch
from urllib.error import URLError

import backtest_first_redk as bt


def fixture():
    # Falling closes, red candles only at indices 21, 22 and 24.
    bars = [
        {
            "date": (date(2026, 5, 1) + timedelta(days=i * 2)).isoformat(),
            "open": 101.0 - i,
            "close": 100.0 - i,
        }
        for i in range(40)
    ]
    for i in (21, 22, 24):
        bars[i]["open"] = bars[i]["close"] - 1
    stock = {"ts_code": "000001.SZ", "name": "测试"}
    benchmark = {bar["date"]: 1000.0 + i * 3 for i, bar in enumerate(bars)}
    return stock, bars, benchmark


class BacktestTest(unittest.TestCase):
    def test_first_condition_and_exact_dates(self):
        stock, bars, benchmark = fixture()
        samples, _ = bt.evaluate(
            stock, bars, benchmark, bars[21]["date"], bars[24]["date"]
        )
        self.assertEqual(
            [s["signal_date"] for s in samples], [bars[21]["date"], bars[24]["date"]]
        )
        self.assertAlmostEqual(samples[0]["ret5"], 74 / 79 - 1)
        self.assertAlmostEqual(samples[0]["ret10"], 69 / 79 - 1)
        self.assertAlmostEqual(samples[0]["bench5"], 1078 / 1063 - 1)
        self.assertAlmostEqual(samples[0]["excess5"], 74 / 79 - 1078 / 1063)

    def test_no_lookahead_and_pending_not_zero(self):
        stock, bars, benchmark = fixture()
        full, _ = bt.evaluate(
            stock, bars, benchmark, bars[21]["date"], bars[24]["date"]
        )
        partial, counts = bt.evaluate(
            stock, bars[:30], benchmark, bars[21]["date"], bars[24]["date"]
        )
        self.assertEqual(
            [s["signal_date"] for s in full], [s["signal_date"] for s in partial]
        )
        self.assertEqual(counts["pending10"], 2)
        self.assertIsNone(partial[0]["ret10"])
        self.assertEqual(bt.summarize(partial, 10), [0, None, None, None, None, None])
        self.assertEqual(bt.summarize(partial, 5)[0], 2)

    def test_threshold_count_strict_inequality_and_doji(self):
        # Previous 20 mean=10; precisely five of previous ten are below it.
        closes = [10.0] * 10 + [9.0] * 5 + [11.0] * 5
        bars = [{"open": close + 1, "close": close} for close in closes]
        bars.append({"open": 10.0, "close": 11.0})
        self.assertTrue(bt.combined_condition(bars, 20))
        bars[10]["close"] = bars[15]["close"] = 10.0
        self.assertFalse(bt.combined_condition(bars, 20))
        bars[10]["close"], bars[15]["close"] = 9.0, 11.0
        bars[20]["open"] = 11.0
        self.assertFalse(bt.combined_condition(bars, 20))

    def test_previous_day_requires_full_history(self):
        stock, bars, benchmark = fixture()
        bars[20]["open"] = bars[20]["close"] - 1
        samples, counts = bt.evaluate(
            stock, bars, benchmark, bars[20]["date"], bars[21]["date"]
        )
        self.assertEqual(samples, [])
        self.assertEqual(counts["insufficient_signal_days"], 1)

    def test_missing_benchmark_is_not_forward_filled(self):
        stock, bars, benchmark = fixture()
        del benchmark[bars[26]["date"]]
        samples, counts = bt.evaluate(
            stock, bars, benchmark, bars[21]["date"], bars[21]["date"]
        )
        self.assertIsNone(samples[0]["ret5"])
        self.assertIsNotNone(samples[0]["ret10"])
        self.assertEqual(counts["missing_benchmark5"], 1)

    def test_universe_includes_all_boards(self):
        codes = [
            "600000.SH",
            "000001.SZ",
            "300001.SZ",
            "688001.SH",
            "920001.BJ",
            "200001.SZ",
        ]
        stocks = [
            {"ts_code": code, "name": "正常", "list_date": "20260101"} for code in codes
        ]
        stocks += [
            {"ts_code": "600001.SH", "name": "*ST测试", "list_date": "20000101"},
            {"ts_code": "600002.SH", "name": "新股", "list_date": "20260102"},
        ]
        eligible, excluded = bt.eligible_stocks(stocks)
        self.assertEqual({s["ts_code"] for s in eligible}, set(codes[:5]))
        self.assertEqual(sum(excluded.values()), 3)

    def test_retry_exactly_twice(self):
        with (
            patch.object(bt, "urlopen", side_effect=URLError("offline")) as request,
            patch.object(bt.time, "sleep"),
            self.assertRaises(RuntimeError),
        ):
            bt.get_items("/test")
        self.assertEqual(request.call_count, 3)
        for call in request.call_args_list:
            self.assertEqual(call.kwargs["timeout"], 10)
            self.assertEqual(call.args[0].get_method(), "GET")

    def test_pacing_leaves_quota_headroom(self):
        with (
            patch.object(bt, "NEXT_REQUEST", 100.0),
            patch.object(bt.time, "monotonic", side_effect=[99.9, 100.0]),
            patch.object(bt.time, "sleep") as sleep,
        ):
            bt.pace_request()
            self.assertAlmostEqual(sleep.call_args.args[0], 0.1)
            self.assertAlmostEqual(bt.NEXT_REQUEST, 100.15)

    def test_zero_is_not_a_win(self):
        samples = [{"ret5": 0.0, "excess5": 0.0}, {"ret5": 0.02, "excess5": -0.01}]
        stats = bt.summarize(samples, 5)
        self.assertEqual(stats[0], 2)
        self.assertEqual(stats[3], 0.5)
        self.assertEqual(stats[5], 0.0)


if __name__ == "__main__":
    unittest.main()
