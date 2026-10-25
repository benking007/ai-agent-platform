# -*- coding: utf-8 -*-
"""P2 样例审核 + P3 题库发版 / route_model_release。"""
from __future__ import annotations

import unittest
import uuid

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.auth import get_current_user
from app.db import get_conn, init_db
from app.mybot_decision import load_online_question_bank
from app.mybot_route_admin import router
from app.mybot_route_bank import (
    load_published_route_bank,
    propose_bank_from_accepted,
    publish_route_bank,
)
from app.mybot_route_calibrate import (
    MIN_CALIBRATION_SAMPLES,
    activate_route_model_release,
    calibrate_and_release,
    persist_route_model_release,
)
from app.mybot_route_correction import persist_route_example, review_route_example
from app.route_question_bank import BANK_VERSION, ROUTE_OPTIONS


def _unique(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:10]}"


class RouteExampleReviewTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        init_db()

    def test_accept_and_reject_transitions(self):
        text = f"审核样例 {_unique('ex')}"
        example_id = persist_route_example(
            text=text,
            gold_route="expert_research",
            source="user_correct",
        )
        self.assertIsNotNone(example_id)
        accepted = review_route_example(example_id, status="accepted")
        self.assertEqual(accepted["status"], "accepted")
        rejected = review_route_example(example_id, status="rejected")
        self.assertEqual(rejected["status"], "rejected")
        again = review_route_example(example_id, status="accepted")
        self.assertEqual(again["status"], "accepted")

    def test_used_in_train_cannot_be_rejected(self):
        text = f"训练占用 {_unique('train')}"
        example_id = persist_route_example(
            text=text,
            gold_route="local_chat",
            source="admin_label",
            status="accepted",
        )
        with get_conn() as conn:
            conn.execute(
                "UPDATE route_example SET status = 'used_in_train' WHERE id = ?",
                (int(example_id),),
            )
        with self.assertRaises(ValueError):
            review_route_example(example_id, status="rejected")


class RouteBankPublishTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        init_db()

    def test_publish_bumps_version_and_online_load_uses_it(self):
        before = load_online_question_bank()
        self.assertTrue(before["version"])
        samples = [
            ("茅台该出研报 A", "expert_research"),
            ("茅台该出研报 B", "expert_research"),
            ("本地闲聊 A", "local_chat"),
            ("本地闲聊 B", "local_chat"),
        ]
        for text, gold in samples:
            persist_route_example(
                text=f"{text} {_unique('bank')}",
                gold_route=gold,
                source="admin_label",
                status="accepted",
            )
        proposed = propose_bank_from_accepted(min_examples=2)
        self.assertEqual(proposed["status"], "draft")
        self.assertNotEqual(proposed["version"], before["version"])
        online_before_publish = load_online_question_bank()
        self.assertEqual(online_before_publish["version"], before["version"])
        published = publish_route_bank(proposed["version"])
        self.assertEqual(published["status"], "published")
        live = load_online_question_bank()
        self.assertEqual(live["version"], proposed["version"])
        self.assertEqual(load_published_route_bank()["version"], proposed["version"])
        route = next(item for item in live["questions"] if item["id"] == "route")
        research = next(opt for opt in route["options"] if opt["id"] == "expert_research")
        self.assertIn("已确认样例", research["criteria"])


class RouteModelReleaseTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        init_db()

    def test_min_sample_gate_and_force_persist(self):
        persist_route_example(
            text=f"校准样本 {_unique('cal')}",
            gold_route="local_lookup",
            source="admin_label",
            status="accepted",
        )
        gated = calibrate_and_release(min_samples=MIN_CALIBRATION_SAMPLES)
        self.assertFalse(gated["ok"])
        self.assertTrue(gated["gated"])
        self.assertIsNone(gated["release"])
        forced = calibrate_and_release(min_samples=MIN_CALIBRATION_SAMPLES, force=True)
        self.assertTrue(forced["ok"])
        self.assertTrue(forced["release"]["id"])
        self.assertEqual(forced["release"]["backend"], "keyword_stub")
        self.assertFalse(forced["release"]["active"])

    def test_activate_release_is_selectable(self):
        first = persist_route_model_release(
            bank_version=BANK_VERSION,
            backend="keyword_stub",
            metrics={"temperature": 1.0, "n_scored": 0},
        )
        second = persist_route_model_release(
            bank_version=BANK_VERSION,
            backend="temperature",
            metrics={"temperature": 1.5, "n_scored": 40, "gated": False},
        )
        activate_route_model_release(second["id"])
        from app.mybot_route_calibrate import load_active_route_model_release

        active = load_active_route_model_release()
        self.assertEqual(active["id"], second["id"])
        self.assertEqual(active["backend"], "temperature")
        self.assertAlmostEqual(active["metrics"]["temperature"], 1.5)
        activate_route_model_release(first["id"])
        active = load_active_route_model_release()
        self.assertEqual(active["id"], first["id"])


class RouteAdminApiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        init_db()

    def setUp(self):
        self.app = FastAPI()
        self.app.include_router(router)
        self.client = TestClient(self.app)

    def tearDown(self):
        self.client.close()
        self.app.dependency_overrides.clear()

    def _use_role(self, role: str) -> None:
        self.app.dependency_overrides[get_current_user] = lambda: {
            "id": 1,
            "role": role,
        }

    def test_endpoints_require_admin_and_review_flow(self):
        self.assertEqual(self.client.get("/api/admin/route-examples").status_code, 401)
        self._use_role("user")
        self.assertEqual(self.client.get("/api/admin/route-examples").status_code, 403)

        example_id = persist_route_example(
            text=f"API 审核 {_unique('api')}",
            gold_route="expert_factor",
            source="user_correct",
        )
        self._use_role("admin")
        listed = self.client.get(
            "/api/admin/route-examples", params={"status": "pending_review"}
        )
        self.assertEqual(listed.status_code, 200, listed.text)
        ids = {item["id"] for item in listed.json()["items"]}
        self.assertIn(example_id, ids)

        accepted = self.client.post(f"/api/admin/route-examples/{example_id}/accept")
        self.assertEqual(accepted.status_code, 200, accepted.text)
        self.assertEqual(accepted.json()["item"]["status"], "accepted")

        rejected = self.client.post(f"/api/admin/route-examples/{example_id}/reject")
        self.assertEqual(rejected.status_code, 200, rejected.text)
        self.assertEqual(rejected.json()["item"]["status"], "rejected")

        missing = self.client.post("/api/admin/route-examples/999999/accept")
        self.assertEqual(missing.status_code, 404)

        banks = self.client.get("/api/admin/route-bank")
        self.assertEqual(banks.status_code, 200, banks.text)
        versions = {item["version"] for item in banks.json()["items"]}
        self.assertIn(BANK_VERSION, versions)

        published = self.client.get("/api/admin/route-bank/published")
        self.assertEqual(published.status_code, 200, published.text)
        self.assertEqual(published.json()["bank"]["id"], "route_question_bank")

        for opt in ROUTE_OPTIONS[:2]:
            persist_route_example(
                text=f"提案 {opt} {_unique('prop')}",
                gold_route=opt,
                source="admin_label",
                status="accepted",
            )
            persist_route_example(
                text=f"提案2 {opt} {_unique('prop')}",
                gold_route=opt,
                source="admin_label",
                status="accepted",
            )
        proposed = self.client.post(
            "/api/admin/route-bank/propose", json={"min_examples": 2}
        )
        self.assertEqual(proposed.status_code, 200, proposed.text)
        version = proposed.json()["item"]["version"]
        self.assertEqual(proposed.json()["item"]["status"], "draft")
        live = self.client.post(f"/api/admin/route-bank/{version}/publish")
        self.assertEqual(live.status_code, 200, live.text)
        self.assertEqual(live.json()["item"]["status"], "published")

        calibrated = self.client.post(
            "/api/admin/route-releases/calibrate",
            json={"min_samples": 30, "force": True},
        )
        self.assertEqual(calibrated.status_code, 200, calibrated.text)
        self.assertTrue(calibrated.json()["ok"])
        release_id = calibrated.json()["release"]["id"]
        activated = self.client.post(f"/api/admin/route-releases/{release_id}/activate")
        self.assertEqual(activated.status_code, 200, activated.text)
        self.assertTrue(activated.json()["item"]["active"])

    def test_keyword_and_trigger_crud_requires_admin(self):
        self.assertEqual(self.client.get("/api/admin/route-keywords").status_code, 401)
        self._use_role("user")
        self.assertEqual(self.client.get("/api/admin/route-keywords").status_code, 403)
        self._use_role("admin")
        listed = self.client.get("/api/admin/route-keywords")
        self.assertEqual(listed.status_code, 200, listed.text)
        self.assertTrue(listed.json()["items"])
        created = self.client.post(
            "/api/admin/route-keywords",
            json={
                "group_name": "quote",
                "pattern": f"专属报价口令_{_unique('kw')}",
                "match_type": "contains",
                "destination": "local",
                "intent": "quote",
                "reason": "quote",
            },
        )
        self.assertEqual(created.status_code, 200, created.text)
        item_id = created.json()["item"]["id"]
        disabled = self.client.post(
            f"/api/admin/route-keywords/{item_id}/enabled",
            json={"enabled": False},
        )
        self.assertEqual(disabled.status_code, 200, disabled.text)
        self.assertFalse(disabled.json()["item"]["enabled"])
        blocked = self.client.post(
            "/api/admin/route-triggers",
            json={
                "group_name": "correction_research",
                "pattern": "这该麦放",
                "gold_route": "expert_research",
                "source": "user_correct",
            },
        )
        self.assertEqual(blocked.status_code, 422, blocked.text)
        saved = self.client.put(
            f"/api/admin/route-bank/{BANK_VERSION}",
            json={"bank": self.client.get("/api/admin/route-bank/published").json()["bank"]},
        )
        self.assertEqual(saved.status_code, 200, saved.text)


if __name__ == "__main__":
    unittest.main()
