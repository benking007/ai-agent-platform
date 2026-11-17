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
from app.fund_estimate import refresh_fund_row  # noqa: E402
from app.fund_nav import refresh_fund_rows  # noqa: E402
from app.main import app  # noqa: E402
from app.watchlist import _catalog_lookup  # noqa: E402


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
        listed = self.client.get(f"/api/watchlist?group_id={gid}", headers=self.headers)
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

    def test_metal_search_add_list_delete_and_declaration_conflicts(self):
        for code, name in (("XAUUSD", "伦敦金"), ("XAGUSD", "伦敦银")):
            _seed_catalog(code, name, "metal", "GLOBAL", "")
            found = self.client.get(
                "/api/search/local", params={"q": name}, headers=self.headers
            )
            self.assertEqual(found.status_code, 200)
            self.assertEqual(found.json()["items"][0]["code"], code)
            added = self.client.post(
                "/api/watchlist",
                json={"symbol": code.lower(), "type": "metal"},
                headers=self.headers,
            )
            self.assertEqual(added.status_code, 201, added.text)
            item = added.json()
            self.assertEqual(
                (
                    item["symbol"],
                    item["type"],
                    item["market"],
                    item["exchange"],
                    item["name"],
                ),
                (code, "metal", "GLOBAL", "", name),
            )
            listed = self.client.get(
                "/api/watchlist",
                params={"type": "metal", "group_id": item["group_id"]},
                headers=self.headers,
            )
            self.assertEqual(listed.status_code, 200)
            self.assertIn(item, listed.json()["items"])
            self.assertEqual(
                self.client.delete(
                    f"/api/watchlist/{item['id']}", headers=self.headers
                ).status_code,
                204,
            )
            for declaration in (
                {"type": "us"},
                {"type": "metal", "market": "US"},
                {"type": "metal", "exchange": "NASDAQ"},
            ):
                res = self.client.post(
                    "/api/watchlist",
                    json={"symbol": code, **declaration},
                    headers=self.headers,
                )
                self.assertEqual(res.status_code, 409, res.text)
        res = self.client.post(
            "/api/watchlist",
            json={"symbol": "AAPL", "type": "metal"},
            headers=self.headers,
        )
        self.assertEqual(res.status_code, 409, res.text)
        res = self.client.post(
            "/api/watchlist",
            json={"symbol": "XAUUSD", "type": "unknown"},
            headers=self.headers,
        )
        self.assertEqual(res.status_code, 422, res.text)

    def test_local_search_sql_only(self):
        _seed_catalog("600519", "贵州茅台", "stock", "CN", "XSHG")
        _seed_catalog("000001", "平安银行", "stock", "CN", "XSHE")
        _seed_catalog("00700", "腾讯控股", "hk", "HK", "HKEX")
        _seed_catalog("588200", "嘉实上证科创板芯片ETF", "fund", "CN", "SH")
        with patch("app.proxy._proxy_get", new_callable=AsyncMock) as mock_proxy:
            by_code = self.client.get(
                "/api/search/local?q=600519", headers=self.headers
            )
            by_name = self.client.get("/api/search/local?q=茅台", headers=self.headers)
            by_etf = self.client.get("/api/search/local?q=588200", headers=self.headers)
            by_etf_name = self.client.get(
                "/api/search/local?q=科创板芯片", headers=self.headers
            )
            mock_proxy.assert_not_called()
        self.assertEqual(by_code.status_code, 200, by_code.text)
        codes = [x["code"] for x in by_code.json()["items"]]
        self.assertIn("600519", codes)
        self.assertEqual(codes[0], "600519")
        self.assertEqual(by_name.status_code, 200, by_name.text)
        names = [x["name"] for x in by_name.json()["items"]]
        self.assertTrue(any("茅台" in n for n in names))
        self.assertEqual(by_etf.status_code, 200, by_etf.text)
        etf_items = by_etf.json()["items"]
        self.assertTrue(
            any(x["code"] == "588200" and x["type"] == "fund" for x in etf_items)
        )
        self.assertEqual(by_etf_name.status_code, 200, by_etf_name.text)
        self.assertTrue(any(x["code"] == "588200" for x in by_etf_name.json()["items"]))

    def test_fund_add_does_not_fallback_to_other_catalog_type(self):
        _seed_catalog("009999", "股票冲突名", "stock", "CN", "XSHE")
        gid = self._default_id()
        res = self.client.post(
            "/api/watchlist",
            json={"symbol": "009999", "name": "", "type": "fund", "group_id": gid},
            headers=self.headers,
        )
        self.assertEqual(res.status_code, 201, res.text)
        item = res.json()
        self.assertEqual(item["name"], "")
        self.assertEqual(item["market"], "CN")
        self.assertEqual(item["exchange"], "OF")
        with get_conn() as conn:
            self.assertIsNone(_catalog_lookup(conn, "009999", "fund"))

    def test_fund_local_search_uses_ifund_and_maps_contract(self):
        payload = {
            "items": [
                {
                    "code": "000051",
                    "name": "华夏沪深300ETF联接A",
                    "fund_type": "non_stock",
                }
            ]
        }
        with patch("app.watchlist.IfundClient", create=True) as client_cls:
            client_cls.return_value.list_funds.return_value = payload
            res = self.client.get(
                "/api/search/local?q=沪深300&type=fund&limit=10",
                headers=self.headers,
            )
        self.assertEqual(res.status_code, 200, res.text)
        self.assertEqual(
            res.json()["items"],
            [
                {
                    "code": "000051",
                    "name": "华夏沪深300ETF联接A",
                    "type": "fund",
                    "market": None,
                    "exchange": None,
                }
            ],
        )
        client_cls.return_value.list_funds.assert_called_once_with(
            skip=0, limit=10, keyword="沪深300"
        )

    def test_fund_local_search_unavailable_returns_empty(self):
        with patch("app.watchlist.IfundClient", create=True) as client_cls:
            client_cls.return_value.list_funds.side_effect = OSError("ifund down")
            res = self.client.get(
                "/api/search/local?q=沪深300&type=fund",
                headers=self.headers,
            )
        self.assertEqual(res.status_code, 200, res.text)
        self.assertEqual(res.json(), {"items": []})
        client_cls.return_value.list_funds.assert_called_once_with(
            skip=0, limit=10, keyword="沪深300"
        )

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
                "exchange": "XSHG",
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

    def test_add_item_rejects_catalog_declaration_conflict(self):
        _seed_catalog("688981", "中芯国际", "stock", "CN", "XSHG")
        res = self.client.post(
            "/api/watchlist",
            json={
                "symbol": "688981",
                "name": "",
                "type": "stock",
                "market": "CN",
                "exchange": "XSHE",
                "group_id": self._default_id(),
            },
            headers=self.headers,
        )
        self.assertEqual(res.status_code, 409, res.text)
        detail = res.json()["detail"]
        self.assertTrue(detail["ambiguous"])
        self.assertEqual(detail["reason"], "declaration_conflict")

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

    def _quote_item(self, symbol, name, exchange="XSHG", gid=None):
        gid = gid or self._default_id()
        _seed_catalog(symbol, name, "stock", "CN", exchange)
        added = self.client.post(
            "/api/watchlist",
            json={"symbol": symbol, "type": "stock", "group_id": gid},
            headers=self.headers,
        )
        self.assertIn(added.status_code, (201, 409), added.text)
        listed = self.client.get(f"/api/watchlist?group_id={gid}", headers=self.headers)
        return gid, next(x["id"] for x in listed.json()["items"] if x["symbol"] == symbol)

    @staticmethod
    def _fake_refresh(price):
        async def refresh(items, **_kwargs):
            from app.quotes import _row_from_quote, upsert_quote_row
            with get_conn() as conn:
                for item in items:
                    upsert_quote_row(conn, _row_from_quote(item, {"last": price, "change_percent": 1.5}, None, None))
            return {"refreshed": len(items)}
        return refresh

    def test_api_role_quotes_refresh_inline_without_background_task(self):
        gid, item_id = self._quote_item("601318", "中国平安")
        stale_at = (datetime.now(timezone.utc) - timedelta(minutes=15)).isoformat()
        with get_conn() as conn:
            conn.execute(
                "INSERT OR REPLACE INTO quote_cache (symbol, item_id, price, change_pct, updated_at) "
                "VALUES ('601318', ?, 40.0, 0.1, ?)",
                (item_id, stale_at),
            )
        with patch.dict(os.environ, {"INVSTBOT_SERVICE_ROLE": "api"}), patch(
            "app.watchlist.refresh_quotes_for_items", side_effect=self._fake_refresh(42.5)
        ) as mock_refresh, patch("app.watchlist.spawn_background_task") as spawn:
            res = self.client.get(
                f"/api/watchlist/quotes?group_id={gid}&type=stock,hk,us,fund", headers=self.headers
            )
        self.assertEqual(res.status_code, 200, res.text)
        found = next(x for x in res.json()["items"] if x["symbol"] == "601318")
        self.assertEqual(found["price"], 42.5)
        self.assertEqual(found["change_pct"], 1.5)
        self.assertFalse(res.json()["stale"])
        self.assertFalse(spawn.called)
        self.assertEqual(mock_refresh.call_args.kwargs, {"with_52w": False, "dedupe": False})

    def test_api_role_quotes_return_cache_when_upstream_fails(self):
        gid, item_id = self._quote_item("600036", "招商银行")
        stale_at = (datetime.now(timezone.utc) - timedelta(minutes=15)).isoformat()
        with get_conn() as conn:
            conn.execute(
                "INSERT OR REPLACE INTO quote_cache (symbol, item_id, price, change_pct, updated_at) "
                "VALUES ('600036', ?, 35.0, -0.2, ?)",
                (item_id, stale_at),
            )
        with patch.dict(os.environ, {"INVSTBOT_SERVICE_ROLE": "api"}), patch(
            "app.watchlist.refresh_quotes_for_items",
            new_callable=AsyncMock,
            side_effect=RuntimeError("fin-data down"),
        ):
            res = self.client.get(f"/api/watchlist/quotes?group_id={gid}", headers=self.headers)
        self.assertEqual(res.status_code, 200, res.text)
        found = next(x for x in res.json()["items"] if x["symbol"] == "600036")
        self.assertEqual(found["price"], 35.0)
        self.assertTrue(res.json()["stale"])

    def test_never_quoted_row_is_filled_on_first_request(self):
        created = self.client.post("/api/watchlist/groups", json={"name": "冷启动行情"}, headers=self.headers)
        self.assertEqual(created.status_code, 201, created.text)
        gid, _ = self._quote_item("600900", "长江电力", gid=created.json()["id"])
        with get_conn() as conn:
            conn.execute("DELETE FROM quote_cache WHERE symbol = '600900'")
        with patch(
            "app.watchlist.refresh_quotes_for_items", side_effect=self._fake_refresh(28.1)
        ), patch("app.watchlist.spawn_background_task") as spawn:
            res = self.client.get(f"/api/watchlist/quotes?group_id={gid}", headers=self.headers)
        self.assertEqual(res.status_code, 200, res.text)
        found = next(x for x in res.json()["items"] if x["symbol"] == "600900")
        self.assertEqual(found["price"], 28.1)
        self.assertFalse(spawn.called)

    def test_api_role_fund_watchlist_serves_nav_without_background_task(self):
        gid = self._default_id()
        added = self.client.post(
            "/api/watchlist",
            json={"symbol": "005827", "type": "fund", "group_id": gid},
            headers=self.headers,
        )
        self.assertIn(added.status_code, (201, 409), added.text)
        snapshot = {"005827": {"name": "易方达蓝筹精选混合", "nav": 1.8123, "nav_date": "2026-11-16", "change_pct": 0.42}}
        with patch.dict(os.environ, {"INVSTBOT_SERVICE_ROLE": "api"}), patch(
            "app.fund_nav.fetch_live_nav_snapshots", new_callable=AsyncMock, return_value=snapshot
        ), patch(
            "app.fund_nav.fetch_fund_returns_many", new_callable=AsyncMock, return_value={}
        ):
            res = self.client.get(f"/api/watchlist/funds?group_id={gid}", headers=self.headers)
        self.assertEqual(res.status_code, 200, res.text)
        found = next(x for x in res.json()["items"] if x["code"] == "005827")
        self.assertEqual(found["nav"], 1.8123)
        self.assertEqual(found["change_pct"], 0.42)

    def test_us_add_leaves_exchange_blank_without_master_venue(self):
        added = self.client.post(
            "/api/watchlist",
            json={"symbol": "AAPL", "type": "us", "name": "Apple"},
            headers=self.headers,
        )
        self.assertEqual(added.status_code, 201, added.text)
        body = added.json()
        self.assertEqual(body["market"], "US")
        self.assertEqual(body["symbol"], "AAPL")
        self.assertEqual(body["exchange"], "")

    def test_hk_add_keeps_master_exchange_when_type_is_etf(self):
        _seed_catalog("02800", "盈富基金", "hk", "HK", "HKEX")
        with get_conn() as conn:
            conn.execute(
                "UPDATE security_catalog SET instrument_type=? WHERE code=? AND type=?",
                ("etf", "02800", "hk"),
            )
        added = self.client.post(
            "/api/watchlist",
            json={"symbol": "02800", "type": "hk"},
            headers=self.headers,
        )
        self.assertEqual(added.status_code, 201, added.text)
        body = added.json()
        self.assertEqual(body["market"], "HK")
        self.assertEqual(body["exchange"], "HKEX")
        self.assertEqual(body["name"], "盈富基金")


class FundNameRefreshTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        init_db()
        with get_conn() as conn:
            conn.execute(
                "INSERT OR IGNORE INTO user (username, password_hash) VALUES (?, ?)",
                ("fund_name_owner", "test-hash"),
            )
            user_id = conn.execute(
                "SELECT id FROM user WHERE username = ?", ("fund_name_owner",)
            ).fetchone()["id"]
            conn.execute(
                "INSERT OR IGNORE INTO watchlist_group (user_id, name, is_default, sort) "
                "VALUES (?, ?, 1, 0)",
                (user_id, "基金名称测试"),
            )
            group_id = conn.execute(
                "SELECT id FROM watchlist_group WHERE user_id = ? AND name = ?",
                (user_id, "基金名称测试"),
            ).fetchone()["id"]
            conn.execute(
                "INSERT OR REPLACE INTO watchlist_item "
                "(user_id, type, symbol, name, market, exchange, group_id) "
                "VALUES (?, 'fund', ?, ?, NULL, NULL, ?)",
                (user_id, "009998", "平安银行", group_id),
            )
            self.item = dict(
                conn.execute(
                    "SELECT id, symbol, name FROM watchlist_item "
                    "WHERE user_id = ? AND symbol = ?",
                    (user_id, "009998"),
                ).fetchone()
            )

    async def test_refresh_fund_row_prefers_ifund_name(self):
        with (
            patch(
                "app.fund_estimate.load_nav_history",
                new=AsyncMock(return_value={"code": "009998"}),
            ),
            patch(
                "app.fund_estimate.estimate",
                new=AsyncMock(return_value={"name": "华夏成长"}),
            ),
        ):
            result = await refresh_fund_row("009998", name="平安银行")
        self.assertEqual(result["nav"]["name"], "华夏成长")

    async def test_refresh_fund_rows_updates_watchlist_name(self):
        result = {"nav": {"name": "华夏成长"}, "est": {"name": "华夏成长"}}
        with patch("app.fund_nav.refresh_fund_row", new=AsyncMock(return_value=result)):
            await refresh_fund_rows([self.item])
        with get_conn() as conn:
            row = conn.execute(
                "SELECT name FROM watchlist_item WHERE id = ?", (self.item["id"],)
            ).fetchone()
        self.assertEqual(row["name"], "华夏成长")


if __name__ == "__main__":
    unittest.main()
