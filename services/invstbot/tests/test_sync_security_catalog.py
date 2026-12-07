"""Exchange fund catalog scope, paging and preservation contracts."""

import io
import json
import os
import sqlite3
import unittest
from contextlib import contextmanager, redirect_stdout
from unittest.mock import patch

import httpx
from scripts import sync_security_catalog as catalog


class CatalogFundTests(unittest.TestCase):
    def test_status_exchange_and_contract(self):
        for status in ("L", "I", None, ""):
            for suffix in ("SH", "SZ", "BJ"):
                with self.subTest(status=status, suffix=suffix):
                    row = catalog.map_fund(
                        {
                            "ts_code": f"501018.{suffix}",
                            "name": "南方原油",
                            "status": status,
                        }
                    )
                    self.assertEqual(
                        row,
                        {
                            "code": "501018",
                            "name": "南方原油",
                            "type": "fund",
                            "market": "CN",
                            "exchange": suffix,
                            "kw": "501018南方原油",
                        },
                    )
        self.assertIsNone(catalog.map_fund({"ts_code": "501018.SH", "status": "D"}))
        self.assertIsNone(catalog.map_fund({"ts_code": "000001.OF"}))

    def test_full_page_continues_and_deduplicates(self):
        rows = [
            {"ts_code": f"{500000 + n}.SH", "market": "E", "status": "L"}
            for n in range(1001)
        ]
        rows.append({"ts_code": "000001.OF", "market": "O", "status": "L"})
        rows.append({"ts_code": "510000.SH", "market": "E", "status": "D"})
        with patch.object(catalog, "fetch_all_rows", return_value=rows) as fetch:
            listed = catalog._fetch_listed_funds(None)
        fetch.assert_called_once_with("fund_basic")
        self.assertEqual(len(listed), 1001)
        self.assertTrue(all(row["market"] == "E" for row in listed))

    def test_failed_or_repeated_page_aborts(self):
        from app.open_financedb import OpenFinanceDbError

        with (
            patch.object(
                catalog,
                "fetch_all_rows",
                side_effect=OpenFinanceDbError("cursor expired", error_code="cursor_conflict"),
            ),
            self.assertRaises(RuntimeError),
        ):
            catalog._fetch_listed_funds(None)

    def test_old_route_ifund_response_is_rejected(self):
        rows = [
            {"ts_code": "000001.OF", "market": "O", "status": "L"},
            {"ts_code": "501018.SH", "market": "E", "status": "L"},
        ]
        with patch.object(catalog, "fetch_all_rows", return_value=rows):
            listed = catalog._fetch_listed_funds(None)
        self.assertEqual([row["ts_code"] for row in listed], ["501018.SH"])

    def test_upsert_preserves_other_families_and_existing_ids(self):
        conn = sqlite3.connect(":memory:")
        self.addCleanup(conn.close)
        conn.row_factory = sqlite3.Row
        conn.execute(
            "CREATE TABLE security_catalog (id INTEGER PRIMARY KEY, code TEXT, name TEXT, type TEXT, market TEXT, exchange TEXT, kw TEXT, UNIQUE(code,type))"
        )
        rows = [
            (1, "600000", "保留股票", "stock", "CN", "XSHG", "old"),
            (2, "00700", "腾讯", "hk", "HK", "HKEX", "old"),
            (3, "AAPL", "Apple", "us", "US", "NASDAQ", "old"),
            (4, "501018", "旧名称", "fund", "CN", "SH", "old"),
        ]
        conn.executemany("INSERT INTO security_catalog VALUES (?,?,?,?,?,?,?)", rows)

        @contextmanager
        def connection():
            with conn:
                yield conn

        incoming = [
            catalog.map_cn({"ts_code": "600000.SH", "name": "不同股票名"}),
            catalog.map_fund({"ts_code": "501018.SH", "name": "南方原油"}),
            catalog.map_fund({"ts_code": "160001.SZ", "name": "新 LOF"}),
        ]
        with patch.object(catalog, "get_conn", connection):
            catalog._upsert_many(incoming)
            catalog._upsert_many(incoming)
        updated_stock = (
            1,
            "600000",
            "不同股票名",
            "stock",
            "CN",
            "XSHG",
            "600000不同股票名",
        )
        self.assertEqual(
            [
                tuple(r)
                for r in conn.execute(
                    "SELECT * FROM security_catalog WHERE type != 'fund' ORDER BY id"
                )
            ],
            [updated_stock, rows[1], rows[2]],
        )
        self.assertEqual(
            tuple(
                conn.execute(
                    "SELECT id,name FROM security_catalog WHERE code='501018'"
                ).fetchone()
            ),
            (4, "南方原油"),
        )
        self.assertEqual(
            conn.execute("SELECT COUNT(*) FROM security_catalog").fetchone()[0], 5
        )
        with patch.object(catalog, "get_conn", connection):
            catalog._upsert_many([], delisted_funds=["160001", "600000"])
        self.assertEqual(
            conn.execute(
                "SELECT COUNT(*) FROM security_catalog WHERE code='160001'"
            ).fetchone()[0],
            0,
        )
        self.assertEqual(
            tuple(
                conn.execute(
                    "SELECT * FROM security_catalog WHERE code='600000'"
                ).fetchone()
            ),
            updated_stock,
        )


