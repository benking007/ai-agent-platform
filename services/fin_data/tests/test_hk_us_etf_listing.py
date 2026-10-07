# -*- coding: utf-8 -*-
"""港交所列表与 Nasdaq 目录写入 ETF 主数据。不连生产库。"""

from __future__ import annotations

import inspect
import io
import sqlite3
from zipfile import ZIP_STORED, ZipFile

from core.db_connection import get_connection as open_connection
from core.hk_product_master import explicit_product_kind, plan_hk_equity_master
from core.hkex_securities_list import (
    ETF_SUBCATEGORIES,
    HKEX_LIST_HEADERS,
    HKEX_LIST_SOURCE,
    map_hkex_currency,
    parse_hkex_list_grid,
)
from core.nasdaq_etf_catalog import parse_symbol_directory, plan_us_etf_master
from core.us_product_master import (
    US_DAILY_ADJ_EXCHANGES,
    normalize_us_basic_row,
    plan_us_master,
)
from crawl.crawl_hk_etf_index import (
    parse_hkex_xlsx_bytes,
    run_hk_etf_index,
    run_hkex_etf_list,
)
from crawl.crawl_us_etf import run_us_etf
from cron.cron_store import BUILTIN_CRON_TASKS, SOURCE_COMMANDS
from jobs import sync_runtime
from jobs.sync_definitions import SYNC_DEFINITIONS, seed_sync_definitions, validate_definition

NASDAQ_HEADER = (
    "Symbol|Security Name|Market Category|Test Issue|Financial Status|"
    "Round Lot Size|ETF|NextShares"
)
OTHER_HEADER = (
    "ACT Symbol|Security Name|Exchange|CQS Symbol|ETF|Round Lot Size|"
    "Test Issue|NASDAQ Symbol"
)

NASDAQ_TEXT = "\n".join(
    [
        NASDAQ_HEADER,
        "QQQ|Invesco QQQ Trust|Q|N|N|100|Y|N",
        "TEST|Test Issue ETF|G|Y|N|100|Y|N",
        "AAPL|Apple Inc|Q|N|N|100|N|N",
        "123456|Digit ETF|S|N|N|100|Y|N",
        "ONEQ|Fidelity Nasdaq|G|N|N|100|Y|N",
        "File Creation Time: 10012026120000|",
    ]
)
OTHER_TEXT = "\n".join(
    [
        OTHER_HEADER,
        "SPY|SPDR S&P 500|P|SPY|Y|100|N|SPY",
        "DIA|SPDR Dow|N|DIA|Y|100|N|DIA",
        "BIL|Bond ETF|Z|BIL|Y|100|N|BIL",
        "IEXY|IEX ETF|V|IEXY|Y|100|N|IEXY",
        "AMX|Amex ETF|A|AMX|Y|100|N|AMX",
        "OILT|Oil ETF|F|OILT|Y|100|N|OILT",
        "TXS|Unmapped ETF|F|TXS|Y|100|N|TXS",
        "MTEST|M test|M|MTEST|Y|100|Y|MTEST",
        "File Creation Time: 10012026120000|",
    ]
)

