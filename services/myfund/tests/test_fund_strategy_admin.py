"""Admin fund strategy policy API, persistence, and cache behavior."""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.auth import get_current_user
from myfund_legacy.fund_strategy_admin import router
from app.fund_strategy_policy import (
    DEFAULT_POLICY_PATH,
    POLICY_PATH_ENV,
    clear_fund_strategy_policy_cache,
    get_fund_strategy_policy,
)


class FundStrategyAdminTests(unittest.TestCase):
    def setUp(self):
        self.temporary_dir = tempfile.TemporaryDirectory()
        self.override_path = Path(self.temporary_dir.name) / "policy.json"
        self.previous_policy_path = os.environ.get(POLICY_PATH_ENV)
        os.environ[POLICY_PATH_ENV] = str(self.override_path)
        clear_fund_strategy_policy_cache()

        self.app = FastAPI()
        self.app.include_router(router)
        self.client = TestClient(self.app)

    def tearDown(self):
        self.client.close()
        self.app.dependency_overrides.clear()
        if self.previous_policy_path is None:
            os.environ.pop(POLICY_PATH_ENV, None)
        else:
            os.environ[POLICY_PATH_ENV] = self.previous_policy_path
        clear_fund_strategy_policy_cache()
        self.temporary_dir.cleanup()

    def _use_role(self, role: str) -> None:
        self.app.dependency_overrides[get_current_user] = lambda: {
            "id": 1,
            "role": role,
        }

    def test_get_requires_admin_and_returns_policy_metadata(self):
        unauthenticated = self.client.get("/api/admin/fund-strategy-policy")
        self.assertEqual(unauthenticated.status_code, 401)

        self._use_role("user")
        forbidden = self.client.get("/api/admin/fund-strategy-policy")
        self.assertEqual(forbidden.status_code, 403)

        self._use_role("admin")
        response = self.client.get("/api/admin/fund-strategy-policy")
        self.assertEqual(response.status_code, 200, response.text)
        document = response.json()
        self.assertEqual(document["policy"]["schema_version"], 1)
        self.assertEqual(
            set(document["meta"]),
            {"source_path", "is_override", "loaded_at", "schema_version"},
        )
        self.assertEqual(document["meta"]["source_path"], str(DEFAULT_POLICY_PATH))
        self.assertFalse(document["meta"]["is_override"])
        self.assertEqual(document["meta"]["schema_version"], 1)

    def test_put_merges_nested_defaults_and_writes_complete_override(self):
        self._use_role("admin")
        response = self.client.put(
            "/api/admin/fund-strategy-policy",
            json={
                "schema_version": 1,
                "policy_version": "admin-partial.v1",
                "fund_strategy_policy": {"strategies": {"enhanced": {"theta": 0.42}}},
            },
        )
        self.assertEqual(response.status_code, 200, response.text)
        document = response.json()
        policy = document["policy"]
        self.assertEqual(
            policy["fund_strategy_policy"]["strategies"]["enhanced"]["theta"],
            0.42,
        )
        self.assertEqual(
            policy["fund_strategy_policy"]["strategies"]["passive"]["confidence"],
            0.85,
        )
        self.assertEqual(document["meta"]["source_path"], str(self.override_path))
        self.assertTrue(document["meta"]["is_override"])

        persisted = json.loads(self.override_path.read_text(encoding="utf-8"))
        self.assertEqual(persisted, policy)
        self.assertIn("nav_source_policy", persisted)

    def test_put_rejects_invalid_policy_without_writing(self):
        self._use_role("admin")
        response = self.client.put(
            "/api/admin/fund-strategy-policy",
            json={"schema_version": 1, "unknown_section": {}},
        )
        self.assertEqual(response.status_code, 422, response.text)
        self.assertIn("unknown fund strategy policy fields", response.json()["detail"])
        self.assertFalse(self.override_path.exists())

    def test_put_invalidates_cached_default_and_refreshes_reader(self):
        before = get_fund_strategy_policy()
        self.assertNotEqual(before["policy_version"], "cache-refresh.v1")

        self._use_role("admin")
        response = self.client.put(
            "/api/admin/fund-strategy-policy",
            json={
                "schema_version": 1,
                "policy_version": "cache-refresh.v1",
                "classification_rules": {"thresholds": {"equity_stock_min_pct": 23.0}},
            },
        )
        self.assertEqual(response.status_code, 200, response.text)

        refreshed = get_fund_strategy_policy()
        self.assertEqual(refreshed["policy_version"], "cache-refresh.v1")
        self.assertEqual(
            refreshed["classification_rules"]["thresholds"]["equity_stock_min_pct"],
            23.0,
        )


if __name__ == "__main__":
    unittest.main()
