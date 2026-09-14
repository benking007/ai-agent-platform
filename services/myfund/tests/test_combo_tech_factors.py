"""Combination technical factors: constructed-series math + insight wiring."""

from __future__ import annotations

import math
import os
import statistics
import sys
import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

_db_fd, _db_path = tempfile.mkstemp(suffix=".db")
os.close(_db_fd)
os.environ["DB_PATH"] = _db_path
os.environ.setdefault("MYFUND_AGIM_ENABLED", "0")
os.environ.setdefault("MYFUND_SCHEDULER_ENABLED", "0")

from app.combo_tech_factors import (
    COMBO_TECH_FACTOR_KEYS,
    FINDATA_PCT_COMBO_KEYS,
    compute_bb_width,
    compute_bb_width_expand,
    compute_combo_tech_values,
    compute_dist_to_252d_extreme,
    compute_ma_align,
    compute_ma_tightness,
    compute_macd_golden_cross_days,
    compute_price_mom_div,
    compute_price_vol_div,
    compute_vol_compress_21_252,
    extract_pro_bars,
)
from app.factor_catalog import (
    COMBO_TECH_FACTOR_COUNT,
    factor_lookup,
    factor_supports_pct,
    is_combo_tech_factor,
    is_local_overlay_factor,
    load_factor_catalog,
    resolve_factor_requests,
)
from fastapi import HTTPException

from app.factor_insight import build_factor_insight, interpret_signal


def _iso(day_index: int, start: date = date(2024, 1, 2)) -> str:
    return (start + timedelta(days=day_index)).strftime("%Y%m%d")


def _price_rows(
    closes: list[float],
    *,
    highs: list[float] | None = None,
    lows: list[float] | None = None,
    raw_closes: list[float] | None = None,
    raw_highs: list[float] | None = None,
    raw_lows: list[float] | None = None,
    skip_indexes: set[int] | None = None,
    extra: dict[int, dict] | None = None,
) -> list[dict]:
    rows: list[dict] = []
    skipped = skip_indexes or set()
    for index, close in enumerate(closes):
        if index in skipped:
            continue
        row = {
            "trade_date": _iso(index),
            "close_qfq": close,
            "high_qfq": (highs[index] if highs is not None else close + 1.0),
            "low_qfq": (lows[index] if lows is not None else max(close - 1.0, 0.01)),
        }
        if raw_closes is not None:
            row["close"] = raw_closes[index]
        if raw_highs is not None:
            row["high"] = raw_highs[index]
        if raw_lows is not None:
            row["low"] = raw_lows[index]
        if extra and index in extra:
            row.update(extra[index])
        rows.append(row)
    return rows