CORE_DDL = """
CREATE TABLE core_instruments (
  id INTEGER PRIMARY KEY,
  symbol TEXT NOT NULL,
  code TEXT NOT NULL,
  market TEXT NOT NULL,
  exchange TEXT,
  name TEXT,
  name_en TEXT,
  list_status TEXT,
  list_date TEXT,
  delist_date TEXT,
  currency TEXT,
  is_index INTEGER NOT NULL DEFAULT 0,
  source_priority TEXT,
  instrument_type TEXT,
  governance_flag TEXT NOT NULL DEFAULT 'active',
  asset_type TEXT,
  UNIQUE(symbol),
  UNIQUE(code, market)
);
CREATE TABLE hk_etf_basic (
  ts_code TEXT PRIMARY KEY,
  symbol TEXT,
  name TEXT,
  enname TEXT,
  fullname TEXT,
  classify TEXT,
  exchange TEXT,
  exchange_source TEXT,
  list_status TEXT,
  list_status_source TEXT,
  list_date TEXT,
  delist_date TEXT,
  curr_type TEXT,
  instrument_type TEXT,
  classify_gap TEXT,
  source_api TEXT,
  accepted INTEGER NOT NULL DEFAULT 0,
  ingest_batch TEXT,
  ingest_complete INTEGER NOT NULL DEFAULT 0,
  cached_at TEXT
);
CREATE TABLE hk_index_basic (
  symbol TEXT PRIMARY KEY,
  ts_code TEXT,
  name TEXT,
  fullname TEXT,
  market_raw TEXT,
  publisher TEXT,
  category TEXT,
  exchange TEXT,
  exchange_source TEXT,
  list_status TEXT,
  list_status_source TEXT,
  list_date TEXT,
  delist_date TEXT,
  instrument_type TEXT,
  classify_gap TEXT,
  source_api TEXT,
  coverage TEXT,
  accepted INTEGER NOT NULL DEFAULT 0,
  ingest_batch TEXT,
  ingest_complete INTEGER NOT NULL DEFAULT 0,
  cached_at TEXT
);
CREATE TABLE hk_basic (
  ts_code TEXT PRIMARY KEY,
  name TEXT,
  enname TEXT,
  list_date TEXT,
  market TEXT
);
CREATE TABLE us_etf_basic (
  ts_code TEXT PRIMARY KEY,
  symbol TEXT,
  name TEXT,
  enname TEXT,
  etf_flag TEXT,
  test_issue TEXT,
  exchange TEXT,
  exchange_raw TEXT,
  exchange_source TEXT,
  list_status TEXT,
  list_status_source TEXT,
  instrument_type TEXT,
  classify_gap TEXT,
  source_file TEXT,
  accepted INTEGER NOT NULL DEFAULT 0,
  ingest_batch TEXT,
  ingest_complete INTEGER NOT NULL DEFAULT 0,
  cached_at TEXT
);
CREATE TABLE us_basic (
  ts_code TEXT PRIMARY KEY,
  ingest_complete INTEGER NOT NULL DEFAULT 0
);
"""


def _xlsx(rows: list[dict], *, headers: tuple[str, ...] = HKEX_LIST_HEADERS) -> bytes:
    from openpyxl import Workbook

    book = Workbook()
    sheet = book.active
    sheet.title = "ListOfSecurities"
    sheet.append(["List of Securities"])
    sheet.append(["Updated as at 02/10/2026"])
    sheet.append(list(headers))
    for row in rows:
        full = [None] * len(headers)
        for key, value in row.items():
            full[headers.index(key)] = value
        sheet.append(full)
    buffer = io.BytesIO()
    book.save(buffer)
    return buffer.getvalue()


def _listing_rows() -> list[dict]:
    return [
        {
            "Stock Code": 2800,
            "Name of Securities": "TRACKER FUND",
            "Category": "Exchange Traded Products",
            "Sub-Category": "Exchange Traded Funds",
            "Trading Currency": "HKD",
        },
        {
            "Stock Code": "07200",
            "Name of Securities": "FL2 CSOP HSI",
            "Category": "Exchange Traded Products",
            "Sub-Category": "Leveraged and Inverse",
            "Trading Currency": "RMB",
            "RMB Counter": "Y",
        },
        {
            "Stock Code": "00700",
            "Name of Securities": "TENCENT ETF LOOKALIKE",
            "Category": "Equity",
            "Sub-Category": "Equity Securities (Main Board)",
            "Trading Currency": "HKD",
        },
        {
            "Stock Code": "00823",
            "Name of Securities": "LINK REIT",
            "Category": "Real Estate Investment Trusts",
            "Sub-Category": "Real Estate Investment Trusts",
            "Trading Currency": "HKD",
        },
        {
            "Stock Code": "09999",
            "Name of Securities": "NOT ON LIST",
            "Category": "Equity",
            "Sub-Category": "Equity Securities (Main Board)",
            "Trading Currency": "HKD",
        },
    ]


