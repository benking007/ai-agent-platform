"""L5 默认 HTTP 前缀为 /api/v1/findata；旧 tushare 前缀仍可解析。"""

from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

_db_fd, _db_path = tempfile.mkstemp(suffix=".db")
os.close(_db_fd)
os.environ["DB_PATH"] = _db_path
os.environ.setdefault("MYFUND_AGIM_ENABLED", "0")
os.environ.setdefault("MYFUND_SCHEDULER_ENABLED", "0")

from app.findata_http import (
    FINDATA_API_PREFIX,
    TUSHARE_API_PREFIX,
    branded_path_aliases,
    is_branded_fin_path,
    is_raw_fin_path,
    lookup_branded,
    public_brand_path,
    rewrite_branded_text,
    rewrite_path_map,
)
from app.fin_data_catalog import endpoint_record, load_catalog
from app.fin_data_param_contract import P_GET_PATH, _business_rules_for
from app.tasksdk import api as tasksdk_api
from app.tasksdk.fin_data_client import FinDataClient


class FindataHttpPrefixTests(unittest.TestCase):
    def test_public_brand_rewrites_tushare_only(self):
        self.assertEqual(
            public_brand_path("/api/v1/tushare/stock/quote/daily"),
            "/api/v1/findata/stock/quote/daily",
        )
        self.assertEqual(
            public_brand_path("/api/v1/findata/stock/quote/daily"),
            "/api/v1/findata/stock/quote/daily",
        )
        self.assertEqual(
            public_brand_path("/api/v1/tushare_finance/stock-daily"),
            "/api/v1/tushare_finance/stock-daily",
        )
        self.assertEqual(
            public_brand_path("/api/v1/realtime/quotes"),
            "/api/v1/realtime/quotes",
        )

    def test_aliases_and_raw_detection(self):
        findata = "/api/v1/findata/raw/p_get"
        tushare = "/api/v1/tushare/raw/p_get"
        self.assertEqual(branded_path_aliases(findata), (tushare, findata))
        self.assertEqual(branded_path_aliases(tushare), (tushare, findata))
        self.assertTrue(is_branded_fin_path(findata))
        self.assertTrue(is_branded_fin_path(tushare))
        self.assertTrue(is_raw_fin_path(findata))
        self.assertTrue(is_raw_fin_path(tushare))
        self.assertFalse(is_branded_fin_path("/api/v1/tushare_finance/x"))
        self.assertIn(
            "/api/v1/findata/factor/list",
            rewrite_branded_text("see GET /api/v1/tushare/factor/list"),
        )
        self.assertIn(
            "tushare_finance",
            rewrite_branded_text("/api/v1/tushare_finance/stock-daily"),
        )
        self.assertEqual(
            rewrite_path_map({tushare: 1, findata: 2}),
            {findata: 1},
        )
        self.assertEqual(lookup_branded({findata: "ok"}, tushare), "ok")

    def test_catalog_default_paths_use_findata_prefix(self):
        catalog = load_catalog(force=True)
        branded = [
            path
            for path in catalog["paths"]
            if is_branded_fin_path(path)
        ]
        self.assertTrue(branded)
        self.assertTrue(all(path.startswith(FINDATA_API_PREFIX + "/") for path in branded))
        self.assertFalse(
            any(path.startswith(TUSHARE_API_PREFIX + "/") for path in catalog["paths"])
        )
        daily = "/api/v1/findata/stock/quote/daily"
        self.assertIn(daily, catalog["paths"])
        self.assertIsNotNone(endpoint_record(daily))
        self.assertIsNotNone(endpoint_record("/api/v1/tushare/stock/quote/daily"))

    def test_param_contract_accepts_tushare_alias(self):
        self.assertEqual(P_GET_PATH, "/api/v1/findata/raw/p_get")
        findata = _business_rules_for("/api/v1/findata/factor/value")
        alias = _business_rules_for("/api/v1/tushare/factor/value")
        self.assertEqual(findata.get("any_of"), ["ts_code", "factor_name"])
        self.assertEqual(alias, findata)

    def test_tasksdk_kline_a_share_uses_open_daily(self):
        calls: list[str] = []

        def fake_get(self, path, params=None, *, source=None):
            calls.append(path)
            return {"items": []}

        with (
            patch.object(FinDataClient, "get", fake_get),
            patch("app.a_share_open.fetch_daily_rows", return_value=[]) as opened,
        ):
            tasksdk_api.kline("600519", market="A", days=5)

        self.assertEqual(calls, [])
        self.assertEqual(opened.call_args.args[0], "600519")
        self.assertNotIn("ts_code", opened.call_args.kwargs)


if __name__ == "__main__":
    unittest.main()