class MetalCatalogTests(unittest.TestCase):
    def test_fixed_family_is_bilingual_and_idempotent_without_touching_other_rows(self):
        rows = catalog.metal_rows()
        self.assertEqual([r["code"] for r in rows], ["XAUUSD", "XAGUSD"])
        conn = sqlite3.connect(":memory:")
        self.addCleanup(conn.close)
        conn.row_factory = sqlite3.Row
        conn.execute(
            "CREATE TABLE security_catalog (id INTEGER PRIMARY KEY,code TEXT,name TEXT,type TEXT,market TEXT,exchange TEXT,kw TEXT,name_en TEXT, UNIQUE(code,type))"
        )
        conn.execute(
            "INSERT INTO security_catalog VALUES (1,'600000','保留','stock','CN','SH','old',NULL)"
        )

        @contextmanager
        def connection():
            with conn:
                yield conn

        with patch.object(catalog, "get_conn", connection):
            catalog._upsert_many(rows)
            ids = [
                r["id"]
                for r in conn.execute(
                    "SELECT id FROM security_catalog WHERE type='metal'"
                )
            ]
            catalog._upsert_many(rows)
            self.assertEqual(
                ids,
                [
                    r["id"]
                    for r in conn.execute(
                        "SELECT id FROM security_catalog WHERE type='metal'"
                    )
                ],
            )
        self.assertEqual(
            conn.execute("SELECT COUNT(*) FROM security_catalog").fetchone()[0], 3
        )
        self.assertEqual(
            conn.execute("SELECT name FROM security_catalog WHERE id=1").fetchone()[0],
            "保留",
        )
        self.assertEqual(
            conn.execute(
                "SELECT name_en FROM security_catalog WHERE code='XAUUSD'"
            ).fetchone()[0],
            "London Gold",
        )
        for row in rows:
            self.assertEqual(row["market"], "GLOBAL")
            self.assertEqual(row["exchange"], "")
            self.assertIn("london", row["kw"])

    def test_sync_counts_include_both_metals(self):
        output = io.StringIO()
        with (
            patch.object(catalog, "init_db"),
            patch.object(catalog, "_fetch", return_value=[]),
            patch.object(catalog, "_fetch_listed_funds", return_value=[]) as funds,
            patch.object(catalog, "_upsert_many") as upsert,
            redirect_stdout(output),
        ):
            self.assertEqual(catalog.main(), 0)
        stats = json.loads(output.getvalue())
        self.assertEqual(stats["source"], "core_instruments")
        self.assertEqual(stats["metals"], 2)
        self.assertEqual(stats["total"], 2)
        funds.assert_not_called()
        self.assertEqual(upsert.call_args.args[0], catalog.metal_rows())

    def test_master_maps_hk_etf_without_guessing_names(self):
        rows = [
            {
                "code": "02800",
                "market": "HK",
                "name": "盈富基金",
                "instrument_type": "etf",
                "governance_flag": "active",
            },
            {
                "code": "HSI",
                "market": "HK",
                "name": "恒生指数",
                "instrument_type": "index",
                "governance_flag": "active",
            },
            {
                "code": "03001",
                "market": "HK",
                "name": "恒生ETF",
                "instrument_type": "equity",
                "governance_flag": "active",
            },
            {
                "code": "510300",
                "market": "SH",
                "name": "沪深300ETF",
                "instrument_type": "etf",
                "governance_flag": "active",
            },
            {
                "code": "000001",
                "market": "SH",
                "name": "上证指数",
                "instrument_type": "index",
                "governance_flag": "active",
            },
            {
                "code": "AAPL",
                "market": "US",
                "name": "苹果",
                "instrument_type": "equity",
                "governance_flag": "unclassified",
                "exchange": "",
            },
            {
                "code": "09999",
                "market": "HK",
                "name": "隔离",
                "instrument_type": "etf",
                "governance_flag": "quarantine",
            },
        ]
        calls = []

        def fetch(_client, path, params):
            calls.append((path, dict(params)))
            if path.endswith("/instruments") and int(params.get("offset") or 0) == 0:
                return rows
            raise AssertionError(path)

        output = io.StringIO()
        with (
            patch.object(catalog, "init_db"),
            patch.object(catalog, "_fetch", side_effect=fetch),
            patch.object(catalog, "_fetch_listed_funds") as funds,
            patch.object(catalog, "_upsert_many") as upsert,
            redirect_stdout(output),
        ):
            self.assertEqual(catalog.main(), 0)
        funds.assert_not_called()
        self.assertEqual(calls, [(catalog.INSTRUMENTS_PATH, {"limit": 2000, "offset": 0})])
        mapped = upsert.call_args_list[0].args[0]
        by_code = {row["code"]: row for row in mapped}
        self.assertEqual(by_code["02800"]["type"], "hk")
        self.assertEqual(by_code["02800"]["instrument_type"], "etf")
        self.assertEqual(by_code["HSI"]["type"], "hk")
        self.assertEqual(by_code["HSI"]["instrument_type"], "index")
        self.assertEqual(by_code["03001"]["type"], "hk")
        self.assertEqual(by_code["03001"]["instrument_type"], "equity")
        self.assertEqual(by_code["510300"]["type"], "fund")
        self.assertEqual(by_code["510300"]["instrument_type"], "etf")
        self.assertEqual(by_code["000001"]["type"], "stock")
        self.assertEqual(by_code["000001"]["instrument_type"], "index")
        self.assertEqual(by_code["AAPL"]["type"], "us")
        self.assertEqual(by_code["AAPL"]["exchange"], "")
        self.assertNotIn("09999", by_code)
        stats = json.loads(output.getvalue())
        self.assertEqual(stats["source"], "core_instruments")
        self.assertEqual(upsert.call_args_list[0].kwargs["delisted_funds"], [])

    def test_us_master_pages_until_short_page(self):
        seen = []

        def fetch(_client, path, params):
            self.assertTrue(path.endswith("/instruments"))
            offset = int(params["offset"])
            seen.append(offset)
            self.assertEqual(int(params["limit"]), catalog.PAGE_LIMIT)
            if offset == 0:
                return [
                    {
                        "code": f"U{n}",
                        "market": "US",
                        "name": f"N{n}",
                        "instrument_type": "equity",
                        "governance_flag": "unclassified",
                    }
                    for n in range(catalog.PAGE_LIMIT)
                ]
            if offset == catalog.PAGE_LIMIT:
                return [
                    {
                        "code": "TAIL",
                        "market": "US",
                        "name": "尾页",
                        "instrument_type": "equity",
                        "governance_flag": "active",
                        "exchange": "NASDAQ",
                    }
                ]
            raise AssertionError(offset)

        self.assertEqual(catalog.PAGE_LIMIT, 2000)
        client = httpx.Client()
        with (
            patch.object(catalog, "PAGE_LIMIT", 2),
            patch.object(catalog, "_fetch", side_effect=fetch),
        ):
            rows = catalog._load_master_rows(client)
        self.assertEqual(seen, [0, 2])
        self.assertEqual(len(rows), 3)
        self.assertEqual(catalog.map_instrument(rows[-1])["exchange"], "NASDAQ")

    def test_empty_200_does_not_fall_back(self):
        output = io.StringIO()
        with (
            patch.object(catalog, "init_db"),
            patch.object(catalog, "_load_master_rows", return_value=[]),
            patch.object(catalog, "_load_tushare_basic") as fallback,
            patch.object(catalog, "_upsert_many"),
            redirect_stdout(output),
        ):
            self.assertEqual(catalog.main(), 0)
        fallback.assert_not_called()
        self.assertEqual(json.loads(output.getvalue())["source"], "core_instruments")

    def test_first_page_failure_falls_back_and_drops_delisted_funds(self):
        mapped = [catalog.map_cn({"ts_code": "600000.SH", "name": "浦发银行"})]
        funds = [{"ts_code": "510000.SH", "status": "D"}]
        output = io.StringIO()
        with (
            patch.object(catalog, "init_db"),
            patch.object(catalog, "_load_master_rows", return_value=None),
            patch.object(catalog, "_load_tushare_basic", return_value=(mapped, funds)) as basic,
            patch.object(catalog, "_upsert_many") as upsert,
            redirect_stdout(output),
        ):
            self.assertEqual(catalog.main(), 0)
        basic.assert_called_once()
        self.assertEqual(json.loads(output.getvalue())["source"], "tushare_basic")
        self.assertEqual(upsert.call_args_list[0].kwargs["delisted_funds"], ["510000"])

    def test_fetch_sends_fin_data_token(self):
        seen = {}

        def handler(request):
            seen["token"] = request.headers.get("x-fin-data-token")
            return httpx.Response(200, json={"items": [], "source": "core_instruments"})

        client = httpx.Client(transport=httpx.MockTransport(handler))
        with patch.dict(os.environ, {"FIN_DATA_TOKEN": "catalog-token"}):
            rows = catalog._fetch(client, "/api/v1/instruments", {"limit": 1, "offset": 0})
        self.assertEqual(rows, [])
        self.assertEqual(seen["token"], "catalog-token")