def _seed(path: str) -> None:
    conn = sqlite3.connect(path)
    conn.executescript(CORE_DDL)
    conn.executemany(
        "INSERT INTO core_instruments "
        "(id,symbol,code,market,exchange,name,name_en,list_status,currency,"
        "instrument_type,governance_flag,is_index,asset_type) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
        [
            (1, "00700.HK", "00700", "HK", "HKEX", "腾讯", None, "L", "HKD", "equity", "active", 0, "EQUITY"),
            (2, "02800.HK", "02800", "HK", "HKEX", "盈富基金", None, "L", "HKD", "equity", "active", 0, "EQUITY"),
            (3, "09999.HK", "09999", "HK", "HKEX", "旧ETF", None, "L", "HKD", "etf", "active", 0, "ETF"),
            (4, "QQQ.US", "QQQ", "US", "NYSE", "旧QQQ", None, "L", "USD", "equity", "active", 0, "EQUITY"),
            (5, "SPY.US", "SPY", "US", None, "旧SPY", None, "L", "USD", "etf", "active", 0, "ETF"),
            (6, "AAPL.US", "AAPL", "US", "NASDAQ", "苹果", None, "L", "USD", "equity", "active", 0, "EQUITY"),
            (7, "OLD.US", "OLD", "US", "NASDAQ", "旧股票", None, "L", "USD", "equity", "active", 0, "EQUITY"),
        ],
    )
    conn.execute(
        "INSERT INTO hk_basic (ts_code,name,enname,list_date,market) VALUES (?,?,?,?,?)",
        ("02800.HK", "盈富基金", "TRACKER FUND OF HONG KONG", "19991112", "主板"),
    )
    conn.execute("INSERT INTO us_basic (ts_code, ingest_complete) VALUES ('AAPL', 1)")
    conn.commit()
    conn.close()


def _core(path: str) -> dict[str, dict]:
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    rows = {row["symbol"]: dict(row) for row in conn.execute("SELECT * FROM core_instruments")}
    conn.close()
    return rows


def _count(path: str) -> int:
    conn = sqlite3.connect(path)
    count = conn.execute("SELECT COUNT(*) FROM core_instruments").fetchone()[0]
    conn.close()
    return count


def test_closed_category_map_ignores_names_and_code_ranges():
    assert explicit_product_kind(
        {
            "Category": "Exchange Traded Products",
            "Sub-Category": "Exchange Traded Funds",
            "name": "TRACKER FUND",
        }
    ) is None
    parsed = parse_hkex_list_grid(
        [
            ["List of Securities"],
            list(HKEX_LIST_HEADERS),
            *_grid_rows(_listing_rows()),
            _grid_row(
                {
                    "Stock Code": "03010",
                    "Name of Securities": "LEVERAGED ALIAS",
                    "Category": "Exchange Traded Products",
                    "Sub-Category": "Leveraged & Inverse",
                    "Trading Currency": "HKD",
                }
            ),
        ]
    )
    assert parsed["status"] == "ok"
    symbols = {row["symbol"] for row in parsed["rows"] if row["accepted"]}
    assert symbols == {"02800.HK", "07200.HK"}
    by_symbol = {row["symbol"]: row for row in parsed["rows"]}
    assert by_symbol["02800.HK"]["classify"] == "Exchange Traded Funds"
    assert by_symbol["07200.HK"]["classify"] == "Leveraged and Inverse"
    assert by_symbol["07200.HK"]["instrument_type"] == "etf"
    assert by_symbol["07200.HK"]["curr_type"] == "CNY"
    assert "03010.HK" not in symbols
    assert "00700.HK" not in symbols
    assert map_hkex_currency("RMB") == "CNY"
    assert map_hkex_currency("XXX") is None
    assert ETF_SUBCATEGORIES == frozenset({"Exchange Traded Funds", "Leveraged and Inverse"})


def _grid_row(row: dict) -> list:
    full = [None] * len(HKEX_LIST_HEADERS)
    for key, value in row.items():
        full[HKEX_LIST_HEADERS.index(key)] = value
    return full


def _grid_rows(rows: list[dict]) -> list[list]:
    return [_grid_row(row) for row in rows]


