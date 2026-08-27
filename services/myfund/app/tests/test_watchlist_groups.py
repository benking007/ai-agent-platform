# -*- coding: utf-8 -*-
"""自选分组 / 本地搜索 / 行情 stale 单测。"""
from __future__ import annotations

import os
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import AsyncMock, patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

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

from fastapi.testclient import TestClient  # noqa: E402

from app.db import get_conn, init_db  # noqa: E402
from app.main import app  # noqa: E402


def _seed_catalog(code, name, type_="stock", market="CN", exchange="XSHG"):
    kw = f"{code.lower()}{name.lower()}"
    with get_conn() as conn:
        conn.execute(
            "INSERT OR REPLACE INTO security_catalog "
            "(code, name, type, market, exchange, kw) VALUES (?, ?, ?, ?, ?, ?)",
            (code, name, type_, market, exchange, kw),
        )


class WatchlistGroupTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        init_db()
        cls.client = TestClient(app)
        res = cls.client.post(
            "/api/auth/register",
            json={"username": "wl_owner", "password": "pass1234"},
        )
        if res.status_code >= 400:
            res = cls.client.post(
                "/api/auth/login",
                json={"username": "wl_owner", "password": "pass1234"},
            )
        cls.headers = {"Authorization": f"Bearer {res.json()['token']}"}
        other = cls.client.post(
            "/api/auth/register",
            json={"username": "wl_other", "password": "pass1234"},
        )
        if other.status_code >= 400:
            other = cls.client.post(
                "/api/auth/login",
                json={"username": "wl_other", "password": "pass1234"},
            )
        cls.other_headers = {"Authorization": f"Bearer {other.json()['token']}"}

    def _groups(self):
        res = self.client.get("/api/watchlist/groups", headers=self.headers)
        self.assertEqual(res.status_code, 200, res.text)
        return res.json()["groups"]

    def _default_id(self) -> int:
        groups = self._groups()
        default = next(g for g in groups if g["is_default"])
        return default["id"]

    def test_list_groups_creates_default(self):
        groups = self._groups()
        self.assertTrue(groups)
        defaults = [g for g in groups if g["is_default"]]
        self.assertEqual(len(defaults), 1)
        self.assertIn("item_count", defaults[0])

    def test_create_group_and_duplicate_409(self):
        res = self.client.post(
            "/api/watchlist/groups",
            json={"name": "观察"},
            headers=self.headers,
        )
        self.assertEqual(res.status_code, 201, res.text)
        body = res.json()
        self.assertEqual(body["name"], "观察")
        self.assertFalse(body["is_default"])
        self.assertEqual(body["item_count"], 0)
        dup = self.client.post(
            "/api/watchlist/groups",
            json={"name": "观察"},
            headers=self.headers,
        )
        self.assertEqual(dup.status_code, 409)
        core = self.client.post(
            "/api/watchlist/groups",
            json={"name": "默认"},
            headers=self.headers,
        )
        self.assertEqual(core.status_code, 409)

    def test_patch_rename_and_set_default_unique(self):
        created = self.client.post(
            "/api/watchlist/groups",
            json={"name": "核心仓"},
            headers=self.headers,
        )
        self.assertEqual(created.status_code, 201, created.text)
        gid = created.json()["id"]
        renamed = self.client.patch(
            f"/api/watchlist/groups/{gid}",
            json={"name": "核心仓-改"},
            headers=self.headers,
        )
        self.assertEqual(renamed.status_code, 200, renamed.text)
        self.assertEqual(renamed.json()["name"], "核心仓-改")
        switched = self.client.patch(
            f"/api/watchlist/groups/{gid}",
            json={"is_default": True},
            headers=self.headers,
        )
        self.assertEqual(switched.status_code, 200, switched.text)
        self.assertTrue(switched.json()["is_default"])
        defaults = [g for g in self._groups() if g["is_default"]]
        self.assertEqual(len(defaults), 1)
        self.assertEqual(defaults[0]["id"], gid)
        # 恢复：把「默认」组（若还在）或另一组设回默认，避免后续删组测到它
        others = [g for g in self._groups() if g["id"] != gid]
        if others:
            self.client.patch(
                f"/api/watchlist/groups/{others[0]['id']}",
                json={"is_default": True},
                headers=self.headers,
            )

    def test_cannot_delete_default_group(self):
        default_id = self._default_id()
        res = self.client.delete(
            f"/api/watchlist/groups/{default_id}", headers=self.headers
        )
        self.assertEqual(res.status_code, 403, res.text)
        self.assertIn("默认分组不可删除", res.text)

    def test_delete_group_cascades_items_and_cache(self):
        created = self.client.post(
            "/api/watchlist/groups",
            json={"name": "待删组"},
            headers=self.headers,
        )
        self.assertEqual(created.status_code, 201, created.text)
        gid = created.json()["id"]
        added = self.client.post(
            "/api/watchlist",
            json={
                "symbol": "600000",
                "name": "浦发银行",
                "type": "stock",
                "market": "CN",
                "exchange": "XSHG",
                "group_id": gid,
            },
            headers=self.headers,
        )
        self.assertEqual(added.status_code, 201, added.text)
        item_id = added.json()["id"]
        with get_conn() as conn:
            conn.execute(
                "INSERT OR REPLACE INTO quote_cache "
                "(symbol, item_id, name, price, updated_at) "
                "VALUES ('600000', ?, '浦发银行', 10.0, ?)",
                (item_id, datetime.now(timezone.utc).isoformat()),
            )
        res = self.client.delete(f"/api/watchlist/groups/{gid}", headers=self.headers)
        self.assertEqual(res.status_code, 204, res.text)
        listed = self.client.get(
            f"/api/watchlist?group_id={gid}", headers=self.headers
        )
        self.assertEqual(listed.status_code, 404)
        with get_conn() as conn:
            item = conn.execute(
                "SELECT id FROM watchlist_item WHERE id = ?", (item_id,)
            ).fetchone()
            cache = conn.execute(
                "SELECT symbol FROM quote_cache WHERE symbol = '600000'"
            ).fetchone()
        self.assertIsNone(item)
        self.assertIsNone(cache)

    def test_local_search_sql_only(self):
        _seed_catalog("600519", "贵州茅台", "stock", "CN", "XSHG")
        _seed_catalog("000001", "平安银行", "stock", "CN", "XSHE")
        _seed_catalog("00700", "腾讯控股", "hk", "HK", "HKEX")
        with patch("app.proxy._proxy_get", new_callable=AsyncMock) as mock_proxy:
            by_code = self.client.get(
                "/api/search/local?q=600519", headers=self.headers
            )
            by_name = self.client.get(
                "/api/search/local?q=茅台", headers=self.headers
            )
            mock_proxy.assert_not_called()
        self.assertEqual(by_code.status_code, 200, by_code.text)
        codes = [x["code"] for x in by_code.json()["items"]]
        self.assertIn("600519", codes)
        self.assertEqual(codes[0], "600519")
        self.assertEqual(by_name.status_code, 200, by_name.text)
        names = [x["name"] for x in by_name.json()["items"]]
        self.assertTrue(any("茅台" in n for n in names))

    def test_add_item_catalog_fill_and_duplicate_409(self):
        _seed_catalog("600519", "贵州茅台", "stock", "CN", "XSHG")
        gid = self._default_id()
        first = self.client.post(
            "/api/watchlist",
            json={
                "symbol": "600519",
                "name": "占位",
                "type": "stock",
                "market": "CN",
                "exchange": "XSHE",
                "group_id": gid,
            },
            headers=self.headers,
        )
        self.assertEqual(first.status_code, 201, first.text)
        body = first.json()
        self.assertEqual(body["name"], "贵州茅台")
        self.assertEqual(body["exchange"], "XSHG")
        self.assertEqual(body["group_id"], gid)
        dup = self.client.post(
            "/api/watchlist",
            json={
                "symbol": "600519",
                "name": "贵州茅台",
                "type": "stock",
                "market": "CN",
                "exchange": "XSHG",
                "group_id": gid,
            },
            headers=self.headers,
        )
        self.assertEqual(dup.status_code, 409)

    def test_quotes_stale_triggers_async_refresh(self):
        gid = self._default_id()
        added = self.client.post(
            "/api/watchlist",
            json={
                "symbol": "000001",
                "name": "平安银行",
                "type": "stock",
                "market": "CN",
                "exchange": "XSHE",
                "group_id": gid,
            },
            headers=self.headers,
        )
        self.assertIn(added.status_code, (201, 409), added.text)
        if added.status_code == 201:
            item_id = added.json()["id"]
        else:
            listed = self.client.get(
                f"/api/watchlist?group_id={gid}", headers=self.headers
            )
            item_id = next(
                x["id"] for x in listed.json()["items"] if x["symbol"] == "000001"
            )
        stale_at = (datetime.now(timezone.utc) - timedelta(minutes=15)).isoformat()
        with get_conn() as conn:
            conn.execute(
                "INSERT OR REPLACE INTO quote_cache "
                "(symbol, item_id, name, price, change, change_pct, "
                "day_high, day_low, updated_at) "
                "VALUES ('000001', ?, '平安银行', 11.0, 0.1, 0.9, 11.2, 10.8, ?)",
                (item_id, stale_at),
            )
        with patch(
            "app.watchlist.refresh_quotes_for_items", new_callable=AsyncMock
        ) as mock_refresh:
            res = self.client.get(
                f"/api/watchlist/quotes?group_id={gid}", headers=self.headers
            )
            self.assertEqual(res.status_code, 200, res.text)
            data = res.json()
            self.assertTrue(data["stale"])
            found = next(x for x in data["items"] if x["symbol"] == "000001")
            self.assertEqual(found["price"], 11.0)
            self.assertTrue(mock_refresh.called)


if __name__ == "__main__":
    unittest.main()
