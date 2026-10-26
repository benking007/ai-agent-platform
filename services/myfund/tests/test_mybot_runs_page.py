# -*- coding: utf-8 -*-
"""GET /api/mybots/{id}/runs 尾页分页：最新一页、before_id 更早一页、has_more。"""
from __future__ import annotations

import unittest
import uuid
from unittest.mock import patch

from fastapi.testclient import TestClient

from app.db import get_conn, init_db
from app.main import app


def _register(client: TestClient, username: str) -> tuple[dict, int]:
    response = client.post(
        "/api/auth/register",
        json={"username": username, "password": "pass1234"},
    )
    assert response.status_code < 400, response.text
    body = response.json()
    return {"Authorization": f"Bearer {body['token']}"}, int(body["id"])


def _create_bot(client: TestClient, headers: dict, name: str) -> int:
    created = client.post(
        "/api/mybots",
        headers=headers,
        json={"name": name, "persona": "分页", "enabled": True},
    )
    assert created.status_code == 201, created.text
    return int(created.json()["id"])


def _seed_runs(user_id: int, bot_id: int, count: int, prefix: str) -> list[int]:
    ids: list[int] = []
    with get_conn() as conn:
        for index in range(count):
            cur = conn.execute(
                "INSERT INTO mybot_run (user_id, bot_id, status, user_message, answer) "
                "VALUES (?, ?, 'succeeded', ?, ?)",
                (user_id, bot_id, f"{prefix}-{index}", f"answer-{prefix}-{index}"),
            )
            ids.append(int(cur.lastrowid))
    return ids


class MybotRunPageTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        init_db()
        cls.client = TestClient(app)
        suffix = uuid.uuid4().hex[:8]
        cls.alice, cls.alice_id = _register(cls.client, f"runs_page_alice_{suffix}")
        cls.bob, cls.bob_id = _register(cls.client, f"runs_page_bob_{suffix}")

    def _bot(self, name: str) -> int:
        return _create_bot(self.client, self.alice, name)

    def test_empty_bot_returns_no_runs(self):
        bot_id = self._bot("空")
        listed = self.client.get(f"/api/mybots/{bot_id}/runs", headers=self.alice)
        self.assertEqual(listed.status_code, 200, listed.text)
        body = listed.json()
        self.assertEqual(body["runs"], [])
        self.assertIs(body["has_more"], False)

    def test_fewer_than_limit_returns_all_ascending(self):
        bot_id = self._bot("短")
        ids = _seed_runs(self.alice_id, bot_id, 3, "short")
        listed = self.client.get(
            f"/api/mybots/{bot_id}/runs",
            headers=self.alice,
            params={"limit": 30},
        )
        self.assertEqual(listed.status_code, 200, listed.text)
        body = listed.json()
        self.assertEqual([item["id"] for item in body["runs"]], ids)
        self.assertEqual(
            [item["user_message"] for item in body["runs"]],
            ["short-0", "short-1", "short-2"],
        )
        self.assertIs(body["has_more"], False)

    def test_exact_page_boundary_has_no_older_page(self):
        bot_id = self._bot("整页")
        ids = _seed_runs(self.alice_id, bot_id, 4, "exact")
        listed = self.client.get(
            f"/api/mybots/{bot_id}/runs",
            headers=self.alice,
            params={"limit": 4},
        )
        body = listed.json()
        self.assertEqual([item["id"] for item in body["runs"]], ids)
        self.assertIs(body["has_more"], False)

    def test_latest_page_and_before_id_walk_older_pages(self):
        bot_id = self._bot("翻页")
        ids = _seed_runs(self.alice_id, bot_id, 10, "page")
        latest = self.client.get(
            f"/api/mybots/{bot_id}/runs",
            headers=self.alice,
            params={"limit": 3},
        )
        self.assertEqual(latest.status_code, 200, latest.text)
        latest_body = latest.json()
        self.assertEqual([item["id"] for item in latest_body["runs"]], ids[-3:])
        self.assertIs(latest_body["has_more"], True)

        cursor = latest_body["runs"][0]["id"]
        older = self.client.get(
            f"/api/mybots/{bot_id}/runs",
            headers=self.alice,
            params={"limit": 3, "before_id": cursor},
        )
        older_body = older.json()
        self.assertEqual([item["id"] for item in older_body["runs"]], ids[-6:-3])
        self.assertNotIn(cursor, [item["id"] for item in older_body["runs"]])
        self.assertIs(older_body["has_more"], True)

        middle = self.client.get(
            f"/api/mybots/{bot_id}/runs",
            headers=self.alice,
            params={"limit": 2, "before_id": ids[5]},
        )
        self.assertEqual(
            [item["id"] for item in middle.json()["runs"]],
            ids[3:5],
        )
        self.assertIs(middle.json()["has_more"], True)

        earliest = self.client.get(
            f"/api/mybots/{bot_id}/runs",
            headers=self.alice,
            params={"limit": 4, "before_id": ids[3]},
        )
        earliest_body = earliest.json()
        self.assertEqual([item["id"] for item in earliest_body["runs"]], ids[:3])
        self.assertIs(earliest_body["has_more"], False)

    def test_default_limit_is_latest_thirty(self):
        bot_id = self._bot("默认")
        ids = _seed_runs(self.alice_id, bot_id, 35, "def")
        listed = self.client.get(f"/api/mybots/{bot_id}/runs", headers=self.alice)
        body = listed.json()
        self.assertEqual([item["id"] for item in body["runs"]], ids[-30:])
        self.assertIs(body["has_more"], True)

    def test_limit_clamps_to_one_and_one_hundred(self):
        bot_id = self._bot("夹取")
        ids = _seed_runs(self.alice_id, bot_id, 101, "clamp")
        wide = self.client.get(
            f"/api/mybots/{bot_id}/runs",
            headers=self.alice,
            params={"limit": 1000},
        )
        wide_body = wide.json()
        self.assertEqual(wide.status_code, 200, wide.text)
        self.assertEqual([item["id"] for item in wide_body["runs"]], ids[-100:])
        self.assertIs(wide_body["has_more"], True)

        one = self.client.get(
            f"/api/mybots/{bot_id}/runs",
            headers=self.alice,
            params={"limit": 0},
        )
        one_body = one.json()
        self.assertEqual([item["id"] for item in one_body["runs"]], [ids[-1]])
        self.assertIs(one_body["has_more"], True)

    def test_list_persists_proposals_only_for_the_returned_page(self):
        bot_id = self._bot("提案")
        ids = _seed_runs(self.alice_id, bot_id, 5, "prop")
        with get_conn() as conn:
            conn.execute(
                "UPDATE mybot_run SET proposal_id = ? WHERE id = ?",
                (4242, ids[-1]),
            )
        with patch("app.mybot._persist_run_proposal", return_value=None) as persist:
            listed = self.client.get(
                f"/api/mybots/{bot_id}/runs",
                headers=self.alice,
                params={"limit": 2},
            )
        self.assertEqual(listed.status_code, 200, listed.text)
        returned = [item["id"] for item in listed.json()["runs"]]
        self.assertEqual(returned, ids[-2:])
        self.assertEqual(listed.json()["runs"][-1]["proposal_id"], 4242)
        self.assertEqual(persist.call_count, 2)
        self.assertEqual(
            [call.args[1] for call in persist.call_args_list],
            ids[-2:],
        )

    def test_other_user_and_missing_bot_are_404(self):
        bot_id = self._bot("隔离")
        _seed_runs(self.alice_id, bot_id, 2, "own")
        foreign = self.client.get(f"/api/mybots/{bot_id}/runs", headers=self.bob)
        self.assertEqual(foreign.status_code, 404, foreign.text)
        foreign_page = self.client.get(
            f"/api/mybots/{bot_id}/runs",
            headers=self.bob,
            params={"limit": 1, "before_id": 1},
        )
        self.assertEqual(foreign_page.status_code, 404, foreign_page.text)
        missing = self.client.get("/api/mybots/999999/runs", headers=self.alice)
        self.assertEqual(missing.status_code, 404, missing.text)

    def test_before_id_does_not_leak_another_bots_runs(self):
        own = self._bot("自己")
        other = self._bot("别人")
        own_ids = _seed_runs(self.alice_id, own, 2, "ownbot")
        other_ids = _seed_runs(self.alice_id, other, 3, "otherbot")
        listed = self.client.get(
            f"/api/mybots/{own}/runs",
            headers=self.alice,
            params={"limit": 10, "before_id": other_ids[-1] + 1},
        )
        body = listed.json()
        self.assertEqual([item["id"] for item in body["runs"]], own_ids)
        self.assertIs(body["has_more"], False)


if __name__ == "__main__":
    unittest.main()
