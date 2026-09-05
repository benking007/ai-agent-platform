"""Snapshot fallback behavior after XTick collection retirement."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import fetch_snapshot


class FetchSnapshotRetirementTests(unittest.TestCase):
    def test_intraday_returns_unavailable_without_http(self):
        with patch.object(fetch_snapshot, "_http_get") as http_get:
            payload = fetch_snapshot.fetch_kline_payload(
                symbol="00700.HK", market="hk", period="5m"
            )

        http_get.assert_not_called()
        self.assertFalse(payload["available"])
        self.assertTrue(payload["degraded"])
        self.assertEqual(payload["reason"], "intraday_kline_source_unavailable")
        self.assertEqual(payload["data_as_of"], "2026-09-04")

    def test_daily_uses_local_market_daily_kline(self):
        local = {
            "available": True,
            "data_as_of": "2026-09-04",
            "rows": [{"trade_date": "2026-09-04", "close": 10.0}],
        }
        with patch.object(fetch_snapshot, "_http_get", return_value=local) as http_get:
            payload = fetch_snapshot.fetch_kline_payload(
                symbol="600519", market="a", period="1d"
            )

        self.assertEqual(http_get.call_count, 1)
        self.assertEqual(http_get.call_args.args[0], "/api/v1/xtick/kline-local")
        self.assertTrue(payload["available"])
        self.assertEqual(payload["source"], "market_daily_kline")
        self.assertEqual(payload["data_as_of"], "2026-09-04")

    def test_coarse_periods_are_classified_as_unadjusted_daily_compatibility(self):
        local = {
            "available": True,
            "data_as_of": "2026-09-04",
            "rows": [{"trade_date": "2026-09-04", "close": 10.0}],
        }
        for requested_period in ("1w", "1mon", "1q", "1y"):
            with self.subTest(period=requested_period):
                with patch.object(
                    fetch_snapshot, "_http_get", return_value=local
                ) as http_get:
                    payload = fetch_snapshot.fetch_kline_payload(
                        symbol="600519", market="a", period=requested_period, fq=2
                    )

                self.assertEqual(http_get.call_args.args[1]["period"], "1d")
                self.assertEqual(http_get.call_args.args[1]["fq"], 1)
                self.assertEqual(payload["requested_period"], requested_period)
                self.assertEqual(payload["actual_period"], "1d")
                self.assertFalse(payload["period_fulfilled"])
                self.assertEqual(payload["requested_fq"], 2)
                self.assertFalse(payload["fq_applied"])
                self.assertIn("without aggregation", payload["note"])


if __name__ == "__main__":
    unittest.main()