def test_hkex_header_with_multiline_spread_table():
    headers = list(HKEX_LIST_HEADERS)
    headers[headers.index("Spread Table")] = (
        "Spread Table\n1 = Part A\n3 = Part B\n5 = Part D\n4 & 6 = Part E"
    )
    rows = _listing_rows()
    rows[0]["Name of Securities"] = "TRACKER FUND\nOF HONG KONG"
    data = _grid_rows(rows)
    parsed = parse_hkex_list_grid([[None], [*headers, None], *data])

    assert parsed["status"] == "ok"
    assert parsed["qualified"] == 2
    assert {row["symbol"] for row in parsed["rows"]} == {"02800.HK", "07200.HK"}
    assert parsed["rows"][0]["enname"] == "TRACKER FUND\nOF HONG KONG"
    assert parsed == parse_hkex_list_grid([list(HKEX_LIST_HEADERS), *data])


def test_hkex_xlsx_recovers_rows_with_truncated_dimension():
    from openpyxl import load_workbook

    rows = [_listing_rows()[2]] * 1000 + _listing_rows()
    buffer = io.BytesIO()
    # Keep the actual worksheet large enough to trigger the size guard.
    with ZipFile(io.BytesIO(_xlsx(rows))) as source, ZipFile(
        buffer, "w", compression=ZIP_STORED
    ) as target:
        for name in source.namelist():
            content = source.read(name)
            if name == "xl/worksheets/sheet1.xml":
                # openpyxl 3.1 有的版本在自闭合标签前加空格。
                compact = b'<dimension ref="A1:R1008"/>'
                spaced = b'<dimension ref="A1:R1008" />'
                assert compact in content or spaced in content
                if compact in content:
                    content = content.replace(compact, b'<dimension ref="A1:R8"/>', 1)
                else:
                    content = content.replace(spaced, b'<dimension ref="A1:R8" />', 1)
            target.writestr(name, content)
    payload = buffer.getvalue()
    assert len(payload) > 200_000

    workbook = load_workbook(io.BytesIO(payload), read_only=True, data_only=True)
    try:
        assert workbook.active.max_row == 8
        assert len(list(workbook.active.iter_rows(values_only=True))) == 8
    finally:
        workbook.close()

    parsed = parse_hkex_xlsx_bytes(payload)
    assert parsed["status"] == "ok"
    assert parsed["data_rows"] == 1005
    assert parsed["qualified"] == 2
    assert {row["symbol"] for row in parsed["rows"]} == {"02800.HK", "07200.HK"}


def test_header_mismatch_and_empty_etf_do_not_write_master(tmp_path):
    path = str(tmp_path / "hk.db")
    _seed(path)
    before = _count(path)
    bad = _xlsx(
        [{"Stock Code": "02800", "Name of Securities": "TRACKER FUND"}],
        headers=("Stock Code", "Name of Securities"),
    )
    summary = run_hkex_etf_list(db_path=path, xlsx_bytes=bad, min_sheet_rows=1, min_etf_rows=1)
    assert summary["ok"] is False
    assert summary["status"] == "header_mismatch"
    assert summary["fetched"] == 0
    assert summary["wrote_master"] is False
    assert summary["deleted"] == 0
    assert _core(path)["02800.HK"]["instrument_type"] == "equity"
    assert _count(path) == before

    equities = _xlsx(
        [
            {
                "Stock Code": "00700",
                "Name of Securities": "TENCENT",
                "Category": "Equity",
                "Sub-Category": "Equity Securities (Main Board)",
                "Trading Currency": "HKD",
            }
        ]
    )
    empty = run_hkex_etf_list(
        db_path=path, xlsx_bytes=equities, min_sheet_rows=1, min_etf_rows=1
    )
    assert empty["status"] == "no_qualified_rows"
    assert empty["fetched"] == 0
    assert empty["wrote_master"] is False
    assert _core(path)["02800.HK"]["instrument_type"] == "equity"
    assert _count(path) == before

    short = run_hkex_etf_list(db_path=path, xlsx_bytes=_xlsx(_listing_rows()), min_sheet_rows=1000)
    assert short["status"] == "short_file"
    assert short["fetched"] == 0
    assert short["wrote_master"] is False
    assert _core(path)["QQQ.US"]["instrument_type"] == "equity"


