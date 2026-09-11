"""Offline CNH-proxy backfill: formula, skip rules, forward path unchanged."""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from scripts.metals_store import (
    CNH_PROXY_FLAG,
    FX_PAIR_CNH,
    FX_PAIR_CNY,
    import_cost,
    load_usdcnh_map,
    spread_cnh_patch,
    spread_rows,
)

CSV = """date,ask_close,bid_close,trade_date,ts_code
2024-09-02,7.12,7.11839,20240902,USDCNH.FXCM
2025-03-03,7.25,7.25056,20250303,USDCNH.FXCM
2026-01-05,6.98,6.97913,20260105,USDCNH.FXCM
"""


class CnhBackfillTests(unittest.TestCase):
    def test_load_usdcnh_map_uses_bid_close_and_trade_date(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "usdcnh.csv"
            path.write_text(CSV)
            rates = load_usdcnh_map(path)
        self.assertEqual(rates["2024-09-02"], 7.11839)
        self.assertEqual(rates["2026-01-05"], 6.97913)
        self.assertNotIn("2025-04-11", rates)

    def test_patch_matches_import_cost_and_labels_proxy(self):
        row = {
            "metal": "AG",
            "domestic_price": 7223.0,
            "foreign_usd_oz": 28.029,
            "usdcny": None,
            "cost": None,
            "profit": None,
            "profit_rate": None,
            "quality_flags": '["asynchronous_date_match", "missing_usdcny"]',
        }
        patch = spread_cnh_patch(row, 7.11839)
        expected = import_cost("AG", 28.029, 7.11839)
        self.assertAlmostEqual(patch["usdcny"], 7.11839)
        self.assertAlmostEqual(patch["cost"], expected)
        self.assertAlmostEqual(patch["profit"], 7223.0 - expected)
        self.assertAlmostEqual(
            patch["profit_rate"], (7223.0 - expected) / expected * 100
        )
        self.assertEqual(patch["fx_pair"], FX_PAIR_CNH)
        flags = json.loads(patch["quality_flags"])
        self.assertIn(CNH_PROXY_FLAG, flags)
        self.assertNotIn("missing_usdcny", flags)
        self.assertIn("asynchronous_date_match", flags)

    def test_patch_gold_formula(self):
        row = {
            "metal": "AU",
            "domestic_price": 800.0,
            "foreign_usd_oz": 2500.0,
            "usdcny": None,
            "cost": None,
            "profit": None,
            "profit_rate": None,
            "quality_flags": "[]",
        }
        patch = spread_cnh_patch(row, 7.1)
        expected = 2500.0 * 7.1 / 31.1034768 + 2
        self.assertAlmostEqual(patch["cost"], expected)

    def test_skip_existing_non_null_and_missing_legs(self):
        base = {
            "metal": "AG",
            "domestic_price": 7223.0,
            "foreign_usd_oz": 28.029,
            "usdcny": None,
            "cost": None,
            "profit": None,
            "profit_rate": None,
            "quality_flags": "[]",
        }
        self.assertIsNone(spread_cnh_patch({**base, "usdcny": 6.7}, 7.1))
        self.assertIsNone(spread_cnh_patch({**base, "cost": 1.0}, 7.1))
        self.assertIsNone(spread_cnh_patch({**base, "foreign_usd_oz": None}, 7.1))
        self.assertIsNone(spread_cnh_patch(base, None))

    def test_forward_spread_rows_still_null_without_tencent_cny(self):
        domestics = [
            {
                "trade_date": "2024-09-02",
                "metal": "AG",
                "close": 7223,
                "ts_code": "AG.SHF",
            }
        ]
        foreigns = {("2024-09-02", "AG"): {"bid_close": 28.029}}
        row = spread_rows(domestics, foreigns, {})[0]
        self.assertIsNone(row["usdcny"])
        self.assertIsNone(row["cost"])
        self.assertEqual(row["fx_pair"], FX_PAIR_CNY)
        self.assertIn("missing_usdcny", json.loads(row["quality_flags"]))


if __name__ == "__main__":
    unittest.main(verbosity=2)
