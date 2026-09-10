"""我的持仓 CRUD 单测。"""

from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

with tempfile.NamedTemporaryFile(suffix=".db", delete=False) as _db:
    _db_path = _db.name
_prev_db_path = os.environ.get("DB_PATH")
os.environ["DB_PATH"] = _db_path
os.environ["MYFUND_AGIM_ENABLED"] = "0"


def setUpModule():
    os.environ["DB_PATH"] = _db_path
    os.environ["MYFUND_AGIM_ENABLED"] = "0"


def tearDownModule():
    if _prev_db_path is None:
        os.environ.pop("DB_PATH", None)
    else:
        os.environ["DB_PATH"] = _prev_db_path


from fastapi.testclient import TestClient

from app.db import get_conn, init_db
from app.main import app


class HoldingsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        init_db()
        cls.client = TestClient(app)
        cls.headers = cls._auth_headers("holdings_owner")
        cls.other_headers = cls._auth_headers("holdings_other")

    @classmethod
    def _auth_headers(cls, username: str) -> dict[str, str]:
        response = cls.client.post(
            "/api/auth/register",
            json={"username": username, "password": "pass1234"},
        )
        if response.status_code >= 400:
            response = cls.client.post(
                "/api/auth/login",
                json={"username": username, "password": "pass1234"},
            )
        return {"Authorization": f"Bearer {response.json()['token']}"}

    def setUp(self):
        with get_conn() as conn:
            conn.execute("DELETE FROM holdings")

    def _create(self, payload: dict, headers: dict[str, str] | None = None):
        return self.client.post(
            "/api/holdings",
            json=payload,
            headers=headers or self.headers,
        )

    def test_create_fills_cost_amount_and_cost_price(self):
        price_only = self._create(
            {
                "asset_type": "stock",
                "symbol": "600519",
                "name": "贵州茅台",
                "quantity": "2.5",
                "cost_price": "12.4",
            }
        )
        self.assertEqual(price_only.status_code, 201, price_only.text)
        self.assertEqual(price_only.json()["cost_amount"], "31")
        self.assertEqual(price_only.json()["cost_price"], "12.4")

        amount_only = self._create(
            {
                "asset_type": "fund",
                "symbol": "000001",
                "quantity": "4",
                "cost_amount": "10",
            }
        )
        self.assertEqual(amount_only.status_code, 201, amount_only.text)
        self.assertEqual(amount_only.json()["cost_price"], "2.5")
        self.assertEqual(amount_only.json()["cost_amount"], "10")

    def test_validation_errors_are_400(self):
        cases = (
            {
                "asset_type": "crypto",
                "symbol": "BTC",
                "quantity": "1",
                "cost_price": "1",
            },
            {
                "asset_type": "gold",
                "symbol": "AU9999",
                "quantity": "1",
                "cost_price": "500",
            },
            {
                "asset_type": "stock",
                "symbol": "ZERO",
                "quantity": "0",
                "cost_price": "1",
            },
            {
                "asset_type": "stock",
                "symbol": "NEGATIVE",
                "quantity": "-1",
                "cost_price": "1",
            },
            {
                "asset_type": "stock",
                "symbol": "NO_COST",
                "quantity": "1",
            },
            {
                "asset_type": "stock",
                "symbol": "BAD_COST",
                "quantity": "1",
                "cost_amount": "not-a-number",
            },
        )
        for payload in cases:
            with self.subTest(payload=payload):
                response = self._create(payload)
                self.assertEqual(response.status_code, 400, response.text)

    def test_duplicate_asset_returns_409(self):
        payload = {
            "asset_type": "gold",
            "gold_sub_type": "physical",
            "symbol": "AU9999",
            "quantity": "1",
            "cost_amount": "500",
        }
        self.assertEqual(self._create(payload).status_code, 201)
        duplicate = self._create(payload)
        self.assertEqual(duplicate.status_code, 409, duplicate.text)

    def test_users_are_isolated_and_foreign_writes_are_hidden(self):
        created = self._create(
            {
                "asset_type": "us",
                "symbol": "AAPL",
                "quantity": "3",
                "cost_price": "200",
            }
        )
        holding_id = created.json()["id"]

        other_list = self.client.get(
            "/api/holdings",
            headers=self.other_headers,
        )
        self.assertEqual(other_list.status_code, 200, other_list.text)
        self.assertEqual(other_list.json(), {"items": []})

        foreign_update = self.client.put(
            f"/api/holdings/{holding_id}",
            json={"quantity": "4"},
            headers=self.other_headers,
        )
        self.assertEqual(foreign_update.status_code, 404, foreign_update.text)
        foreign_delete = self.client.delete(
            f"/api/holdings/{holding_id}",
            headers=self.other_headers,
        )
        self.assertEqual(foreign_delete.status_code, 404, foreign_delete.text)

    def test_update_recalculates_costs(self):
        created = self._create(
            {
                "asset_type": "hk",
                "symbol": "00700",
                "quantity": "2",
                "cost_price": "10",
            }
        )
        holding_id = created.json()["id"]

        price_update = self.client.put(
            f"/api/holdings/{holding_id}",
            json={"quantity": "3", "cost_price": "12", "note": "核心持仓"},
            headers=self.headers,
        )
        self.assertEqual(price_update.status_code, 200, price_update.text)
        self.assertEqual(price_update.json()["cost_amount"], "36")
        self.assertEqual(price_update.json()["note"], "核心持仓")

        amount_update = self.client.put(
            f"/api/holdings/{holding_id}",
            json={"cost_amount": "48"},
            headers=self.headers,
        )
        self.assertEqual(amount_update.status_code, 200, amount_update.text)
        self.assertEqual(amount_update.json()["cost_price"], "16")

        quantity_update = self.client.put(
            f"/api/holdings/{holding_id}",
            json={"quantity": "4"},
            headers=self.headers,
        )
        self.assertEqual(quantity_update.status_code, 200, quantity_update.text)
        self.assertEqual(quantity_update.json()["cost_amount"], "64")

    def test_delete_holding(self):
        created = self._create(
            {
                "asset_type": "fund",
                "symbol": "DELETE_ME",
                "quantity": "1",
                "cost_amount": "10",
            }
        )
        holding_id = created.json()["id"]
        deleted = self.client.delete(
            f"/api/holdings/{holding_id}",
            headers=self.headers,
        )
        self.assertEqual(deleted.status_code, 200, deleted.text)
        self.assertEqual(deleted.json(), {"deleted": holding_id})
        listed = self.client.get("/api/holdings", headers=self.headers)
        self.assertEqual(listed.json(), {"items": []})


if __name__ == "__main__":
    unittest.main()