def test_hkex_reclassifies_equity_and_stock_job_does_not_flip_back(tmp_path):
    path = str(tmp_path / "hk.db")
    _seed(path)
    summary = run_hkex_etf_list(
        db_path=path,
        xlsx_bytes=_xlsx(_listing_rows()),
        min_sheet_rows=1,
        min_etf_rows=2,
    )
    assert summary["ok"] is True
    assert summary["deleted"] == 0
    assert summary["qualified"] > 0
    assert summary["fetched"] == summary["qualified"]
    assert sync_runtime._fetched_count(summary) == summary["qualified"]
    assert summary["etf_reconcile_applied"] is True
    assert summary["index_reconcile_applied"] is False
    core = _core(path)
    tracker = core["02800.HK"]
    assert tracker["instrument_type"] == "etf"
    assert tracker["asset_type"] == "ETF"
    assert tracker["exchange"] == "HKEX"
    assert tracker["governance_flag"] == "active"
    assert tracker["name"] == "盈富基金"
    assert tracker["name_en"] == "TRACKER FUND"
    assert tracker["list_date"] == "1999-11-12"
    assert tracker["is_index"] == 0
    leveraged = core["07200.HK"]
    assert leveraged["instrument_type"] == "etf"
    assert leveraged["currency"] == "CNY"
    # hk_basic 没有 07200，主表 name 用港交所英文短名，不再留空。
    assert leveraged["name"] == "FL2 CSOP HSI"
    assert leveraged["name_en"] == "FL2 CSOP HSI"
    assert core["00700.HK"]["instrument_type"] == "equity"
    assert core["00700.HK"]["governance_flag"] == "active"
    assert core["09999.HK"]["instrument_type"] == "other"
    assert core["09999.HK"]["governance_flag"] == "unclassified"
    assert core["QQQ.US"]["instrument_type"] == "equity"
    assert core["SPY.US"]["instrument_type"] == "etf"
    assert _count(path) == 8

    conn = open_connection(path)
    try:
        cur = conn.cursor()
        cur.execute("SELECT * FROM hk_etf_basic WHERE ts_code='02800'")
        mirror = dict(cur.fetchone())
    finally:
        conn.close()
    assert mirror["source_api"] == HKEX_LIST_SOURCE
    assert mirror["classify"] == "Exchange Traded Funds"
    assert mirror["exchange_source"] == HKEX_LIST_SOURCE
    assert mirror["ingest_complete"] == 1

    equity_plan = plan_hk_equity_master(
        [{"ts_code": "02800.HK", "name": "盈富基金", "market": "主板", "list_status": "L"}],
        [
            {
                "id": 2,
                "symbol": "02800.HK",
                "code": "02800",
                "market": "HK",
                "exchange": "HKEX",
                "name": "盈富基金",
                "instrument_type": "etf",
                "governance_flag": "active",
                "is_index": 0,
                "asset_type": "ETF",
            }
        ],
        statuses_covered=("L", "D", "P"),
        min_listed_rows=1,
    )
    assert equity_plan["stats"]["etf_preserved"] == 1
    assert equity_plan["updates"] == []
    assert equity_plan["inserts"] == []

    replay = run_hk_etf_index(db_path=path, apply_only=True, min_etf_rows=2, min_index_rows=8)
    assert replay["deleted"] == 0
    assert _core(path)["02800.HK"]["instrument_type"] == "etf"


