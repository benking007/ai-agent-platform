"""主表行到 myfund 四类的映射。不连数据库。"""

from __future__ import annotations

import sqlite3
import unittest
from contextlib import closing

from app import security_master as master
from app.instrument_sync import catalog_row, family_of, master_queries, master_tuple
from app.schema_sqlite import SCHEMA


def _row(**overrides):
    base = {
        "code": "600000",
        "symbol": "600000.SH",
        "market": "SH",
        "name": "浦发银行",
        "instrument_type": "equity",
        "governance_flag": "active",
    }
    base.update(overrides)
    return base


class InstrumentMappingTests(unittest.TestCase):
    def test_queries_follow_requested_family(self):
        self.assertEqual(master_queries(None), [{}])
        self.assertEqual(
            master_queries({"fund"}),
            [{"market": "A", "instrument_type": "etf"}],
        )
        self.assertEqual(master_queries({"us"}), [{"market": "US"}])

    def test_quarantine_and_name_traps_do_not_change_family(self):
        self.assertIsNone(family_of(_row(governance_flag="quarantine")))
        hk_equity = catalog_row(
            _row(
                code="03001",
                symbol="03001.HK",
                market="HK",
                name="恒生ETF",
                instrument_type="equity",
            )
        )
        self.assertEqual(hk_equity["type"], "hk")
        self.assertEqual(hk_equity["instrument_type"], "equity")
        self.assertEqual(hk_equity["exchange"], "HKEX")
        hk_etf = catalog_row(
            _row(
                code="02800",
                market="HK",
                name="盈富基金",
                instrument_type="etf",
                governance_flag="active",
            )
        )
        self.assertEqual((hk_etf["code"], hk_etf["type"], hk_etf["instrument_type"]), ("02800", "hk", "etf"))
        index = catalog_row(
            _row(code="000001", name="上证指数", instrument_type="index")
        )
        self.assertEqual((index["type"], index["instrument_type"]), ("stock", "index"))
        fund = catalog_row(_row(code="510300", instrument_type="etf", name="沪深300ETF"))
        self.assertEqual((fund["type"], fund["exchange"]), ("fund", "SH"))

    def test_us_keeps_blank_venue_and_strips_suffix(self):
        record = master_tuple(
            _row(
                code="BRK.B",
                symbol="BRK.B.US",
                market="US",
                name="伯克希尔",
                name_en="Berkshire",
                instrument_type="equity",
                governance_flag="unclassified",
                exchange="",
            ),
            1,
        )
        self.assertEqual(record[0], "BRK.B")
        self.assertEqual(record[1], "BRK.B")
        self.assertEqual(record[5], "us")
        self.assertEqual(record[8:], ("equity", "unclassified"))
        catalog = catalog_row(
            _row(
                code="AAPL",
                market="US",
                name="苹果",
                instrument_type="equity",
                governance_flag="unclassified",
                exchange="",
            )
        )
        self.assertEqual(catalog["exchange"], "")
        self.assertEqual(catalog["type"], "us")

    def test_sqlite_upsert_stores_profile_columns(self):
        with closing(sqlite3.connect(":memory:")) as conn:
            conn.executescript(SCHEMA)
            row = master_tuple(
                _row(code="510300", instrument_type="etf", name="沪深300ETF"),
                1,
            )
            master._upsert_batch(conn, [row])
            master._upsert_batch(conn, [(*row[:2], "新名称", *row[3:])])
            stored = conn.execute(
                "SELECT name, asset_type, instrument_type, source FROM security_master"
            ).fetchone()
            self.assertEqual(stored, ("新名称", "fund", "etf", "core_instruments"))


if __name__ == "__main__":
    unittest.main()
