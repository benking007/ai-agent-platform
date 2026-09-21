"""Offline catalog search, streaming sync and MySQL/SQLite contract checks."""

import json
import os
import sqlite3
import threading
import unittest
from contextlib import closing
from unittest.mock import AsyncMock, Mock, patch

import httpx
from app import proxy
from app import security_master as master
from app.auth import get_current_user
from app.db import get_conn, init_db
from app.schema_sqlite import SCHEMA
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient


def require_test_db():
    if (
        os.environ.get("MYFUND_DB_NAME") != "myfund_test_local"
        or os.environ.get("DB_ENGINE") != "mysql"
    ):
        raise AssertionError("Use run_tests.sh against myfund_test_local only")


class SecurityMasterTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        require_test_db()
        init_db()
        app = FastAPI()
        app.include_router(proxy.router)
        app.dependency_overrides[get_current_user] = lambda: {"id": 1}
        cls.client = TestClient(app)

    def setUp(self):
        with get_conn() as conn:
            conn.execute("DELETE FROM security_master")
        self.trigger = patch.object(master, "trigger_security_master_sync").start()
        self.addCleanup(patch.stopall)

    def insert(self, rows):
        with get_conn() as conn:
            master._upsert_batch(
                conn,
                [
                    (symbol, code, name, en, market, kind, "fixture", 1.0)
                    for symbol, code, name, en, market, kind in rows
                ],
            )

    def test_chinese_english_and_suffix_case_insensitive(self):
        self.insert(
            [
                ("600519", "600519.SH", "贵州茅台", "Kweichow Moutai", "A", "stock"),
                ("00700", "00700.HK", "腾讯控股", "Tencent Holdings", "HK", "hk"),
                ("AAPL", "AAPL", "苹果", "Apple Inc.", "US", "us"),
                ("510300", "510300.SH", "沪深300ETF", None, "A", "etf"),
            ]
        )
        for query, expected in (
            ("茅台", "600519.SH"),
            ("腾讯", "00700.HK"),
            ("aapl", "AAPL"),
            ("apple", "AAPL"),
            ("holdings", "00700.HK"),
            ("600519.sh", "600519.SH"),
            ("00700", "00700.HK"),
            ("ETF", "510300.SH"),
        ):
            with (
                self.subTest(query=query),
                patch.object(proxy, "_proxy_get", new_callable=AsyncMock) as upstream,
            ):
                response = self.client.get("/api/search", params={"q": query})
                self.assertEqual(response.status_code, 200)
                data = response.json()
                self.assertEqual(data["source"], "local")
                self.assertEqual(data["q"], query)
                self.assertEqual(data["count"], 1)
                self.assertEqual(data["items"][0]["ts_code"], expected)
                self.assertEqual(
                    set(data["items"][0]),
                    {"symbol", "ts_code", "name", "market", "type"},
                )
                upstream.assert_not_called()
        self.trigger.assert_not_called()

    def test_ranking_exact_code_prefix_name_prefix_contains_and_stable_ties(self):
        self.insert(
            [
                ("Z", "Z", "AAPL theme", None, "US", "us"),
                ("B", "B", "AAPL fund", None, "US", "us"),
                ("D", "D", "An AAPL holding", None, "US", "us"),
                ("C", "C", "Other", "Contains AAPL", "US", "us"),
                ("AAPLX", "AAPLX", "Index", None, "US", "us"),
                ("AAPL", "AAPL", "Apple", None, "US", "us"),
            ]
        )
        response = self.client.get(
            "/api/search", params={"q": "aapl", "limit": 50}
        ).json()
        self.assertEqual(
            [r["ts_code"] for r in response["items"]],
            ["AAPL", "AAPLX", "B", "Z", "C", "D"],
        )
        limited = self.client.get(
            "/api/search", params={"q": "aapl", "limit": 3}
        ).json()
        self.assertEqual(limited["count"], 3)
        self.assertEqual(
            [r["ts_code"] for r in limited["items"]], ["AAPL", "AAPLX", "B"]
        )

    def test_like_metacharacters_are_literal_and_no_match_stays_local(self):
        self.insert([("A", "A", "Rate 100%_!", None, "US", "us")])
        for query, count in (("%_!", 1), ("no match", 0), ("' OR 1=1 --", 0)):
            with (
                self.subTest(query=query),
                patch.object(proxy, "_proxy_get", new_callable=AsyncMock) as upstream,
            ):
                data = self.client.get("/api/search", params={"q": query}).json()
                self.assertEqual((data["source"], data["count"]), ("local", count))
                upstream.assert_not_called()

    def test_empty_catalog_triggers_background_and_falls_back(self):
        with patch.object(
            proxy,
            "_proxy_get",
            new_callable=AsyncMock,
            return_value={"items": [{"ts_code": "600519.SH", "name": "贵州茅台"}]},
        ):
            data = self.client.get("/api/search?q=600519").json()
        self.assertEqual(data["count"], 1)
        self.assertEqual(data["source"], "tushare/stock/basic")
        self.trigger.assert_called_once()

    def test_empty_catalog_and_unavailable_upstream_returns_empty_200(self):
        for error in (
            HTTPException(502, "offline"),
            httpx.ConnectError("offline"),
            ValueError("bad JSON"),
        ):
            with (
                self.subTest(error=error),
                patch.object(
                    proxy, "_proxy_get", new_callable=AsyncMock, side_effect=error
                ),
            ):
                response = self.client.get("/api/search?q=茅台")
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.json()["items"], [])

    def test_local_database_unavailable_still_falls_back(self):
        with (
            patch.object(master, "get_conn", side_effect=RuntimeError("no table")),
            patch.object(
                proxy, "_proxy_get", new_callable=AsyncMock, return_value={"items": []}
            ),
        ):
            response = self.client.get("/api/search?q=600519")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["count"], 0)

    def test_validation_and_authentication_preserved(self):
        for query in (
            "/api/search?q=%20",
            "/api/search?q=x&limit=0",
            "/api/search?q=x&limit=51",
        ):
            self.assertIn(self.client.get(query).status_code, (400, 422))
        app = FastAPI()
        app.include_router(proxy.router)
        with TestClient(app) as client:
            self.assertEqual(client.get("/api/search?q=茅台").status_code, 401)

    def test_init_db_is_idempotent_and_preserves_master_rows(self):
        self.insert([("AAPL", "AAPL", "苹果", None, "US", "us")])
        init_db()
        init_db()
        self.assertEqual(master.search_security_master("AAPL", 1)[0]["name"], "苹果")


class SecuritySyncTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        require_test_db()
        init_db()

    def setUp(self):
        with get_conn() as conn:
            conn.execute("DELETE FROM security_master")

    def run_sync(self, handler, conn):
        client = httpx.Client(
            transport=httpx.MockTransport(handler), base_url="http://fin-data.test"
        )
        with patch.object(master.httpx, "Client", return_value=client):
            return master.sync_security_master(conn)

    def test_streaming_chunk_boundaries_and_batched_idempotent_upsert(self):
        name = ["旧名称"]
        requests = []

        class Chunked(httpx.SyncByteStream):
            def __iter__(self):
                yield b'{"count":1001,"items":['
                for n in range(1001):
                    if n:
                        yield b","
                    raw = json.dumps(
                        {"ts_code": f"{600000 + n}.SH", "name": name[0]},
                        ensure_ascii=False,
                    ).encode()
                    for offset in range(0, len(raw), 7):
                        yield raw[offset : offset + 7]
                yield b"]}"

        def handler(request):
            requests.append(request)
            if "/stock/" in request.url.path:
                return httpx.Response(200, stream=Chunked())
            row = (
                {"ts_code": "700.HK", "name": "腾讯控股", "enname": "Tencent"}
                if "/hk/" in request.url.path
                else {"ts_code": "BRK.B", "name": "伯克希尔", "enname": "Berkshire"}
                if "/us/" in request.url.path
                else {"ts_code": "510300.SH", "csname": "沪深300ETF"}
            )
            return httpx.Response(200, json={"items": [row]})

        batches = []
        real_upsert = master._upsert_batch

        def upsert(conn, rows):
            batches.append(len(rows))
            return real_upsert(conn, rows)

        with (
            get_conn() as conn,
            patch.object(master, "_upsert_batch", side_effect=upsert),
        ):
            first = self.run_sync(handler, conn)
            name[0] = "更新名称"
            second = self.run_sync(handler, conn)
            self.assertEqual(
                conn.execute("SELECT COUNT(*) FROM security_master").fetchone()[0], 1006
            )
            self.assertEqual(
                conn.execute(
                    "SELECT name FROM security_master WHERE ts_code='600000.SH'"
                ).fetchone()[0],
                "更新名称",
            )
            hk = dict(
                conn.execute(
                    "SELECT * FROM security_master WHERE ts_code='00700.HK'"
                ).fetchone()
            )
            self.assertEqual(
                (hk["market"], hk["asset_type"], hk["name_en"]), ("HK", "hk", "Tencent")
            )
        self.assertEqual(first, second)
        self.assertEqual(
            first,
            {"stock": 1001, "hk": 1, "us": 1, "fund": 1, "metal": 2, "errors": {}},
        )
        self.assertEqual(batches, [2, 500, 500, 1, 1, 1, 1] * 2)
        self.assertEqual(requests[0].url.params["limit"], "15000")

    def test_fund_status_source_and_fund_only_sync(self):
        def handler(request):
            self.assertEqual(request.url.path, "/api/v1/tushare/fund/basic")
            self.assertEqual(
                dict(request.url.params),
                {
                    "source": "tushare",
                    "market": "E",
                    "limit": "15000",
                },
            )
            return httpx.Response(
                200,
                json={
                    "items": [
                        {"ts_code": "501018.SH", "name": "南方原油", "status": "L"},
                        {"ts_code": "160001.SZ", "status": "I"},
                        {"ts_code": "500001.BJ", "status": None},
                        {"ts_code": "500002.SH", "status": ""},
                        {"ts_code": "510000.SH", "status": "D"},
                        {"ts_code": "000001.OF"},
                    ]
                },
            )

        with get_conn() as conn:
            old = (
                "510001",
                "510001.SH",
                "old ETF",
                None,
                "A",
                "etf",
                "tushare/etf/basic",
                1,
            )
            stock = ("600001", "600001.SH", "stock", None, "A", "stock", "fixture", 1)
            master._upsert_batch(conn, [old, stock])
            client = httpx.Client(
                transport=httpx.MockTransport(handler), base_url="http://test"
            )
            with patch.object(master.httpx, "Client", return_value=client):
                stats = master.sync_security_master(conn, kinds={"fund"})
            self.assertEqual(stats["fund"], 4)
            self.assertEqual(stats["errors"], {})
            rows = {
                r["ts_code"]: dict(r)
                for r in conn.execute("SELECT * FROM security_master").fetchall()
            }
            self.assertEqual(rows["501018.SH"]["source"], "tushare/fund/basic")
            self.assertEqual(rows["501018.SH"]["asset_type"], "fund")
            self.assertEqual(rows["501018.SH"]["market"], "A")
            self.assertEqual(rows["600001.SH"]["updated_at"], 1)
            self.assertEqual(rows["510001.SH"]["source"], "tushare/etf/basic")

    def test_fund_paginates_after_full_page(self):
        offsets = []

        def handler(request):
            if "/fund/" not in request.url.path:
                return httpx.Response(200, json={"items": []})
            offset = int(request.url.params.get("offset", 0))
            offsets.append(offset)
            rows = [
                {"ts_code": f"{500000 + n}.SH", "status": "L"}
                for n in range(offset, min(offset + 15000, 15001))
            ]
            return httpx.Response(200, json={"items": rows})

        with get_conn() as conn, patch.object(master, "_upsert_batch"):
            stats = self.run_sync(handler, conn)
        self.assertEqual(offsets, [0, 15000])
        self.assertEqual(stats["fund"], 15001)
        self.assertEqual(stats["errors"], {})

    def test_us_uses_real_pagination(self):
        offsets = []

        def handler(request):
            rows = []
            if "/us/" in request.url.path:
                offset = int(request.url.params["offset"])
                offsets.append(offset)
                self.assertEqual(request.url.params["page_limit"], "500")
                rows = [
                    {"ts_code": f"X{n}", "name": "US stock"}
                    for n in range(offset, min(offset + 500, 1001))
                ]
            return httpx.Response(200, json={"items": rows})

        with get_conn() as conn:
            stats = self.run_sync(handler, conn)
        self.assertEqual(stats["us"], 1001)
        self.assertEqual(offsets, [0, 500, 1000])

    def test_source_failure_preserves_existing_data_and_continues(self):
        def handler(request):
            if "/hk/" in request.url.path:
                return httpx.Response(
                    200, json={"items": [{"ts_code": "00700.HK", "name": "腾讯"}]}
                )
            return httpx.Response(503)

        with get_conn() as conn:
            master._upsert_batch(
                conn, [("AAPL", "AAPL", "Apple", None, "US", "us", "fixture", 1)]
            )
            stats = self.run_sync(handler, conn)
            self.assertEqual(
                conn.execute("SELECT COUNT(*) FROM security_master").fetchone()[0], 4
            )
        self.assertEqual(set(stats["errors"]), {"stock", "us", "fund"})
        self.assertEqual(stats["hk"], 1)

    def test_truncated_stream_keeps_committed_batches(self):
        def handler(request):
            if "/stock/" not in request.url.path:
                return httpx.Response(200, json={"items": []})
            rows = [{"ts_code": f"{600000 + n}.SH", "name": "样本"} for n in range(501)]
            return httpx.Response(
                200, content=json.dumps({"items": rows})[:-4].encode()
            )

        with get_conn() as conn:
            stats = self.run_sync(handler, conn)
            self.assertEqual(
                conn.execute("SELECT COUNT(*) FROM security_master").fetchone()[0], 502
            )
        self.assertIn("stock", stats["errors"])

    def test_sqlite_ddl_and_upsert_are_idempotent(self):
        with closing(sqlite3.connect(":memory:")) as conn:
            conn.executescript(SCHEMA)
            conn.executescript(SCHEMA)
            row = ("AAPL", "AAPL", "Apple", None, "US", "us", "fixture", 1)
            master._upsert_batch(conn, [row])
            master._upsert_batch(conn, [(*row[:2], "苹果", *row[3:])])
            self.assertEqual(
                conn.execute("SELECT name FROM security_master").fetchall(), [("苹果",)]
            )
            conn.row_factory = sqlite3.Row
            with patch.object(master, "get_conn", return_value=conn):
                self.assertEqual(
                    master.search_security_master("aapl", 1)[0]["ts_code"], "AAPL"
                )

    def test_background_sync_single_flight_and_own_connection(self):
        started, finish, completed = (
            threading.Event(),
            threading.Event(),
            threading.Event(),
        )
        real_thread = threading.Thread
        threads = []

        def sync(conn):
            started.set()
            finish.wait(5)

        def make_thread(**kwargs):
            target = kwargs.pop("target")

            def run():
                try:
                    target()
                finally:
                    completed.set()

            thread = real_thread(target=run, **kwargs)
            threads.append(thread)
            return thread

        fake_conn = Mock()
        fake_conn.__enter__ = Mock(return_value=fake_conn)
        fake_conn.__exit__ = Mock(return_value=False)
        with (
            patch.object(master, "_sync_running", False),
            patch.object(master, "_retry_after", 0),
            patch.object(master, "get_conn", return_value=fake_conn) as connect,
            patch.object(
                master, "sync_security_master", side_effect=sync
            ) as synchronize,
            patch.object(master.threading, "Thread", side_effect=make_thread),
        ):
            try:
                master.trigger_security_master_sync()
                self.assertTrue(started.wait(2))
                for _ in range(10):
                    master.trigger_security_master_sync()
                connect.assert_called_once()
                synchronize.assert_called_once_with(fake_conn)
            finally:
                finish.set()
                self.assertTrue(completed.wait(5))
                for thread in threads:
                    thread.join(1)