def test_missing_hk_basic_still_writes_listing(tmp_path):
    path = str(tmp_path / "no-basic.db")
    _seed(path)
    conn = sqlite3.connect(path)
    conn.execute("DROP TABLE hk_basic")
    conn.commit()
    conn.close()
    summary = run_hkex_etf_list(
        db_path=path,
        xlsx_bytes=_xlsx(_listing_rows()),
        min_sheet_rows=1,
        min_etf_rows=30,
    )
    assert summary["ok"] is True
    assert summary["deleted"] == 0
    tracker = _core(path)["02800.HK"]
    assert tracker["instrument_type"] == "etf"
    assert tracker["name_en"] == "TRACKER FUND"
    assert tracker["name"] == "盈富基金"
    leveraged = _core(path)["07200.HK"]
    assert leveraged["name"] == "FL2 CSOP HSI"
    assert leveraged["name_en"] == "FL2 CSOP HSI"


def test_hk_reconcile_stays_inside_hk_etf_when_below_min(tmp_path):
    path = str(tmp_path / "partial.db")
    _seed(path)
    summary = run_hkex_etf_list(
        db_path=path,
        xlsx_bytes=_xlsx(_listing_rows()),
        min_sheet_rows=1,
        min_etf_rows=30,
    )
    assert summary["ok"] is True
    assert summary["fetched"] == summary["qualified"]
    assert summary["fetched"] > 0
    assert summary["etf_reconcile_applied"] is False
    assert summary["etf_reconcile_blocked"] == "below_min_rows"
    core = _core(path)
    assert core["02800.HK"]["instrument_type"] == "etf"
    assert core["09999.HK"]["instrument_type"] == "etf"
    assert core["09999.HK"]["governance_flag"] == "active"
    assert core["00700.HK"]["instrument_type"] == "equity"