class ComboMathTests(unittest.TestCase):
    def test_ma_bull_align_on_strictly_rising_prices(self):
        closes = [100.0 + index for index in range(80)]
        values = compute_ma_align(extract_pro_bars(_price_rows(closes)), bullish=True)
        self.assertGreaterEqual(len(values), 20)
        self.assertEqual(values[-1][1], 1.0)
        self.assertTrue(all(item[1] in {0.0, 1.0} for item in values))

    def test_ma_bear_align_on_strictly_falling_prices(self):
        closes = [200.0 - index for index in range(80)]
        values = compute_ma_align(extract_pro_bars(_price_rows(closes)), bullish=False)
        self.assertGreaterEqual(len(values), 20)
        self.assertEqual(values[-1][1], 1.0)
        bull = compute_ma_align(extract_pro_bars(_price_rows(closes)), bullish=True)
        self.assertEqual(bull[-1][1], 0.0)

    def test_ma_align_insufficient_history_is_missing_not_zero(self):
        closes = [100.0 + index for index in range(10)]
        values = compute_ma_align(extract_pro_bars(_price_rows(closes)), bullish=True)
        self.assertEqual(values, [])

    def test_ma_align_uses_supplied_pro_ma_fields(self):
        rows = [
            {
                "trade_date": "20260101",
                "close_qfq": 10,
                "ma_qfq_5": 10,
                "ma_qfq_10": 9,
                "ma_qfq_20": 8,
                "ma_qfq_60": 7,
            },
            {
                "trade_date": "20260102",
                "close_qfq": 11,
                "ma_qfq_5": 11,
                "ma_qfq_10": 10,
                "ma_qfq_20": 9,
                "ma_qfq_60": 8,
            },
        ]
        values = compute_ma_align(extract_pro_bars(rows), bullish=True)
        self.assertEqual(values, [("20260102", 1.0)])

    def test_macd_golden_and_death_cross_days(self):
        rows = []
        for index in range(1, 6):
            rows.append(
                {
                    "trade_date": f"202601{index:02d}",
                    "macd_dif_qfq": -1.0,
                    "macd_dea_qfq": 0.0,
                }
            )
        for index in range(6, 9):
            rows.append(
                {
                    "trade_date": f"202601{index:02d}",
                    "macd_dif_qfq": 1.0,
                    "macd_dea_qfq": 0.0,
                }
            )
        for index in range(9, 12):
            rows.append(
                {
                    "trade_date": f"202601{index:02d}",
                    "macd_dif_qfq": -1.0,
                    "macd_dea_qfq": 0.0,
                }
            )
        values = dict(compute_macd_golden_cross_days(extract_pro_bars(rows)))
        self.assertNotIn("20260105", values)
        self.assertEqual(values["20260106"], 1.0)
        self.assertEqual(values["20260108"], 3.0)
        self.assertEqual(values["20260109"], -1.0)
        self.assertEqual(values["20260111"], -3.0)

    def test_macd_no_cross_is_missing_not_zero(self):
        rows = [
            {
                "trade_date": "20260101",
                "macd_dif_qfq": 2.0,
                "macd_dea_qfq": 1.0,
            },
            {
                "trade_date": "20260102",
                "macd_dif_qfq": 3.0,
                "macd_dea_qfq": 1.0,
            },
        ]
        self.assertEqual(
            compute_macd_golden_cross_days(extract_pro_bars(rows)), []
        )

    def test_bb_width_formula_and_opening_direction(self):
        rows = [
            {
                "trade_date": "20260101",
                "boll_upper_qfq": 12.0,
                "boll_mid_qfq": 10.0,
                "boll_lower_qfq": 8.0,
            },
            {
                "trade_date": "20260102",
                "boll_upper_qfq": 14.0,
                "boll_mid_qfq": 10.0,
                "boll_lower_qfq": 6.0,
            },
            {
                "trade_date": "20260103",
                "boll_upper_qfq": 11.0,
                "boll_mid_qfq": 10.0,
                "boll_lower_qfq": 9.0,
            },
        ]
        bars = extract_pro_bars(rows)
        widths = dict(compute_bb_width(bars))
        expands = dict(compute_bb_width_expand(bars))
        self.assertAlmostEqual(widths["20260101"], 0.4)
        self.assertAlmostEqual(widths["20260102"], 0.8)
        self.assertAlmostEqual(widths["20260103"], 0.2)
        self.assertGreater(expands["20260102"], 0.0)
        self.assertLess(expands["20260103"], 0.0)

    def test_bb_width_zero_mid_is_missing(self):
        rows = [
            {
                "trade_date": "20260101",
                "boll_upper_qfq": 1.0,
                "boll_mid_qfq": 0.0,
                "boll_lower_qfq": -1.0,
            }
        ]
        self.assertEqual(compute_bb_width(extract_pro_bars(rows)), [])

    def test_dist_to_252d_high_and_low_formula(self):
        highs = [10.0] * 251 + [20.0]
        lows = [8.0] * 251 + [4.0]
        closes = [15.0] * 252
        bars = extract_pro_bars(_price_rows(closes, highs=highs, lows=lows))
        high_dist = compute_dist_to_252d_extreme(bars, to_high=True)
        low_dist = compute_dist_to_252d_extreme(bars, to_high=False)
        self.assertEqual(len(high_dist), 1)
        self.assertAlmostEqual(high_dist[0][1], (20.0 - 15.0) / 20.0)
        self.assertAlmostEqual(low_dist[0][1], (15.0 - 4.0) / 4.0)

    def test_dist_to_high_does_not_substitute_close_for_missing_high(self):
        rows = [
            {
                "trade_date": _iso(index),
                "close_qfq": 10.0 + index,
                "low_qfq": 9.0,
            }
            for index in range(260)
        ]
        self.assertEqual(
            compute_dist_to_252d_extreme(extract_pro_bars(rows), to_high=True),
            [],
        )

    def test_dist_insufficient_bars_is_missing(self):
        closes = [10.0] * 100
        self.assertEqual(
            compute_dist_to_252d_extreme(
                extract_pro_bars(_price_rows(closes)), to_high=True
            ),
            [],
        )

    def test_vol_compress_contraction_and_expansion(self):
        quiet = [100.0]
        for _ in range(240):
            quiet.append(quiet[-1] * 1.0001)
        burst = list(quiet)
        for index in range(21):
            burst.append(burst[-1] * (1.08 if index % 2 == 0 else 0.93))
        expand = compute_vol_compress_21_252(extract_pro_bars(_price_rows(burst)))
        self.assertTrue(expand)
        self.assertGreater(expand[-1][1], 1.0)

        noisy = [100.0]
        for index in range(240):
            noisy.append(noisy[-1] * (1.06 if index % 2 == 0 else 0.95))
        for _ in range(21):
            noisy.append(noisy[-1] * 1.0001)
        contract = compute_vol_compress_21_252(extract_pro_bars(_price_rows(noisy)))
        self.assertTrue(contract)
        self.assertLess(contract[-1][1], 1.0)

    def test_vol_compress_zero_long_std_is_missing(self):
        closes = [100.0] * 260
        self.assertEqual(
            compute_vol_compress_21_252(extract_pro_bars(_price_rows(closes))),
            [],
        )

    def test_ma_tightness_range_over_mean(self):
        rows = [
            {
                "trade_date": "20260101",
                "close_qfq": 10,
                "ma_qfq_5": 12.0,
                "ma_qfq_10": 10.0,
                "ma_qfq_20": 9.0,
                "ma_qfq_60": 8.0,
            }
        ]
        values = compute_ma_tightness(extract_pro_bars(rows))
        self.assertEqual(len(values), 1)
        self.assertAlmostEqual(values[0][1], (12.0 - 8.0) / 9.75)

    def test_ma_tightness_zero_mean_is_missing(self):
        rows = [
            {
                "trade_date": "20260101",
                "close_qfq": 1,
                "ma_qfq_5": 1.0,
                "ma_qfq_10": -1.0,
                "ma_qfq_20": 1.0,
                "ma_qfq_60": -1.0,
            }
        ]
        self.assertEqual(compute_ma_tightness(extract_pro_bars(rows)), [])

    def test_halt_days_are_not_forward_filled(self):
        closes = [100.0 + index for index in range(80)]
        skip = {20, 21, 22}
        halted = extract_pro_bars(_price_rows(closes, skip_indexes=skip))
        full = extract_pro_bars(_price_rows(closes))
        halted_dates = {bar["trade_date"] for bar in halted}
        self.assertTrue({_iso(item) for item in skip}.isdisjoint(halted_dates))
        self.assertEqual(len(halted), len(full) - 3)
        values = compute_ma_align(halted, bullish=True)
        self.assertTrue(values)
        self.assertNotIn(_iso(21), {item[0] for item in values})

    def test_adjustment_uses_qfq_not_raw_close(self):
        qfq = [100.0 + index * 0.1 for index in range(260)]
        raw = list(qfq)
        raw[-1] = qfq[-1] / 10.0
        raw_highs = [value + 1.0 for value in raw]
        raw_lows = [max(value - 1.0, 0.01) for value in raw]
        highs = [value + 1.0 for value in qfq]
        lows = [value - 1.0 for value in qfq]
        bars = extract_pro_bars(
            _price_rows(
                qfq,
                highs=highs,
                lows=lows,
                raw_closes=raw,
                raw_highs=raw_highs,
                raw_lows=raw_lows,
            )
        )
        self.assertAlmostEqual(bars[-1]["close"], qfq[-1])
        self.assertNotAlmostEqual(bars[-1]["close"], raw[-1])
        dist = compute_dist_to_252d_extreme(bars, to_high=True)
        self.assertTrue(dist)
        window_high = max(highs[-252:])
        expected = (window_high - qfq[-1]) / window_high
        self.assertAlmostEqual(dist[-1][1], expected)
        raw_only = [
            {
                "trade_date": _iso(index),
                "close": raw[index],
                "high": raw_highs[index],
                "low": raw_lows[index],
            }
            for index in range(260)
        ]
        polluted = compute_dist_to_252d_extreme(
            extract_pro_bars(raw_only), to_high=True
        )
        self.assertTrue(polluted)
        self.assertNotAlmostEqual(polluted[-1][1], expected)

    def test_price_mom_div_bottom_and_top(self):
        rows = []
        for index in range(19):
            rows.append(
                {
                    "trade_date": _iso(index),
                    "close_qfq": 100.0 - index,
                    "rsi_qfq_12": 40.0 - index,
                    "macd_qfq": -index * 0.1,
                }
            )
        rows.append(
            {
                "trade_date": _iso(19),
                "close_qfq": 70.0,
                "rsi_qfq_12": 55.0,
                "macd_qfq": 0.5,
            }
        )
        values = dict(compute_price_mom_div(extract_pro_bars(rows)))
        self.assertGreater(values[_iso(19)], 0.0)

        top = []
        for index in range(19):
            top.append(
                {
                    "trade_date": _iso(index),
                    "close_qfq": 100.0 + index,
                    "rsi_qfq_12": 50.0 + index,
                    "macd_qfq": index * 0.1,
                }
            )
        top.append(
            {
                "trade_date": _iso(19),
                "close_qfq": 130.0,
                "rsi_qfq_12": 40.0,
                "macd_qfq": -0.4,
            }
        )
        top_values = dict(compute_price_mom_div(extract_pro_bars(top)))
        self.assertLess(top_values[_iso(19)], 0.0)

    def test_price_mom_div_insufficient_or_missing_osc_is_gap(self):
        short = [
            {
                "trade_date": _iso(index),
                "close_qfq": 10.0 + index,
                "rsi_qfq_12": 50.0,
            }
            for index in range(10)
        ]
        self.assertEqual(compute_price_mom_div(extract_pro_bars(short)), [])
        no_osc = [
            {"trade_date": _iso(index), "close_qfq": 10.0 + index}
            for index in range(25)
        ]
        self.assertEqual(compute_price_mom_div(extract_pro_bars(no_osc)), [])

    def test_price_vol_div_uses_volume_and_skips_halt(self):
        rows = []
        for index in range(19):
            rows.append(
                {
                    "trade_date": _iso(index),
                    "close_qfq": 20.0 + index,
                    "vol": 1000.0 + index,
                    "obv_qfq": 100.0 + index,
                    "vr_qfq": 80.0 + index,
                }
            )
        rows.append(
            {
                "trade_date": _iso(19),
                "close_qfq": 50.0,
                "vol": 100.0,
                "obv_qfq": 90.0,
                "vr_qfq": 70.0,
            }
        )
        halted = {
            "trade_date": _iso(20),
            "close_qfq": 51.0,
            "vol": 0.0,
            "obv_qfq": 90.0,
            "vr_qfq": 70.0,
        }
        values = dict(compute_price_vol_div(extract_pro_bars(rows)))
        self.assertLess(values[_iso(19)], 0.0)
        with_halt = compute_price_vol_div(extract_pro_bars(rows + [halted]))
        self.assertNotIn(_iso(20), {item[0] for item in with_halt})

    def test_dispatch_covers_all_combo_keys(self):
        closes = [100.0 + math.sin(index / 3.0) + index * 0.05 for index in range(280)]
        payload = {"items": _price_rows(closes)}
        payload["items"][100]["macd_dif_qfq"] = -1.0
        payload["items"][100]["macd_dea_qfq"] = 0.0
        payload["items"][101]["macd_dif_qfq"] = 1.0
        payload["items"][101]["macd_dea_qfq"] = 0.0
        for index, row in enumerate(payload["items"]):
            row["rsi_qfq_12"] = 45.0 + math.sin(index / 4.0) * 10.0
            row["macd_qfq"] = math.sin(index / 5.0)
            row["vol"] = 1000.0 + index * 3.0
            row["obv_qfq"] = 200.0 + index
            row["vr_qfq"] = 80.0 + math.sin(index / 6.0) * 5.0
        for key in COMBO_TECH_FACTOR_KEYS:
            if key == "macd_golden_cross_days":
                rows = [
                    {
                        "trade_date": "20260101",
                        "macd_dif_qfq": -1.0,
                        "macd_dea_qfq": 0.0,
                    },
                    {
                        "trade_date": "20260102",
                        "macd_dif_qfq": 1.0,
                        "macd_dea_qfq": 0.0,
                    },
                ]
                values = compute_combo_tech_values(key, {"items": rows})
            else:
                values = compute_combo_tech_values(key, payload)
            self.assertTrue(values, msg=key)
            self.assertIsNotNone(values[-1][1], msg=key)


