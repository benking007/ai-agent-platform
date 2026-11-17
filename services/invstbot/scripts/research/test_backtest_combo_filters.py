"""Boundary, lookahead, and persisted-cache checks; no upstream requests."""

import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path
from unittest.mock import patch

import backtest_combo_filters as combo
import backtest_first_redk as base


def bars_from(closes):
    return [
        {
            "date": (date(2026, 1, 1) + timedelta(days=i)).isoformat(),
            "open": close - 0.01,
            "close": close,
        }
        for i, close in enumerate(closes)
    ]


class ComboTest(unittest.TestCase):
    def test_exact_80_bar_history_and_inclusive_ma(self):
        bars = bars_from(list(range(1, 101)))
        self.assertEqual(combo.trend_values(bars, 78)["trend_history_ok"], 0)
        result = combo.trend_values(bars, 79)
        self.assertEqual(result["medium_up"], 1)
        self.assertEqual(result["recent_strong"], 1)
        self.assertEqual(result["ma5"], 78)
        self.assertEqual(result["ma20"], 70.5)
        self.assertEqual(result["ma60"], 50.5)
        self.assertEqual(result["ma60_lag20"], 30.5)
        self.assertAlmostEqual(result["past_ret5"], 80 / 75 - 1)

    def test_strict_equality_is_not_up_or_strong(self):
        result = combo.trend_values(bars_from([100.0] * 80), 79)
        self.assertEqual(result["trend_history_ok"], 1)
        self.assertEqual(result["medium_up"], 0)
        self.assertEqual(result["recent_strong"], 0)

    def test_no_future_prices_used_by_filters(self):
        bars = bars_from(list(range(1, 101)))
        full = combo.trend_values(bars, 79)
        self.assertEqual(full, combo.trend_values(bars[:80], 79))
        for bar in bars[80:]:
            bar["close"] = 1e9
        self.assertEqual(full, combo.trend_values(bars, 79))

    def test_a_and_outcomes_are_identical_to_phase_one(self):
        bars = bars_from([100 + i / 5 - (i % 13) for i in range(120)])
        for i, bar in enumerate(bars):
            bar["open"] = bar["close"] + (1 if i % 3 == 0 else -1)
        stock = {"ts_code": "000001.SZ", "name": "test"}
        benchmark = {b["date"]: 1000 + i for i, b in enumerate(bars)}
        args = (stock, bars, benchmark, bars[21]["date"], bars[-1]["date"])
        expected, _ = base.evaluate(*args)
        actual, _ = combo.evaluate(*args)
        self.assertGreater(len(actual), 0)
        self.assertEqual(expected, [{k: s[k] for k in base.FIELDS} for s in actual])
        self.assertTrue(
            all(s["group_C"] <= s["group_B"] <= s["group_A"] for s in actual)
        )
        self.assertTrue(any(s["ret10"] is None for s in actual))

    def test_cache_hit_zero_requests_and_extension_only(self):
        start, end = date(2026, 1, 2), date(2026, 1, 5)
        calls = []

        def fetch(endpoint, **params):
            calls.append((params["start_date"], params["end_date"]))
            left, right = map(base.parse_date, calls[-1])
            return [
                {
                    "ts_code": "000001.SZ",
                    "trade_date": (left + timedelta(days=i)).isoformat(),
                    "open": 10,
                    "close": 11,
                    "vol": 123,
                }
                for i in range((right - left).days + 1)
            ]

        combo.OUT.mkdir(exist_ok=True)
        with (
            tempfile.TemporaryDirectory(dir=combo.OUT) as temporary,
            patch.object(base, "get_items", fetch),
        ):
            cache = Path(temporary)
            bars, n = combo.cached_bars("000001.SZ", "/test", start, end, cache)
            self.assertEqual((len(bars), n), (4, 1))
            self.assertEqual(bars[0]["vol"], 123)
            self.assertEqual(
                combo.cached_bars("000001.SZ", "/test", start, end, cache), (bars, 0)
            )
            extended, n = combo.cached_bars(
                "000001.SZ", "/test", date(2026, 1, 1), date(2026, 1, 6), cache
            )
            self.assertEqual((len(extended), n), (6, 2))
            self.assertEqual(
                calls,
                [
                    ("20260102", "20260105"),
                    ("20260101", "20260101"),
                    ("20260106", "20260106"),
                ],
            )

    def test_disjoint_extension_must_not_claim_unfetched_gap(self):
        self.assertEqual(
            combo.missing_ranges(
                date(2026, 2, 1), date(2026, 2, 5), date(2026, 1, 1), date(2026, 1, 5)
            ),
            [(date(2026, 1, 6), date(2026, 2, 5))],
        )
        self.assertEqual(
            combo.missing_ranges(
                date(2025, 12, 1), date(2025, 12, 5), date(2026, 1, 1), date(2026, 1, 5)
            ),
            [(date(2025, 12, 1), date(2025, 12, 31))],
        )

    def test_failed_download_is_not_marked_cached(self):
        combo.OUT.mkdir(exist_ok=True)
        with (
            tempfile.TemporaryDirectory(dir=combo.OUT) as temporary,
            patch.object(base, "get_items", side_effect=RuntimeError("offline")),
        ):
            with self.assertRaises(RuntimeError):
                combo.cached_bars(
                    "000001.SZ",
                    "/test",
                    date(2026, 1, 1),
                    date(2026, 2, 1),
                    Path(temporary),
                )
            self.assertEqual(list(Path(temporary).iterdir()), [])


if __name__ == "__main__":
    unittest.main()