def test_nasdaq_catalog_maps_legend_and_leaves_f_m_unclassified(tmp_path):
    nasdaq = parse_symbol_directory(NASDAQ_TEXT, "nasdaqlisted")
    other = parse_symbol_directory(OTHER_TEXT, "otherlisted")
    assert nasdaq["status"] == "ok" and nasdaq["complete"] is True
    assert other["complete"] is True
    assert nasdaq["skipped_test"] == 1
    assert nasdaq["skipped_digit"] == 1
    assert nasdaq["skipped_not_etf"] == 1
    symbols = {row["symbol"]: row for row in [*nasdaq["rows"], *other["rows"]]}
    assert "TEST.US" not in symbols
    assert "123456.US" not in symbols
    assert "AAPL.US" not in symbols
    assert "MTEST.US" not in symbols
    assert symbols["QQQ.US"]["exchange"] == "NASDAQ"
    assert symbols["QQQ.US"]["exchange_source"] == "nasdaq_trader"
    assert symbols["SPY.US"]["exchange"] == "NYSEARCA"
    assert symbols["DIA.US"]["exchange"] == "NYSE"
    assert symbols["BIL.US"]["exchange"] == "BATS"
    assert symbols["IEXY.US"]["exchange"] == "IEX"
    assert symbols["AMX.US"]["exchange"] == "AMEX"
    assert symbols["OILT.US"]["exchange"] is None
    assert symbols["OILT.US"]["exchange_raw"] == "F"
    assert symbols["OILT.US"]["governance_flag"] == "unclassified"
    assert symbols["OILT.US"]["instrument_type"] == "etf"
    assert "NASDAQ" != symbols["OILT.US"]["exchange"]
    assert US_DAILY_ADJ_EXCHANGES == (("NAS", "NASDAQ"), ("NYS", "NYSE"), ("OTC", "OTC"))
    pink = plan_us_etf_master(
        [
            {
                "symbol": "PINK.US",
                "code": "PINK",
                "accepted": 1,
                "exchange": "OTC",
                "name": "Pink ETF",
                "enname": "Pink ETF",
                "name_core": "Pink ETF",
                "enname_core": "Pink ETF",
                "instrument_type": "etf",
                "list_status": "L",
            }
        ],
        [],
        ingest_complete=True,
        previously_owned=[],
        min_rows=1,
    )
    assert pink["inserts"][0]["exchange"] == "OTC"
    assert pink["inserts"][0]["governance_flag"] == "unclassified"
    assert pink["inserts"][0]["instrument_type"] == "etf"

    path = str(tmp_path / "us.db")
    _seed(path)
    before_us_basic = sqlite3.connect(path).execute("SELECT ingest_complete FROM us_basic").fetchone()[0]
    summary = run_us_etf(
        db_path=path,
        nasdaq_text=NASDAQ_TEXT,
        other_text=OTHER_TEXT,
        min_rows=2,
    )
    assert summary["ok"] is True
    assert summary["deleted"] == 0
    assert summary["reconcile_applied"] is True
    assert summary["qualified"] > 0
    assert summary["fetched"] == summary["qualified"]
    assert sync_runtime._fetched_count(summary) == summary["qualified"]
    assert sqlite3.connect(path).execute("SELECT ingest_complete FROM us_basic").fetchone()[0] == before_us_basic
    core = _core(path)
    qqq = core["QQQ.US"]
    assert qqq["instrument_type"] == "etf"
    assert qqq["asset_type"] == "ETF"
    assert qqq["exchange"] == "NYSE"
    assert qqq["governance_flag"] == "active"
    assert core["SPY.US"]["exchange"] == "NYSEARCA"
    assert core["SPY.US"]["instrument_type"] == "etf"
    assert core["OILT.US"]["exchange"] is None
    assert core["OILT.US"]["governance_flag"] == "unclassified"
    assert core["OILT.US"]["instrument_type"] == "etf"
    assert core["AAPL.US"]["instrument_type"] == "equity"
    assert core["00700.HK"]["instrument_type"] == "equity"
    assert core["02800.HK"]["instrument_type"] == "equity"
    assert "TEST.US" not in core
    assert "123456.US" not in core

    kept = plan_us_master(
        [normalize_us_basic_row({"ts_code": "QQQ", "name": "Invesco", "classify": "EQ"})],
        [
            {
                "id": 4,
                "symbol": "QQQ.US",
                "code": "QQQ",
                "market": "US",
                "exchange": "NYSE",
                "name": "Invesco QQQ Trust",
                "instrument_type": "etf",
                "governance_flag": "active",
                "is_index": 0,
                "asset_type": "ETF",
                "list_status": "L",
            },
            {
                "id": 5,
                "symbol": "SPY.US",
                "code": "SPY",
                "market": "US",
                "exchange": "NYSEARCA",
                "name": "SPY",
                "instrument_type": "etf",
                "governance_flag": "active",
                "is_index": 0,
                "asset_type": "ETF",
            },
            {
                "id": 7,
                "symbol": "OLD.US",
                "code": "OLD",
                "market": "US",
                "exchange": "NASDAQ",
                "name": "旧股票",
                "instrument_type": "equity",
                "governance_flag": "active",
                "is_index": 0,
                "asset_type": "EQUITY",
            },
        ],
        ingest_complete=True,
        min_authoritative_rows=1,
    )
    by_id = {item["id"]: item["fields"] for item in kept["updates"]}
    assert by_id.get(4, {}).get("instrument_type", "etf") != "equity"
    assert "governance_flag" not in by_id.get(4, {})
    assert 5 not in by_id
    assert by_id[7]["instrument_type"] == "other"
    assert by_id[7]["governance_flag"] == "unclassified"


