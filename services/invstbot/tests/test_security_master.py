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

    def assert_local_hit_skips_tushare(self, upstream, *, hits: int):
        """本地命中可以读主表名称/粗类，但不能扇出到 Tushare basic。"""
        if hits == 0:
            upstream.assert_not_called()
            return
        self.assertGreaterEqual(upstream.await_count, 1)
        for call in upstream.await_args_list:
            path = call.args[0]
            self.assertTrue(
                str(path).endswith("/instruments"),
                f"local hit must not fan out to {path}",
            )
            self.assertNotIn("tushare", str(path))

    def test_chinese_english_and_suffix_case_insensitive(self):
        self.insert(
            [
                ("600519", "600519.SH", "贵州茅台", "Kweichow Moutai", "A", "stock"),
                ("00700", "00700.HK", "腾讯控股", "Tencent Holdings", "HK", "hk"),
                ("AAPL", "AAPL", "苹果", "Apple Inc.", "US", "us"),
                ("510300", "510300.SH", "沪深300ETF", None, "A", "etf"),
            ]
        )
        for query, expected, name in (
            ("茅台", "600519.SH", "贵州茅台"),
            ("腾讯", "00700.HK", "腾讯控股"),
            ("aapl", "AAPL", "苹果"),
            ("apple", "AAPL", "苹果"),
            ("holdings", "00700.HK", "腾讯控股"),
            ("600519.sh", "600519.SH", "贵州茅台"),
            ("00700", "00700.HK", "腾讯控股"),
            ("ETF", "510300.SH", "沪深300ETF"),
        ):
            with (
                self.subTest(query=query),
                patch.object(
                    proxy,
                    "_proxy_get",
                    new_callable=AsyncMock,
                    return_value={"source": "core_instruments", "items": []},
                ) as upstream,
            ):
                response = self.client.get("/api/search", params={"q": query})
                self.assertEqual(response.status_code, 200)
                data = response.json()
                self.assertEqual(data["source"], "local")
                self.assertEqual(data["q"], query)
                self.assertEqual(data["count"], 1)
                self.assertEqual(data["items"][0]["ts_code"], expected)
                self.assertEqual(data["items"][0]["name"], name)
                self.assertEqual(
                    set(data["items"][0]),
                    {"symbol", "ts_code", "name", "market", "type"},
                )
                self.assert_local_hit_skips_tushare(upstream, hits=1)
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
        with patch.object(
            proxy,
            "_proxy_get",
            new_callable=AsyncMock,
            return_value={"source": "core_instruments", "items": []},
        ) as upstream:
            response = self.client.get(
                "/api/search", params={"q": "aapl", "limit": 50}
            ).json()
            self.assertEqual(
                [r["ts_code"] for r in response["items"]],
                ["AAPL", "AAPLX", "B", "Z", "C", "D"],
            )
            self.assertEqual(response["source"], "local")
            self.assertEqual(response["items"][0]["name"], "Apple")
            self.assert_local_hit_skips_tushare(upstream, hits=len(response["items"]))
            limited = self.client.get(
                "/api/search", params={"q": "aapl", "limit": 3}
            ).json()
        self.assertEqual(limited["count"], 3)
        self.assertEqual(
            [r["ts_code"] for r in limited["items"]], ["AAPL", "AAPLX", "B"]
        )
        self.assertEqual(limited["source"], "local")

    def test_like_metacharacters_are_literal_and_no_match_stays_local(self):
        self.insert([("A", "A", "Rate 100%_!", None, "US", "us")])
        for query, count in (("%_!", 1), ("no match", 0), ("' OR 1=1 --", 0)):
            with (
                self.subTest(query=query),
                patch.object(
                    proxy,
                    "_proxy_get",
                    new_callable=AsyncMock,
                    return_value={"source": "core_instruments", "items": []},
                ) as upstream,
            ):
                data = self.client.get("/api/search", params={"q": query}).json()
                self.assertEqual((data["source"], data["count"]), ("local", count))
                if count:
                    self.assertEqual(data["items"][0]["name"], "Rate 100%_!")
                self.assert_local_hit_skips_tushare(upstream, hits=count)

    def test_empty_catalog_triggers_background_and_falls_back(self):
        with (
            patch.object(
                proxy,
                "_proxy_get",
                new_callable=AsyncMock,
                return_value={"items": []},
            ),
            patch(
                "app.open_masterdata.fetch_point",
                return_value={
                    "items": [
                        {
                            "ts_code": "600519.SH",
                            "symbol": "600519",
                            "name": "贵州茅台",
                            "market": "主板",
                        }
                    ]
                },
            ) as opened,
        ):
            data = self.client.get("/api/search?q=600519").json()
        opened.assert_called()
        self.assertEqual(opened.call_args.args[0], "stock_basic")
        self.assertEqual(opened.call_args.kwargs["code"], "600519.SH")
        self.assertEqual(data["count"], 1)
        self.assertEqual(data["source"], "open_financedb/stock_basic")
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

        def master_rows():
            rows = []
            for n in range(1001):
                code = f"{600000 + n}"
                rows.append(
                    {
                        "code": code,
                        "symbol": f"{code}.SH",
                        "market": "SH",
                        "name": name[0],
                        "instrument_type": "equity",
                        "governance_flag": "active",
                    }
                )
            rows.extend(
                [
                    {
                        "code": "700",
                        "symbol": "00700.HK",
                        "market": "HK",
                        "name": "腾讯控股",
                        "name_en": "Tencent",
                        "instrument_type": "equity",
                        "governance_flag": "active",
                    },
                    {
                        "code": "BRK.B",
                        "symbol": "BRK.B.US",
                        "market": "US",
                        "name": "伯克希尔",
                        "name_en": "Berkshire",
                        "instrument_type": "equity",
                        "governance_flag": "unclassified",
                    },
                    {
                        "code": "510300",
                        "symbol": "510300.SH",
                        "market": "SH",
                        "name": "沪深300ETF",
                        "instrument_type": "etf",
                        "governance_flag": "active",
                    },
                ]
            )
            return rows

        class Chunked(httpx.SyncByteStream):
            def __iter__(self):
                encoded = json.dumps(
                    {"source": "core_instruments", "items": master_rows()},
                    ensure_ascii=False,
                ).encode()
                for offset in range(0, len(encoded), 7):
                    yield encoded[offset : offset + 7]

        def handler(request):
            requests.append(request)
            self.assertTrue(request.url.path.endswith("/api/v1/instruments"))
            self.assertEqual(request.url.params["limit"], "2000")
            self.assertNotIn("market", request.url.params)
            self.assertEqual(request.headers["x-fin-data-token"], "sync-token")
            return httpx.Response(200, stream=Chunked())

        batches = []
        real_upsert = master._upsert_batch

        def upsert(conn, rows):
            batches.append(len(rows))
            return real_upsert(conn, rows)

        with (
            get_conn() as conn,
            patch.dict(os.environ, {"FIN_DATA_TOKEN": "sync-token"}),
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
            us = dict(
                conn.execute(
                    "SELECT ts_code, asset_type, governance_flag FROM security_master "
                    "WHERE symbol='BRK.B'"
                ).fetchone()
            )
            self.assertEqual(
                (us["ts_code"], us["asset_type"], us["governance_flag"]),
                ("BRK.B", "us", "unclassified"),
            )
            etf = dict(
                conn.execute(
                    "SELECT asset_type, instrument_type, source FROM security_master "
                    "WHERE ts_code='510300.SH'"
                ).fetchone()
            )
            self.assertEqual(
                (etf["asset_type"], etf["instrument_type"], etf["source"]),
                ("fund", "etf", "core_instruments"),
            )
        self.assertEqual(first, second)
        self.assertEqual(
            first,
            {
                "stock": 1001,
                "hk": 1,
                "us": 1,
                "fund": 1,
                "metal": 2,
                "errors": {},
                "source": "core_instruments",
            },
        )
        self.assertEqual(batches, [2, 500, 500, 4] * 2)
        self.assertTrue(
            all(request.url.path.endswith("/api/v1/instruments") for request in requests)
        )

    def test_fund_status_source_and_fund_only_sync(self):
        def handler(request):
            self.assertTrue(request.url.path.endswith("/api/v1/instruments"))
            self.assertEqual(request.url.params["market"], "A")
            self.assertEqual(request.url.params["instrument_type"], "etf")
            self.assertEqual(request.url.params["limit"], "2000")
            return httpx.Response(
                200,
                json={
                    "source": "core_instruments",
                    "items": [
                        {
                            "code": "501018",
                            "symbol": "501018.SH",
                            "market": "SH",
                            "name": "南方原油",
                            "instrument_type": "etf",
                            "governance_flag": "active",
                        },
                        {
                            "code": "160001",
                            "symbol": "160001.SZ",
                            "market": "SZ",
                            "name": "南方积配",
                            "instrument_type": "etf",
                            "governance_flag": "active",
                        },
                        {
                            "code": "500001",
                            "symbol": "500001.BJ",
                            "market": "BJ",
                            "name": "北交 ETF",
                            "instrument_type": "etf",
                            "governance_flag": "unclassified",
                        },
                        {
                            "code": "500002",
                            "symbol": "500002.SH",
                            "market": "SH",
                            "name": "另一只",
                            "instrument_type": "etf",
                            "governance_flag": "active",
                        },
                        {
                            "code": "09999",
                            "market": "HK",
                            "name": "隔离",
                            "instrument_type": "etf",
                            "governance_flag": "quarantine",
                        },
                        {
                            "code": "600000",
                            "symbol": "600000.SH",
                            "market": "SH",
                            "name": "不是基金",
                            "instrument_type": "equity",
                            "governance_flag": "active",
                        },
                    ],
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
            self.assertEqual(stats["source"], "core_instruments")
            self.assertEqual(stats["errors"], {})
            rows = {
                r["ts_code"]: dict(r)
                for r in conn.execute("SELECT * FROM security_master").fetchall()
            }
            self.assertEqual(rows["501018.SH"]["source"], "core_instruments")
            self.assertEqual(rows["501018.SH"]["asset_type"], "fund")
            self.assertEqual(rows["501018.SH"]["instrument_type"], "etf")
            self.assertEqual(rows["501018.SH"]["market"], "A")
            self.assertEqual(rows["600001.SH"]["updated_at"], 1)
            self.assertEqual(rows["510001.SH"]["source"], "tushare/etf/basic")
            self.assertNotIn("09999.HK", rows)

    def test_fund_basic_is_only_the_fallback(self):
        def handler(request):
            if request.url.path.endswith("/instruments"):
                return httpx.Response(404)
            raise AssertionError(request.url.path)

        rows = [
            {"ts_code": "501018.SH", "name": "南方原油", "status": "L", "market": "E"},
            {"ts_code": "510000.SH", "status": "D", "market": "E"},
            {"ts_code": "000001.OF", "market": "O", "status": "L"},
        ]
        with get_conn() as conn:
            client = httpx.Client(
                transport=httpx.MockTransport(handler), base_url="http://test"
            )
            with (
                patch.object(master.httpx, "Client", return_value=client),
                patch.object(master, "fetch_all_rows", return_value=rows) as fetch,
            ):
                stats = master.sync_security_master(conn, kinds={"fund"})
            fetch.assert_called_once_with("fund_basic")
            self.assertEqual(stats["source"], "tushare_basic")
            self.assertEqual(stats["fund"], 1)
            row = dict(
                conn.execute(
                    "SELECT asset_type, source FROM security_master WHERE ts_code='501018.SH'"
                ).fetchone()
            )
            self.assertEqual(
                (row["asset_type"], row["source"]),
                ("fund", "open_financedb/fund_basic"),
            )

    def test_fund_paginates_after_full_page(self):
        offsets = []

        def handler(request):
            self.assertTrue(request.url.path.endswith("/api/v1/instruments"))
            offset = int(request.url.params.get("offset", 0))
            offsets.append(offset)
            self.assertEqual(request.url.params["limit"], "2000")
            rows = [
                {
                    "code": f"{500000 + n}",
                    "symbol": f"{500000 + n}.SH",
                    "market": "SH",
                    "name": "ETF",
                    "instrument_type": "etf",
                    "governance_flag": "active",
                }
                for n in range(offset, min(offset + 2000, 2001))
            ]
            return httpx.Response(
                200, json={"source": "core_instruments", "items": rows}
            )

        with get_conn() as conn, patch.object(master, "_upsert_batch"):
            stats = self.run_sync(handler, conn)
        self.assertEqual(offsets, [0, 2000])
        self.assertEqual(stats["fund"], 2001)
        self.assertEqual(stats["source"], "core_instruments")
        self.assertEqual(stats["errors"], {})

    def test_us_uses_real_pagination(self):
        offsets = []

        def handler(request):
            self.assertTrue(request.url.path.endswith("/api/v1/instruments"))
            self.assertEqual(request.url.params["market"], "US")
            self.assertEqual(request.url.params["limit"], "2000")
            self.assertNotIn("page_limit", request.url.params)
            offset = int(request.url.params.get("offset", 0))
            offsets.append(offset)
            rows = [
                {
                    "code": f"T{n}",
                    "market": "US",
                    "name": "US stock",
                    "instrument_type": "equity",
                    "governance_flag": "unclassified",
                }
                for n in range(offset, min(offset + 2000, 2001))
            ]
            return httpx.Response(
                200, json={"source": "core_instruments", "items": rows}
            )

        with get_conn() as conn:
            client = httpx.Client(
                transport=httpx.MockTransport(handler), base_url="http://fin-data.test"
            )
            with patch.object(master.httpx, "Client", return_value=client):
                stats = master.sync_security_master(conn, kinds={"us"})
        self.assertEqual(stats["us"], 2001)
        self.assertEqual(stats["source"], "core_instruments")
        self.assertEqual(offsets, [0, 2000])
        self.assertNotIn("metal", stats)

    def test_empty_master_page_does_not_fall_back(self):
        paths = []

        def handler(request):
            paths.append(request.url.path)
            return httpx.Response(
                200, json={"source": "core_instruments", "items": []}
            )

        with get_conn() as conn:
            stats = self.run_sync(handler, conn)
        self.assertEqual(paths, ["/api/v1/instruments"])
        self.assertEqual(stats["source"], "core_instruments")
        self.assertEqual(stats["stock"], 0)
        self.assertEqual(stats["us"], 0)

    def test_source_failure_preserves_existing_data_and_continues(self):
        def handler(request):
            if request.url.path.endswith("/instruments"):
                return httpx.Response(503)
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
        self.assertEqual(stats["source"], "tushare_basic")

    def test_truncated_stream_keeps_committed_batches(self):
        def handler(request):
            self.assertTrue(request.url.path.endswith("/api/v1/instruments"))
            rows = [
                {
                    "code": f"{600000 + n}",
                    "symbol": f"{600000 + n}.SH",
                    "market": "SH",
                    "name": "样本",
                    "instrument_type": "equity",
                    "governance_flag": "active",
                }
                for n in range(501)
            ]
            return httpx.Response(
                200,
                content=json.dumps(
                    {"source": "core_instruments", "items": rows}
                )[:-4].encode(),
            )

        with get_conn() as conn:
            stats = self.run_sync(handler, conn)
            self.assertEqual(
                conn.execute("SELECT COUNT(*) FROM security_master").fetchone()[0], 502
            )
        self.assertIn("instruments", stats["errors"])
        self.assertEqual(stats["source"], "core_instruments")
        self.assertNotIn("stock", stats["errors"])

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
