"""Callable factor seed and administrator API contract tests."""

from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = ROOT.parents[1]
sys.path.insert(0, str(ROOT))

_db_fd, _db_path = tempfile.mkstemp(suffix=".db")
os.close(_db_fd)
_previous = {
    key: os.environ.get(key)
    for key in ("DB_PATH", "MYFUND_SCHEDULER_ENABLED", "MYFUND_AGIM_ENABLED")
}
os.environ["DB_PATH"] = _db_path
os.environ["MYFUND_SCHEDULER_ENABLED"] = "0"
os.environ["MYFUND_AGIM_ENABLED"] = "0"

from fastapi.testclient import TestClient

from app.combo_tech_factors import FINDATA_PCT_COMBO_KEYS
from app.db import get_conn, init_db
from app.factor_catalog import (
    CATALOG_SOURCES,
    COMBO_TECH_FACTOR_COUNT,
    MARKET_AGG_FACTOR_COUNT,
    P0_FACTOR_COUNT,
    USAGE_PLAIN_PATH,
    diff_factor_catalogs,
    factor_file_fingerprint,
    factor_supports_pct,
    file_content_sha256,
    is_combo_tech_factor,
    is_local_overlay_factor,
    is_market_agg_factor,
    load_factor_catalog,
    load_fin_data_factor_catalogs,
    validate_upstream_factor_keys,
)
from myfund_legacy.factors_files import _load_usage_plain
from myfund_legacy.main import app


def tearDownModule():
    for key, value in _previous.items():
        if value is None:
            os.environ.pop(key, None)
        else:
            os.environ[key] = value


