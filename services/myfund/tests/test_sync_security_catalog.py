"""Exchange fund catalog scope, paging and preservation contracts."""

import io
import json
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
        first = [{"ts_code": f"{500000 + n}.SH"} for n in range(15000)]
        with patch.object(
            catalog,
            "_fetch",
            side_effect=[first, [first[-1], {"ts_code": "160001.SZ"}]],
        ) as fetch:
            rows = catalog._fetch_listed_funds(None)
        self.assertEqual(len(rows), 15001)
        self.assertEqual(
            fetch.call_args_list[0].args[2],
            {"source": "tushare", "market": "E", "limit": 15000},
        )
        self.assertEqual(fetch.call_args_list[1].args[2]["offset"], 15000)

    def test_failed_or_repeated_page_aborts(self):
        first = [{"ts_code": "501018.SH"}] * 15000
        for pages in ([first, None], [first, first]):
            with (
                patch.object(catalog, "_fetch", side_effect=pages),
                self.assertRaises(RuntimeError),
            ):
                catalog._fetch_listed_funds(None)

    def test_old_route_ifund_response_is_rejected(self):
        client = httpx.Client(
            transport=httpx.MockTransport(
                lambda _: httpx.Response(
                    200,
                    json={
                        "items": [{"ts_code": "000001.OF"}],
                        "meta": {"source": "ifund"},
                    },
                )
            )
        )
        with client, self.assertRaises(RuntimeError):
            catalog._fetch_listed_funds(client)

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
        self.assertEqual(
            [
                tuple(r)
                for r in conn.execute(
                    "SELECT * FROM security_catalog WHERE type != 'fund' ORDER BY id"
                )
            ],
            rows[:3],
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
            rows[0],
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
            patch.object(catalog, "_fetch_listed_funds", return_value=[]),
            patch.object(catalog, "_upsert_many") as upsert,
            redirect_stdout(output),
        ):
            self.assertEqual(catalog.main(), 0)
        stats = json.loads(output.getvalue())
        self.assertEqual(stats["metals"], 2)
        self.assertEqual(stats["total"], 2)
        self.assertEqual(upsert.call_args.args[0], catalog.metal_rows())