class ComboInsightTests(unittest.IsolatedAsyncioTestCase):
    async def test_insight_window_combo_uses_fin_data_percentile(self):
        factor_pro_calls = 0
        expected = {
            "dist_to_252d_high": 0.167513,
            "dist_to_252d_low": 0.107862,
            "vol_compress_21_252": 0.932467,
            "price_mom_div": 0.0,
            "price_vol_div": 0.0,
            "macd_golden_cross_days": -21.0,
        }

        async def fetch(path, params):
            nonlocal factor_pro_calls
            if path.endswith("/quote/factor-pro"):
                factor_pro_calls += 1
                raise AssertionError("fin-data hit must not fall back to factor-pro")
            if path != "/api/v1/tushare/factor/value":
                raise AssertionError((path, params))
            factor = params["factor_name"]
            self.assertIn(factor, expected)
            row = {
                "factor_name": factor,
                "ts_code": "600519.SH",
                "trade_date": "20260911",
                "factor_value": expected[factor],
            }
            if params.get("with_pct"):
                row["pct_rank"] = 0.55
            return {
                "as_of": "20260911",
                "count": 3000 if params.get("with_pct") else 1,
                "items": [row],
            }

        result = await build_factor_insight(
            "600519.SH",
            list(expected),
            fetcher=fetch,
            trade_date="20260911",
        )
        self.assertEqual(factor_pro_calls, 0)
        self.assertEqual(result["gaps"], [])
        by_key = {item["factor_key"]: item for item in result["insights"]}
        for key, value in expected.items():
            self.assertEqual(by_key[key]["current"], value, msg=key)
            self.assertEqual(by_key[key]["source"], "tushare", msg=key)
            self.assertFalse(by_key[key]["degraded"], msg=key)
            self.assertEqual(by_key[key]["pct_rank_market"], 0.55, msg=key)
            self.assertNotIn(
                "不支持横截面分位",
                str(by_key[key].get("pct_rank_market_note") or ""),
            )
        self.assertEqual(by_key["macd_golden_cross_days"]["current"], -21.0)

    async def test_insight_resolves_preheated_date_once_for_window_pct(self):
        expected = {
            "dist_to_252d_high": (0.167513, 0.071192),
            "dist_to_252d_low": (0.107862, 0.42),
            "vol_compress_21_252": (0.932467, 0.55),
            "price_mom_div": (0.0, 0.33),
            "price_vol_div": (0.0, 0.28),
            "macd_golden_cross_days": (-21.0, 0.19),
        }
        calls: list[dict] = []

        async def fetch(path, params):
            self.assertEqual(path, "/api/v1/tushare/factor/value")
            calls.append(dict(params))
            factor = params["factor_name"]
            self.assertIn(factor, expected)
            value, pct = expected[factor]
            if (
                params.get("ts_code")
                and "trade_date" not in params
                and "start_date" not in params
            ):
                self.assertNotIn("with_pct", params)
                return {
                    "data_date": "20260911",
                    "requested_date": None,
                    "as_of": "20260911",
                    "count": 1,
                    "items": [
                        {
                            "factor_name": factor,
                            "ts_code": "600519.SH",
                            "trade_date": "20260911",
                            "factor_value": value,
                        }
                    ],
                }
            row = {
                "factor_name": factor,
                "ts_code": "600519.SH",
                "trade_date": "20260911",
                "factor_value": value,
            }
            if params.get("with_pct"):
                self.assertEqual(params.get("trade_date"), "20260911")
                row["pct_rank"] = pct
            return {
                "data_date": "20260911",
                "requested_date": params.get("trade_date") or params.get("end_date"),
                "as_of": "20260911",
                "count": 5495 if params.get("with_pct") else 1,
                "items": [row],
            }

        result = await build_factor_insight("600519.SH", list(expected), fetcher=fetch)
        probes = [
            params
            for params in calls
            if params.get("ts_code")
            and "trade_date" not in params
            and "start_date" not in params
        ]
        self.assertEqual(len(probes), 1)
        self.assertNotIn("with_pct", probes[0])
        self.assertTrue(
            all(params.get("with_pct") for params in calls if "with_pct" in params)
        )
        by_key = {item["factor_key"]: item for item in result["insights"]}
        for key, (value, pct) in expected.items():
            self.assertEqual(by_key[key]["current"], value, msg=key)
            self.assertEqual(by_key[key]["pct_rank_market"], pct, msg=key)
            self.assertEqual(by_key[key]["source"], "tushare", msg=key)
            self.assertFalse(by_key[key]["degraded"], msg=key)
            self.assertEqual(by_key[key]["data_date"], "20260911", msg=key)
            self.assertNotIn("市场分位 缺失", result["material_text"])
            self.assertIn(f"市场分位 {pct * 100:.0f}%", result["material_text"])

    async def test_insight_unresolved_cross_section_falls_back_without_invented_pct(
        self,
    ):
        closes = [120.0 + index * 0.4 for index in range(280)]
        rows = _price_rows(closes)
        probe_calls = 0

        async def fetch(path, params):
            nonlocal probe_calls
            if path == "/api/v1/tushare/factor/value":
                if (
                    params.get("ts_code")
                    and "trade_date" not in params
                    and "start_date" not in params
                ):
                    probe_calls += 1
                    return {"items": []}
                raise HTTPException(
                    status_code=503,
                    detail={
                        "error": "window_factor_unavailable",
                        "error_code": "window_factor_unavailable",
                        "message": "该交易日窗口因子未预热",
                        "upstream_status": 503,
                    },
                )
            if path.endswith("/quote/factor-pro"):
                return {"items": rows}
            raise AssertionError((path, params))

        result = await build_factor_insight(
            "600519.SH",
            ["dist_to_252d_high", "vol_compress_21_252"],
            fetcher=fetch,
        )
        self.assertEqual(probe_calls, 1)
        self.assertEqual(result["gaps"], [])
        by_key = {item["factor_key"]: item for item in result["insights"]}
        self.assertIsNotNone(by_key["dist_to_252d_high"]["current"])
        self.assertEqual(by_key["dist_to_252d_high"]["source"], "local")
        self.assertTrue(by_key["dist_to_252d_high"]["degraded"])
        self.assertIsNone(by_key["dist_to_252d_high"]["pct_rank_market"])
        self.assertIn(
            "本地兜底未计算横截面分位",
            by_key["dist_to_252d_high"]["pct_rank_market_note"],
        )
        self.assertIn("市场分位 缺失", result["material_text"])
        self.assertNotIn("市场分位 55%", result["material_text"])

    async def test_insight_sunk_combo_uses_fin_data_percentile(self):
        factor_pro_calls = 0

        async def fetch(path, params):
            nonlocal factor_pro_calls
            if path.endswith("/quote/factor-pro"):
                factor_pro_calls += 1
                raise AssertionError("fin-data hit must not fall back to factor-pro")
            if path != "/api/v1/tushare/factor/value":
                raise AssertionError((path, params))
            factor = params["factor_name"]
            self.assertIn(factor, FINDATA_PCT_COMBO_KEYS)
            row = {
                "factor_name": factor,
                "ts_code": "600519.SH",
                "trade_date": "20260904",
                "factor_value": 0.01861915367879618 if factor == "ma_tightness" else 1.0,
            }
            if params.get("with_pct"):
                row["pct_rank"] = 0.42 if factor == "ma_tightness" else 0.81
            return {
                "as_of": "20260904",
                "count": 3000 if params.get("with_pct") else 1,
                "items": [row],
            }

        result = await build_factor_insight(
            "600519.SH",
            ["ma_bull_align", "ma_tightness"],
            fetcher=fetch,
            trade_date="20260904",
        )
        self.assertEqual(factor_pro_calls, 0)
        self.assertEqual(result["gaps"], [])
        by_key = {item["factor_key"]: item for item in result["insights"]}
        self.assertEqual(by_key["ma_bull_align"]["current"], 1.0)
        self.assertEqual(by_key["ma_bull_align"]["source"], "tushare")
        self.assertFalse(by_key["ma_bull_align"]["degraded"])
        self.assertEqual(by_key["ma_bull_align"]["pct_rank_market"], 0.81)
        self.assertNotIn(
            "不支持横截面分位",
            str(by_key["ma_bull_align"].get("pct_rank_market_note") or ""),
        )
        self.assertEqual(by_key["ma_tightness"]["current"], 0.018619)
        self.assertEqual(by_key["ma_tightness"]["pct_rank_market"], 0.42)
        self.assertEqual(by_key["ma_bull_align"]["signal"], "多头排列")

    async def test_insight_daily_combo_keeps_percentile_after_date_resolve(self):
        expected = {
            "ma_bull_align": (1.0, 0.81),
            "ma_bear_align": (0.0, 0.22),
            "ma_tightness": (0.018619, 0.42),
            "bb_width": (0.05, 0.37),
        }
        probes = 0

        async def fetch(path, params):
            nonlocal probes
            self.assertEqual(path, "/api/v1/tushare/factor/value")
            factor = params["factor_name"]
            self.assertIn(factor, expected)
            value, pct = expected[factor]
            if (
                params.get("ts_code")
                and "trade_date" not in params
                and "start_date" not in params
            ):
                probes += 1
                return {
                    "data_date": "20260911",
                    "as_of": "20260911",
                    "items": [
                        {
                            "factor_name": factor,
                            "ts_code": "600519.SH",
                            "trade_date": "20260911",
                            "factor_value": value,
                        }
                    ],
                }
            row = {
                "factor_name": factor,
                "ts_code": "600519.SH",
                "trade_date": "20260911",
                "factor_value": value,
            }
            if params.get("with_pct"):
                self.assertEqual(params["trade_date"], "20260911")
                row["pct_rank"] = pct
            return {"data_date": "20260911", "count": 5183, "items": [row]}

        result = await build_factor_insight(
            "600519.SH",
            ["ma_bull_align", "ma_bear_align", "ma_tightness", "bb_width"],
            fetcher=fetch,
        )
        self.assertEqual(probes, 1)
        by_key = {item["factor_key"]: item for item in result["insights"]}
        for key, (value, pct) in expected.items():
            self.assertEqual(by_key[key]["current"], value, msg=key)
            self.assertEqual(by_key[key]["pct_rank_market"], pct, msg=key)
            self.assertFalse(by_key[key]["degraded"], msg=key)
            self.assertNotIn("市场分位 缺失", result["material_text"])

    async def test_insight_sunk_combo_falls_back_local_without_percentile(self):
        closes = [120.0 + index * 0.4 for index in range(280)]
        rows = _price_rows(closes)

        async def fetch(path, params):
            if path == "/api/v1/tushare/factor/value":
                raise TimeoutError("fin-data timeout")
            if path.endswith("/quote/factor-pro"):
                return {"items": rows}
            raise AssertionError((path, params))

        result = await build_factor_insight(
            "600519.SH",
            ["ma_bull_align", "bb_width"],
            fetcher=fetch,
            trade_date="20260904",
        )
        self.assertEqual(result["gaps"], [])
        by_key = {item["factor_key"]: item for item in result["insights"]}
        self.assertEqual(by_key["ma_bull_align"]["current"], 1.0)
        self.assertEqual(by_key["ma_bull_align"]["source"], "local")
        self.assertTrue(by_key["ma_bull_align"]["degraded"])
        self.assertIsNone(by_key["ma_bull_align"]["pct_rank_market"])
        self.assertIn(
            "本地兜底未计算横截面分位",
            by_key["ma_bull_align"]["pct_rank_market_note"],
        )
        self.assertNotIn("不支持横截面分位", by_key["ma_bull_align"]["pct_rank_market_note"])
        self.assertIsNotNone(by_key["bb_width"]["current"])
        self.assertTrue(by_key["bb_width"]["degraded"])

    async def test_insight_window_combo_falls_back_on_unavailable(self):
        closes = [120.0 + index * 0.4 for index in range(280)]
        rows = _price_rows(closes)
        rows[40]["macd_dif_qfq"] = -0.5
        rows[40]["macd_dea_qfq"] = 0.0
        for later in rows[41:]:
            later["macd_dif_qfq"] = 0.8
            later["macd_dea_qfq"] = 0.1

        async def fetch(path, params):
            if path == "/api/v1/tushare/factor/value":
                raise HTTPException(
                    status_code=503,
                    detail={
                        "error": "window_factor_unavailable",
                        "error_code": "window_factor_unavailable",
                        "message": "该交易日窗口因子未预热",
                        "upstream_status": 503,
                    },
                )
            if path.endswith("/quote/factor-pro"):
                return {"items": rows}
            raise AssertionError((path, params))

        result = await build_factor_insight(
            "600519.SH",
            ["dist_to_252d_high", "macd_golden_cross_days"],
            fetcher=fetch,
            trade_date="20260910",
        )
        self.assertEqual(result["gaps"], [])
        by_key = {item["factor_key"]: item for item in result["insights"]}
        self.assertIsNotNone(by_key["dist_to_252d_high"]["current"])
        self.assertEqual(by_key["dist_to_252d_high"]["source"], "local")
        self.assertTrue(by_key["dist_to_252d_high"]["degraded"])
        self.assertIsNone(by_key["dist_to_252d_high"]["pct_rank_market"])
        self.assertIn(
            "本地兜底未计算横截面分位",
            by_key["dist_to_252d_high"]["pct_rank_market_note"],
        )
        self.assertNotIn(
            "不支持横截面分位",
            by_key["dist_to_252d_high"]["pct_rank_market_note"],
        )
        self.assertIn(
            "window_factor_unavailable",
            by_key["dist_to_252d_high"]["fallback"]["reason"],
        )
        self.assertGreater(by_key["macd_golden_cross_days"]["current"], 0)
        self.assertTrue(by_key["macd_golden_cross_days"]["degraded"])
        self.assertIsNone(by_key["macd_golden_cross_days"]["pct_rank_market"])

    async def test_insight_gap_is_missing_not_zero(self):
        async def fetch(path, _params):
            if path == "/api/v1/tushare/factor/value":
                return {"items": []}
            if path.endswith("/quote/factor-pro"):
                return {
                    "items": [
                        {"trade_date": "20260901", "close_qfq": 10.0, "high_qfq": 11.0}
                    ]
                }
            raise AssertionError(path)

        result = await build_factor_insight(
            "600519.SH",
            ["dist_to_252d_high", "macd_golden_cross_days"],
            fetcher=fetch,
            trade_date="20260904",
        )
        for insight in result["insights"]:
            self.assertIsNone(insight["current"])
            self.assertNotEqual(insight["current"], 0)
            self.assertIn("DATA_GAP", insight["flags"])
            self.assertEqual(insight["source"], "unavailable")
            self.assertEqual(insight["readiness"], "unavailable")

    async def test_combo_shares_factor_pro_fetch_with_return_std(self):
        closes = [100.0 + index * 0.2 + (index % 5) * 0.05 for index in range(280)]
        calls = 0

        async def fetch(path, _params):
            nonlocal calls
            if path == "/api/v1/tushare/factor/value":
                raise RuntimeError("factor service unavailable")
            if path.endswith("/quote/factor-pro"):
                calls += 1
                return {"items": _price_rows(closes)}
            raise AssertionError(path)

        result = await build_factor_insight(
            "600519.SH",
            ["return_std_21d", "vol_compress_21_252"],
            fetcher=fetch,
            trade_date="20260904",
        )
        self.assertEqual(calls, 1)
        by_key = {item["factor_key"]: item for item in result["insights"]}
        self.assertIsNotNone(by_key["return_std_21d"]["current"])
        self.assertIsNotNone(by_key["vol_compress_21_252"]["current"])
        long_std = statistics.stdev(
            [
                closes[index] / closes[index - 1] - 1
                for index in range(len(closes) - 252, len(closes))
            ]
        )
        short_std = statistics.stdev(
            [
                closes[index] / closes[index - 1] - 1
                for index in range(len(closes) - 21, len(closes))
            ]
        )
        self.assertAlmostEqual(
            by_key["vol_compress_21_252"]["current"],
            round(short_std / long_std, 6),
        )