class FactorCatalogTests(unittest.TestCase):
    def test_p0_seed_is_complete_and_matches_dynamic_fin_data_catalog(self):
        items = load_factor_catalog()
        pro_tech = [item for item in items if item["source"] == "pro"]
        event_items = [item for item in items if item["source"] == "event"]
        gold_items = [item for item in items if item["source"] == "gold"]
        silver_items = [item for item in items if item["source"] == "silver"]
        self.assertEqual(len(pro_tech), 36)
        self.assertEqual(len(event_items), 24)
        self.assertEqual(len(gold_items), 6)
        self.assertEqual(len(silver_items), 1)
        self.assertEqual(
            len(items),
            P0_FACTOR_COUNT
            + 29
            + 36
            + 24
            + 6
            + 1
            + COMBO_TECH_FACTOR_COUNT
            + MARKET_AGG_FACTOR_COUNT,
        )
        combo_items = [item for item in items if is_combo_tech_factor(item)]
        market_items = [item for item in items if is_market_agg_factor(item)]
        self.assertEqual(len(combo_items), COMBO_TECH_FACTOR_COUNT)
        self.assertEqual(len(market_items), MARKET_AGG_FACTOR_COUNT)
        self.assertTrue(all(item["tier"] == "P1" for item in combo_items))
        self.assertTrue(
            all(item["local_fallback"]["calc_type"] == "combo" for item in combo_items)
        )
        self.assertTrue(all(item.get("scope") == "market" for item in market_items))
        self.assertTrue(all(item.get("source") == "market" for item in market_items))
        self.assertTrue(
            all(not is_local_overlay_factor(item) for item in market_items)
        )
        self.assertTrue(
            all(
                item["local_fallback"]["calc_type"] == "market_agg"
                for item in market_items
            )
        )
        self.assertTrue(
            all("非主路径" in item["local_fallback"]["note"] for item in market_items)
        )
        self.assertEqual(
            len([item for item in items if item["tier"] == "P0"]), P0_FACTOR_COUNT
        )
        self.assertTrue(all(item["enabled"] for item in items))
        self.assertTrue(all(item["local_fallback"]["note"] for item in items))
        self.assertTrue(
            all(
                1 <= len(item["intent_keywords"]) <= 6
                and all(keyword.strip() for keyword in item["intent_keywords"])
                for item in items
            )
        )
        self.assertEqual(
            {item["factor_key"] for item in items if item["tier"] == "P0"},
            {
                "earnings_to_price",
                "pegh5",
                "peg_252d",
                "yoy_net_profit",
                "return_63d",
                "return_252d",
                "rsrs",
                "rsi",
                "return_std_21d",
                "beta_250d_000300",
                "sharpe_60d",
                "avg_turnover_21d",
            },
        )
        self.assertEqual(
            len([item for item in items if item["source"] == "tushare"]),
            35 + COMBO_TECH_FACTOR_COUNT - len(FINDATA_PCT_COMBO_KEYS),
        )
        self.assertEqual(
            len([item for item in items if item["source"] == "market"]),
            MARKET_AGG_FACTOR_COUNT,
        )
        self.assertEqual(
            len([item for item in items if item["source"] == "local"]),
            6 + len(FINDATA_PCT_COMBO_KEYS),
        )
        pct_items = [item for item in items if factor_supports_pct(item)]
        self.assertEqual(
            {item["factor_key"] for item in pct_items}, set(FINDATA_PCT_COMBO_KEYS)
        )
        self.assertTrue(all(item.get("pct_supported") is True for item in pct_items))
        self.assertFalse(any(is_local_overlay_factor(item) for item in pct_items))
        leftover_combo = [
            item
            for item in items
            if is_combo_tech_factor(item)
            and item["factor_key"] not in FINDATA_PCT_COMBO_KEYS
        ]
        self.assertTrue(all(is_local_overlay_factor(item) for item in leftover_combo))
        self.assertTrue(
            all(item.get("pct_supported") in (None, False) for item in leftover_combo)
        )
        self.assertEqual(
            {item["factor_key"] for item in gold_items},
            {
                "gold_etf_entry",
                "gold_smart_money",
                "gold_crowding",
                "gold_anchoring",
                "gold_sge_premium",
                "gold_gsr",
            },
        )
        self.assertTrue(all(item["category"] == "黄金" for item in gold_items))
        self.assertTrue(all(item["factor_type"] == "Commodity" for item in gold_items))
        self.assertEqual(
            {item["factor_key"] for item in silver_items},
            {"silver_etf_flow"},
        )
        self.assertTrue(all(item["category"] == "白银" for item in silver_items))
        self.assertTrue(
            all(item["factor_type"] == "Commodity" for item in silver_items)
        )
        self.assertTrue(all(item["factor_type"] == "Technical" for item in pro_tech))
        self.assertTrue(
            all(str(item["factor_key"]).startswith("pro_") for item in pro_tech)
        )
        self.assertTrue(
            all(
                str(item["factor_key"]).startswith(("evt_", "act_", "flow_", "heat_"))
                for item in event_items
            )
        )
        self.assertEqual(
            {item["factor_type"] for item in event_items},
            {"Event", "Holder", "Flow", "Heat"},
        )

        factors_dir = REPO_ROOT / "services" / "fin_data" / "factors"
        upstream_by_source = load_fin_data_factor_catalogs(factors_dir)
        self.assertEqual(set(upstream_by_source), set(CATALOG_SOURCES))
        merged_upstream = [
            item
            for source_items in upstream_by_source.values()
            for item in source_items
        ]
        # The response is treated as a dynamic fin-data payload: no total count is fixed.
        mocked_response = {"count": len(merged_upstream), "items": merged_upstream}
        self.assertFalse(
            validate_upstream_factor_keys(
                mocked_response["items"], sources=CATALOG_SOURCES
            )
        )
        report = diff_factor_catalogs(
            catalog=items, upstream_by_source=upstream_by_source, factors_dir=factors_dir
        )
        self.assertEqual(report["severity"], "ok")
        self.assertFalse(report["blocking"])
        self.assertFalse(report["missing_enabled"])
        self.assertFalse(report["enabled_mismatches"])
        for source in CATALOG_SOURCES:
            self.assertIn(source, report["by_source"])
            self.assertGreater(report["by_source"][source]["fin_data_count"], 0)
        market_report = report["by_source"]["market"]
        self.assertEqual(market_report["catalog_count"], MARKET_AGG_FACTOR_COUNT)
        self.assertEqual(market_report["fin_data_count"], MARKET_AGG_FACTOR_COUNT)
        self.assertEqual(market_report["catalog_only"], [])
        self.assertFalse(report["source_mismatches"])
        catalog_fp = factor_file_fingerprint(
            ROOT.parent / "invstbot" / "data" / "factors" / "factor_catalog.json"
        )
        usage_fp = factor_file_fingerprint(USAGE_PLAIN_PATH)
        self.assertEqual(catalog_fp["sha256"], file_content_sha256(catalog_fp["path"]))
        self.assertEqual(usage_fp["sha256"], file_content_sha256(usage_fp["path"]))
        self.assertEqual(
            report["fingerprints"]["catalog"]["sha256"], catalog_fp["sha256"]
        )
        self.assertEqual(
            report["fingerprints"]["usage_plain"]["sha256"], usage_fp["sha256"]
        )

    def test_all_sources_report_catalog_only_and_fin_data_only(self):
        catalog = [
            {
                "factor_key": "only_in_catalog",
                "source": "event",
                "enabled": True,
            },
            {
                "factor_key": "shared_local",
                "source": "local",
                "enabled": True,
            },
            {
                "factor_key": "disabled_missing",
                "source": "pro",
                "enabled": False,
            },
        ]
        upstream = {
            "tushare": [{"factor_name": "alpha101_1", "enabled": True}],
            "local": [{"factor_name": "shared_local", "enabled": False}],
            "pro": [{"factor_name": "pro_ma_5", "enabled": True}],
            "event": [{"factor_name": "evt_forecast_type", "enabled": True}],
        }
        missing = validate_upstream_factor_keys(
            [item for items in upstream.values() for item in items],
            catalog=catalog,
        )
        self.assertEqual(missing, ["only_in_catalog"])
        report = diff_factor_catalogs(catalog=catalog, upstream_by_source=upstream)
        self.assertEqual(report["severity"], "error")
        self.assertFalse(report["blocking"])
        self.assertEqual(
            report["missing_enabled"],
            [{"factor_key": "only_in_catalog", "source": "event"}],
        )
        self.assertEqual(
            report["enabled_mismatches"],
            [
                {
                    "factor_key": "shared_local",
                    "source": "local",
                    "catalog_enabled": True,
                    "fin_data_enabled": False,
                }
            ],
        )
        self.assertIn("pro_ma_5", report["by_source"]["pro"]["fin_data_only"])
        self.assertIn("disabled_missing", report["by_source"]["pro"]["catalog_only"])

    def test_usage_plain_corruption_is_observable_and_falls_back(self):
        with tempfile.TemporaryDirectory() as tmp:
            broken = Path(tmp) / "usage_plain.json"
            broken.write_text("{not-json", encoding="utf-8")
            with self.assertLogs("myfund_legacy.factors_files", level="WARNING") as captured:
                loaded = _load_usage_plain(broken)
            self.assertEqual(loaded, {})
            self.assertTrue(any("损坏" in line for line in captured.output))
            first = factor_file_fingerprint(broken)
            second = factor_file_fingerprint(broken)
            self.assertEqual(first["sha256"], second["sha256"])
            self.assertEqual(first["sha256"], file_content_sha256(broken))


class FactorsAdminApiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        init_db()
        cls.client = TestClient(app)
        admin = cls.client.post(
            "/api/auth/register",
            json={"username": "factors_admin", "password": "pass1234"},
        )
        user = cls.client.post(
            "/api/auth/register",
            json={"username": "factors_user", "password": "pass1234"},
        )
        cls.admin_headers = {"Authorization": f"Bearer {admin.json()['token']}"}
        cls.user_headers = {"Authorization": f"Bearer {user.json()['token']}"}
        with get_conn() as conn:
            conn.execute(
                "UPDATE user SET role = 'admin' WHERE username = ?",
                ("factors_admin",),
            )

    def test_admin_list_filters_and_detail(self):
        response = self.client.get("/api/admin/factors", headers=self.admin_headers)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(
            response.json()["count"],
            P0_FACTOR_COUNT
            + 29
            + 36
            + 24
            + 6
            + 1
            + COMBO_TECH_FACTOR_COUNT
            + MARKET_AGG_FACTOR_COUNT,
        )

        risk = self.client.get(
            "/api/admin/factors",
            params={"source": "tushare", "type": "Risk", "enabled": True},
            headers=self.admin_headers,
        )
        self.assertEqual(risk.status_code, 200, risk.text)
        self.assertGreater(risk.json()["count"], 0)
        self.assertTrue(
            all(item["factor_type"] == "Risk" for item in risk.json()["items"])
        )
        local = self.client.get(
            "/api/admin/factors",
            params={"source": "local"},
            headers=self.admin_headers,
        )
        self.assertEqual(local.status_code, 200, local.text)
        self.assertEqual(
            local.json()["count"],
            P0_FACTOR_COUNT + 6 + COMBO_TECH_FACTOR_COUNT,
        )
        market = self.client.get(
            "/api/admin/factors",
            params={"source": "market"},
            headers=self.admin_headers,
        )
        self.assertEqual(market.status_code, 200, market.text)
        self.assertEqual(market.json()["count"], MARKET_AGG_FACTOR_COUNT)
        self.assertTrue(
            all(
                str(item["factor_key"]).startswith("mkt_")
                and item["source"] == "market"
                for item in market.json()["items"]
            )
        )

        detail = self.client.get("/api/admin/factors/pegh5", headers=self.admin_headers)
        self.assertEqual(detail.status_code, 200, detail.text)
        self.assertEqual(detail.json()["display_name"], "#PEG5Y因子")
        self.assertTrue(detail.json().get("display_name_en"))
        self.assertTrue(detail.json().get("description_en"))
        self.assertTrue(detail.json().get("aliases_en"))
        listed = self.client.get("/api/admin/factors", headers=self.admin_headers)
        first = listed.json()["items"][0]
        self.assertIn("display_name_en", first)
        self.assertIn("description_en", first)
        self.assertIn("aliases_en", first)
        self.assertIn("禁止混比", detail.json()["local_fallback"]["note"])

        unknown = self.client.get(
            "/api/admin/factors",
            params={"not_a_real_filter": "x", "also_unknown": 1},
            headers=self.admin_headers,
        )
        self.assertEqual(unknown.status_code, 200, unknown.text)
        self.assertEqual(unknown.json()["count"], response.json()["count"])

        value = self.client.get(
            "/api/admin/factors",
            params={"category": "价值", "q": "EP"},
            headers=self.admin_headers,
        )
        self.assertEqual(value.status_code, 200, value.text)
        self.assertGreaterEqual(value.json()["count"], 1)
        self.assertEqual(value.json()["items"][0]["factor_key"], "earnings_to_price")
        self.assertTrue(all(item["category"] == "价值" for item in value.json()["items"]))

        paged = self.client.get(
            "/api/admin/factors",
            params={"category": "技术", "page": 2, "page_size": 10},
            headers=self.admin_headers,
        )
        self.assertEqual(paged.status_code, 200, paged.text)
        body = paged.json()
        self.assertEqual(body["page"], 2)
        self.assertEqual(body["page_size"], 10)
        self.assertEqual(body["total"], 43)
        self.assertEqual(len(body["items"]), 10)

    def test_admin_guard_and_missing_key(self):
        denied = self.client.get("/api/admin/factors", headers=self.user_headers)
        self.assertEqual(denied.status_code, 403)
        missing = self.client.get(
            "/api/admin/factors/not-real", headers=self.admin_headers
        )
        self.assertEqual(missing.status_code, 404)


if __name__ == "__main__":
    unittest.main()