def test_catalog_failure_does_not_demote_the_other_market(tmp_path):
    path = str(tmp_path / "split.db")
    _seed(path)
    bad = run_us_etf(
        db_path=path,
        nasdaq_text="not a header\n",
        other_text=OTHER_TEXT,
        min_rows=1,
    )
    assert bad["status"] == "header_mismatch"
    assert bad["fetched"] == 0
    assert bad["wrote_master"] is False
    assert _core(path)["02800.HK"]["instrument_type"] == "equity"
    assert _core(path)["SPY.US"]["governance_flag"] == "active"

    first = run_us_etf(db_path=path, nasdaq_text=NASDAQ_TEXT, other_text=OTHER_TEXT, min_rows=1)
    assert first["reconcile_applied"] is True
    owned_spy = _core(path)["SPY.US"]["instrument_type"]
    assert owned_spy == "etf"
    only_qqq = "\n".join(
        [
            NASDAQ_HEADER,
            "QQQ|Invesco QQQ Trust|Q|N|N|100|Y|N",
            "ONEQ|Fidelity Nasdaq|G|N|N|100|Y|N",
        ]
    )
    other_partial = "\n".join(
        [
            OTHER_HEADER,
            "DIA|SPDR Dow|N|DIA|Y|100|N|DIA",
        ]
    )
    partial = run_us_etf(db_path=path, nasdaq_text=only_qqq, other_text=other_partial, min_rows=1)
    assert partial["ok"] is True
    assert partial["fetched"] == partial["qualified"]
    assert partial["fetched"] > 0
    assert partial["reconcile_applied"] is False
    assert partial["reconcile_blocked"] == "incomplete_snapshot"
    assert _core(path)["SPY.US"]["instrument_type"] == "etf"
    assert _core(path)["00700.HK"]["instrument_type"] == "equity"

    none = "\n".join([OTHER_HEADER, "File Creation Time: 10012026120000|"])
    empty = run_us_etf(
        db_path=path,
        nasdaq_text="\n".join([NASDAQ_HEADER, "File Creation Time: 10012026120000|"]),
        other_text=none,
        min_rows=1,
    )
    assert empty["status"] == "no_qualified_rows"
    assert empty["fetched"] == 0
    assert empty["wrote_master"] is False
    assert _core(path)["QQQ.US"]["instrument_type"] == "etf"


def test_absent_catalog_etf_is_demoted_without_touching_equity_or_otc_active(tmp_path):
    path = str(tmp_path / "demote.db")
    _seed(path)
    conn = sqlite3.connect(path)
    conn.execute(
        "INSERT INTO core_instruments "
        "(id,symbol,code,market,exchange,name,instrument_type,governance_flag,is_index,asset_type) "
        "VALUES (8,'OTC1.US','OTC1','US','OTC','粉单','equity','active',0,'EQUITY')"
    )
    conn.commit()
    conn.close()
    first = run_us_etf(db_path=path, nasdaq_text=NASDAQ_TEXT, other_text=OTHER_TEXT, min_rows=1)
    assert first["reconcile_applied"] is True
    assert _core(path)["OTC1.US"]["governance_flag"] == "active"
    assert _core(path)["OTC1.US"]["instrument_type"] == "equity"
    narrowed = "\n".join(
        [
            OTHER_HEADER,
            "DIA|SPDR Dow|N|DIA|Y|100|N|DIA",
            "File Creation Time: 10012026120000|",
        ]
    )
    second = run_us_etf(db_path=path, nasdaq_text=NASDAQ_TEXT, other_text=narrowed, min_rows=1)
    assert second["reconcile_applied"] is True
    core = _core(path)
    assert core["SPY.US"]["instrument_type"] == "other"
    assert core["SPY.US"]["governance_flag"] == "unclassified"
    assert core["QQQ.US"]["instrument_type"] == "etf"
    assert core["AAPL.US"]["instrument_type"] == "equity"
    assert core["OLD.US"]["instrument_type"] == "equity"
    assert core["00700.HK"]["instrument_type"] == "equity"
    assert core["OTC1.US"]["exchange"] == "OTC"
    assert core["OTC1.US"]["governance_flag"] == "active"


def test_schedulers_stay_registered_and_off_builtin_cron():
    hk = next(row for row in SYNC_DEFINITIONS if row.key == "event_hk_etf_index")
    us = next(row for row in SYNC_DEFINITIONS if row.key == "event_us_etf")
    assert validate_definition(hk) == []
    assert validate_definition(us) == []
    assert hk.cron_expr == "45 16 * * 0-4"
    assert us.cron_expr == "20 6 * * 1-5"
    assert us.params["source_id"] == "us_etf"
    assert us.params["write_targets"]["mirror"] == ["us_etf_basic"]
    assert "tushare.us_basic" not in us.params["api"]
    assert "hk_etf_index" not in BUILTIN_CRON_TASKS
    assert "us_etf" not in BUILTIN_CRON_TASKS
    assert "us_basic" not in BUILTIN_CRON_TASKS
    source = inspect.getsource(seed_sync_definitions)
    assert "'registered',0,1" in source