class ComboCatalogTests(unittest.TestCase):
    def test_catalog_entries_resolve_and_mark_percentile_by_sink(self):
        items = load_factor_catalog()
        combo = [item for item in items if is_combo_tech_factor(item)]
        self.assertEqual(len(combo), COMBO_TECH_FACTOR_COUNT)
        self.assertEqual(
            {item["factor_key"] for item in combo}, set(COMBO_TECH_FACTOR_KEYS)
        )
        resolved = resolve_factor_requests(sorted(COMBO_TECH_FACTOR_KEYS)[:6])
        self.assertEqual(len(resolved), 6)
        sunk = [item for item in combo if item["factor_key"] in FINDATA_PCT_COMBO_KEYS]
        leftover = [
            item for item in combo if item["factor_key"] not in FINDATA_PCT_COMBO_KEYS
        ]
        self.assertEqual({item["factor_key"] for item in sunk}, set(FINDATA_PCT_COMBO_KEYS))
        self.assertEqual(len(leftover), COMBO_TECH_FACTOR_COUNT - len(FINDATA_PCT_COMBO_KEYS))
        for item in combo:
            self.assertTrue(item["enabled"])
            self.assertEqual(item["tier"], "P1")
            looked = factor_lookup(item["display_name"])
            self.assertEqual(looked["factor_key"], item["factor_key"])
        for item in sunk:
            self.assertTrue(item.get("pct_supported"))
            self.assertTrue(factor_supports_pct(item))
            self.assertFalse(is_local_overlay_factor(item))
            self.assertEqual(item["source"], "local")
            self.assertIn("由 fin-data 计算提供（本地兼底）", item["as_of_note"])
            self.assertIn("由 fin-data 计算提供（本地兼底）", item["local_fallback"]["note"])
            self.assertIn("支持横截面分位", item["as_of_note"])
            self.assertNotIn("不支持横截面分位", item["local_fallback"]["note"])
        for item in leftover:
            self.assertFalse(item.get("pct_supported"))
            self.assertTrue(is_local_overlay_factor(item))
            self.assertIn("不支持横截面分位", item["local_fallback"]["note"])

    def test_interpret_signal_does_not_treat_zero_align_as_gap(self):
        signal, _conclusion = interpret_signal(
            "ma_bull_align", 0.0, None, source="local"
        )
        self.assertEqual(signal, "未形成多头排列")
        self.assertNotIn("数据缺口", signal)
        gap, _ = interpret_signal("ma_bull_align", None, None, source="local")
        self.assertEqual(gap, "数据缺口")
        self.assertEqual(
            interpret_signal("macd_golden_cross_days", 4.0, None, source="local")[0],
            "金叉后延续",
        )
        self.assertEqual(
            interpret_signal("vol_compress_21_252", 0.4, None, source="local")[0],
            "波动收缩",
        )
        self.assertEqual(
            interpret_signal("price_mom_div", 0.6, None, source="local")[0],
            "价动量底背离",
        )
        self.assertEqual(
            interpret_signal("price_mom_div", 0.0, None, source="local")[0],
            "价动量无背离",
        )
        self.assertEqual(
            interpret_signal("price_vol_div", -0.4, None, source="local")[0],
            "量价顶背离",
        )


if __name__ == "__main__":
    unittest.main()
