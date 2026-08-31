# -*- coding: utf-8 -*-
"""refresh_market_cap：场内 ETF share-size 取数 / 场外跳过。"""
from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

_db = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
_db.close()
_prev_db_path = os.environ.get("DB_PATH")
os.environ["DB_PATH"] = _db.name
os.environ["MYFUND_AGIM_ENABLED"] = "0"


def setUpModule():
    os.environ["DB_PATH"] = _db.name
    os.environ["MYFUND_AGIM_ENABLED"] = "0"


def tearDownModule():
    if _prev_db_path is None:
        os.environ.pop("DB_PATH", None)
    else:
        os.environ["DB_PATH"] = _prev_db_path


import refresh_market_cap as rmc  # noqa: E402


class ExtractSizeTests(unittest.TestCase):
    def test_picks_latest_trade_date(self):
        payload = {
            "items": [
                {"trade_date": "20260827", "total_size": 100.0},
                {"trade_date": "20260828", "total_size": 200.5},
                {"trade_date": "20260826", "total_size": 50.0},
            ]
        }
        self.assertEqual(rmc._extract_total_size(payload), 200.5)

    def test_empty_payload(self):
        self.assertIsNone(rmc._extract_total_size({}))
        self.assertIsNone(rmc._extract_total_size({"items": []}))


class EtfMvTests(unittest.TestCase):
    def test_otc_skipped(self):
        self.assertTrue(rmc.is_otc_fund("005827.OF"))
        self.assertIsNone(rmc.fetch_etf_mv(MagicMock(), "005827.OF", None))

    def test_share_size_to_yuan(self):
        client = MagicMock()

        def fake_fetch(_client, path, params):
            self.assertEqual(path, "/api/v1/tushare/etf/share-size")
            self.assertEqual(params["ts_code"], "588200.SH")
            return {
                "items": [
                    {"trade_date": "20260828", "total_size": 4964006.8021},
                ]
            }

        with patch.object(rmc, "_fetch", side_effect=fake_fetch):
            with patch.object(rmc, "_tushare_wait"):
                cap = rmc.fetch_etf_mv(client, "588200", "XSHG")
        self.assertAlmostEqual(cap, 4964006.8021 * 10000.0)


if __name__ == "__main__":
    unittest.main()
