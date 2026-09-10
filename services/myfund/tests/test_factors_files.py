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

from app.db import get_conn, init_db
from app.factor_catalog import (
    P0_FACTOR_COUNT,
    load_factor_catalog,
    validate_upstream_factor_keys,
)
from app.main import app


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
        self.assertEqual(len(pro_tech), 36)
        self.assertEqual(len(event_items), 24)
        self.assertEqual(len(items), P0_FACTOR_COUNT + 29 + 36 + 24)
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
            len([item for item in items if item["source"] == "tushare"]), 35
        )
        self.assertEqual(len([item for item in items if item["source"] == "local"]), 6)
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

        upstream_path = (
            REPO_ROOT
            / "services"
            / "fin_data"
            / "factors"
            / "tushare_factor_catalog.json"
        )
        upstream_items = json.loads(upstream_path.read_text(encoding="utf-8"))
        # The response is treated as a dynamic fin-data payload: no total count is fixed.
        mocked_response = {"count": len(upstream_items), "items": upstream_items}
        self.assertFalse(validate_upstream_factor_keys(mocked_response["items"]))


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
        self.assertEqual(response.json()["count"], P0_FACTOR_COUNT + 29 + 36 + 24)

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
        self.assertEqual(local.json()["count"], P0_FACTOR_COUNT + 6)

        detail = self.client.get("/api/admin/factors/pegh5", headers=self.admin_headers)
        self.assertEqual(detail.status_code, 200, detail.text)
        self.assertEqual(detail.json()["display_name"], "#PEG5Y因子")
        self.assertIn("禁止混比", detail.json()["local_fallback"]["note"])

    def test_admin_guard_and_missing_key(self):
        denied = self.client.get("/api/admin/factors", headers=self.user_headers)
        self.assertEqual(denied.status_code, 403)
        missing = self.client.get(
            "/api/admin/factors/not-real", headers=self.admin_headers
        )
        self.assertEqual(missing.status_code, 404)


if __name__ == "__main__":
    unittest.main()
