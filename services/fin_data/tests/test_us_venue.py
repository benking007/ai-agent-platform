# -*- coding: utf-8 -*-
"""美股 venue 只来自 us_daily_adj 的交易所入参。不发明 NASDAQ，不连生产库。"""

from __future__ import annotations

from datetime import date

from core.us_product_master import (
    UNMAPPED_US_VENUES,
    US_DAILY_ADJ_ALL,
    collect_us_daily_adj_venues,
    normalize_us_basic_row,
    overlay_us_venues,
    plan_us_master,
    recent_us_session_dates,
    us_daily_adj_output_venue,
)
from crawl.crawl_us_basic import run_us_basic, venue_query_kwargs
from cron.cron_store import BUILTIN_CRON_TASKS
from jobs.sync_definitions import SYNC_DEFINITIONS
from tests.test_us_product_master import CORE_DDL, US_BASIC_DDL


def _page(symbols):
    return [{"ts_code": code} for code in symbols]


def test_daily_adj_exchange_argument_is_the_venue():
    def fetch(exchange, offset, limit):
        assert offset == 0
        if exchange == "NAS":
            return _page(["AAPL", "MSFT"])
        if exchange == "NYS":
            return _page(["IBM"])
        if exchange == "OTC":
            return _page(["PINK1"])
        if exchange == US_DAILY_ADJ_ALL:
            return []
        raise AssertionError(exchange)

    venues, meta = collect_us_daily_adj_venues(fetch, trade_date="20261001", page_size=10)
    assert venues == {"AAPL": "NASDAQ", "MSFT": "NASDAQ", "IBM": "NYSE", "PINK1": "OTC"}
    assert meta["status"] == "complete"
    assert meta["conflicts"] == 0
    assert meta["gaps"] == list(UNMAPPED_US_VENUES)
    assert set(meta["coverage"]) == {"NAS", "NYS", "OTC", "ALL"}
    assert meta["unmapped_exchanges"] == []


def test_conflict_and_ignored_exchange_assign_nothing():
    same = _page(["AAPL", "MSFT"])

    def fetch(exchange, offset, limit):
        return same

    venues, meta = collect_us_daily_adj_venues(fetch, trade_date="20261001", page_size=10)
    assert venues == {}
    assert meta["conflicts"] == 2
    assert meta["assigned"] == 0

    def broken(exchange, offset, limit):
        raise RuntimeError("upstream down")

    empty, failed = collect_us_daily_adj_venues(broken, trade_date="20261001")
    assert empty == {}
    assert failed["status"] == "failed"


def test_overlay_promotes_known_venue_and_leaves_the_rest_unclassified():
    records = [
        normalize_us_basic_row({"ts_code": "AAPL", "name": "苹果", "classify": "EQ"}),
        normalize_us_basic_row({"ts_code": "IBM", "name": "IBM", "classify": "EQ", "exchange": "NYSE"}),
        normalize_us_basic_row({"ts_code": "PINK1", "name": "粉单", "classify": "EQ"}),
        normalize_us_basic_row({"ts_code": "ZZZ", "name": "未知", "classify": "EQ"}),
    ]
    overlaid = overlay_us_venues(records, {"AAPL": "NASDAQ", "IBM": "NASDAQ", "PINK1": "OTC"})
    by_code = {row["ts_code"]: row for row in overlaid}
    assert by_code["AAPL"]["exchange"] == "NASDAQ"
    assert by_code["AAPL"]["exchange_source"] == "us_daily_adj"
    assert by_code["AAPL"]["governance_flag"] == "active"
    # us_basic 已经给出的 NYSE 不被日线结果覆盖，也不改成 NASDAQ。
    assert by_code["IBM"]["exchange"] == "NYSE"
    assert by_code["IBM"]["exchange_source"] == "us_basic"
    assert by_code["PINK1"]["exchange"] == "OTC"
    assert by_code["PINK1"]["governance_flag"] == "unclassified"
    assert by_code["ZZZ"]["exchange"] is None
    assert by_code["ZZZ"]["governance_flag"] == "unclassified"

    core = [
        {
            "id": 1,
            "symbol": "AAPL.US",
            "code": "AAPL",
            "market": "US",
            "exchange": "NASDAQ",
            "name": None,
            "instrument_type": "other",
            "governance_flag": "unclassified",
            "is_index": 0,
        },
        {
            "id": 2,
            "symbol": "ZZZ.US",
            "code": "ZZZ",
            "market": "US",
            "exchange": "NASDAQ",
            "name": None,
            "instrument_type": "other",
            "governance_flag": "unclassified",
            "is_index": 0,
        },
    ]
    plan = plan_us_master(overlaid, core, ingest_complete=False, min_authoritative_rows=1)
    fields = {item["id"]: item["fields"] for item in plan["updates"]}
    assert fields[1]["governance_flag"] == "active"
    assert fields[1].get("exchange", "NASDAQ") == "NASDAQ"
    assert fields[2]["exchange"] is None
    assert fields[2].get("governance_flag", "unclassified") == "unclassified"
    assert plan["stats"]["deleted"] == 0
    assert all(item["fields"].get("governance_flag") != "quarantine" for item in plan["updates"])


def test_run_keeps_master_when_venue_fetch_fails(tmp_path):
    path = str(tmp_path / "us.db")
    conn = __import__("sqlite3").connect(path)
    conn.executescript(CORE_DDL + US_BASIC_DDL)
    conn.execute(
        "INSERT INTO core_instruments "
        "(id,symbol,code,market,exchange,name,instrument_type,governance_flag,is_index) "
        "VALUES (1,'AAPL.US','AAPL','US','NASDAQ',NULL,'other','unclassified',0),"
        " (2,'ZZZ.US','ZZZ','US',NULL,'旧名','other','unclassified',0)"
    )
    conn.commit()
    conn.close()

    def fetch_page(offset, limit, fields):
        if offset:
            return []
        return [
            {"ts_code": "AAPL", "name": "苹果", "classify": "EQ"},
            {"ts_code": "ZZZ", "name": "未知", "classify": "EQ"},
        ]

    def boom():
        raise RuntimeError("venue down")

    summary = run_us_basic(
        db_path=path,
        fetcher=fetch_page,
        venue_fetcher=boom,
        min_rows=1,
        page_size=10,
    )
    assert summary["venue"]["status"] == "failed"
    assert summary["deleted"] == 0
    conn = __import__("sqlite3").connect(path)
    conn.row_factory = __import__("sqlite3").Row
    rows = {row["symbol"]: row for row in conn.execute("SELECT * FROM core_instruments")}
    # venue 失败时不把旧 NASDAQ 当成证据，AAPL 被清空且保持 unclassified，而不是 quarantine。
    assert rows["AAPL.US"]["exchange"] is None
    assert rows["AAPL.US"]["governance_flag"] == "unclassified"
    assert rows["ZZZ.US"]["governance_flag"] == "unclassified"
    conn.close()

    def venues():
        return {"AAPL": "NASDAQ"}, {
            "status": "complete",
            "source": "us_daily_adj",
            "assigned": 1,
            "conflicts": 0,
            "trade_date": "20261001",
            "gaps": list(UNMAPPED_US_VENUES),
        }

    promoted = run_us_basic(
        db_path=path,
        fetcher=fetch_page,
        venue_fetcher=venues,
        min_rows=1,
        page_size=10,
    )
    assert promoted["venue"]["assigned"] == 1
    conn = __import__("sqlite3").connect(path)
    conn.row_factory = __import__("sqlite3").Row
    apple = conn.execute("SELECT exchange, governance_flag FROM core_instruments WHERE symbol='AAPL.US'").fetchone()
    other = conn.execute("SELECT exchange, governance_flag FROM core_instruments WHERE symbol='ZZZ.US'").fetchone()
    source = conn.execute("SELECT exchange_source FROM us_basic WHERE ts_code='AAPL'").fetchone()
    assert apple["exchange"] == "NASDAQ"
    assert apple["governance_flag"] == "active"
    assert other["exchange"] is None
    assert other["governance_flag"] == "unclassified"
    assert source["exchange_source"] == "us_daily_adj"
    conn.close()


def test_session_dates_skip_weekend_and_definition_stays_disabled():
    assert recent_us_session_dates(date(2026, 10, 3))[0] == "20261002"
    assert recent_us_session_dates(date(2026, 10, 1))[0] == "20261001"
    assert "us_basic" not in BUILTIN_CRON_TASKS
    item = next(row for row in SYNC_DEFINITIONS if row.key == "event_us_basic")
    assert "NAS|NYS|OTC" in item.params["venue_source"]
    assert "ARC" in item.params["venue_source"]
    assert "AMEX" in item.params["venue_gaps"]
    assert "BATS" in item.params["venue_gaps"]
    assert "IEX" in item.params["venue_gaps"]
    assert item.cron_expr == "0 6 * * 1-5"


def test_output_column_maps_arc_and_known_aliases_without_new_query_keys():
    assert us_daily_adj_output_venue("ARC") == "NYSEARCA"
    assert us_daily_adj_output_venue("AMEX") == "AMEX"
    assert us_daily_adj_output_venue("BATS") == "BATS"
    assert us_daily_adj_output_venue("IEX") == "IEX"
    assert us_daily_adj_output_venue("MOON") is None

    def fetch(exchange, offset, limit):
        assert offset == 0
        if exchange == "NAS":
            return [
                {"ts_code": "AAPL", "exchange": "NAS"},
                {"ts_code": "SPY", "exchange": "ARC"},
                {"ts_code": "WEIRD", "exchange": "MOON"},
            ]
        if exchange in {"NYS", "OTC"}:
            return []
        if exchange == US_DAILY_ADJ_ALL:
            return [
                {"ts_code": "SPY", "exchange": "ARC"},
                {"ts_code": "GLD", "exchange": "AMEX"},
                {"ts_code": "CBOE", "exchange": "BATS"},
                {"ts_code": "IEXG", "exchange": "IEX"},
                {"ts_code": "PINK1", "exchange": "OTC"},
                {"ts_code": "NOPE", "exchange": "MOON"},
            ]
        raise AssertionError(exchange)

    venues, meta = collect_us_daily_adj_venues(fetch, trade_date="20261001", page_size=10)
    assert venues["AAPL"] == "NASDAQ"
    assert venues["WEIRD"] == "NASDAQ"
    assert venues["SPY"] == "NYSEARCA"
    assert venues["GLD"] == "AMEX"
    assert venues["CBOE"] == "BATS"
    assert venues["IEXG"] == "IEX"
    assert venues["PINK1"] == "OTC"
    assert "NOPE" not in venues
    assert meta["conflicts"] == 0
    assert meta["status"] == "complete"
    assert meta["gaps"] == []
    assert meta["unmapped_exchanges"] == ["MOON"]
    assert meta["by_venue"]["NYSEARCA"] == 1
    bare = venue_query_kwargs(US_DAILY_ADJ_ALL, 0, 10, "20261001")
    assert "exchange" not in bare
    assert venue_query_kwargs("NAS", 0, 10, "20261001")["exchange"] == "NAS"


def test_query_key_and_output_conflict_drops_both_sides():
    def fetch(exchange, offset, limit):
        if exchange == "NAS":
            return [{"ts_code": "SPY"}]
        if exchange == US_DAILY_ADJ_ALL:
            return [{"ts_code": "SPY", "exchange": "ARC"}, {"ts_code": "AAPL", "exchange": "NAS"}]
        if exchange in {"NYS", "OTC"}:
            return []
        raise AssertionError(exchange)

    venues, meta = collect_us_daily_adj_venues(fetch, trade_date="20261001", page_size=10)
    assert "SPY" not in venues
    assert venues["AAPL"] == "NASDAQ"
    assert meta["conflicts"] == 1
    assert "NYSEARCA" in meta["gaps"]


def test_unfiltered_failure_keeps_documented_query_keys():
    def fetch(exchange, offset, limit):
        if exchange == "ALL":
            raise RuntimeError("trade_date only rejected")
        if exchange == "NAS":
            return _page(["AAPL"])
        if exchange in {"NYS", "OTC"}:
            return []
        raise AssertionError(exchange)

    venues, meta = collect_us_daily_adj_venues(fetch, trade_date="20261001", page_size=10)
    assert venues == {"AAPL": "NASDAQ"}
    assert meta["status"] == "complete"
    assert meta["coverage"]["ALL"]["status"] == "failed"
    assert meta["gaps"] == list(UNMAPPED_US_VENUES)

    def nas_down(exchange, offset, limit):
        if exchange == "NAS":
            raise RuntimeError("nas down")
        if exchange == US_DAILY_ADJ_ALL:
            return [{"ts_code": "SPY", "exchange": "ARC"}]
        return []

    partial, partial_meta = collect_us_daily_adj_venues(nas_down, trade_date="20261001", page_size=10)
    assert partial == {"SPY": "NYSEARCA"}
    assert partial_meta["status"] == "partial"
    assert "NYSEARCA" not in partial_meta["gaps"]
    assert partial_meta["gaps"] == ["AMEX", "BATS", "IEX"]


def test_sqlite_output_venues_promote_without_inventing_or_deleting(tmp_path):
    path = str(tmp_path / "us.db")
    conn = __import__("sqlite3").connect(path)
    conn.executescript(CORE_DDL + US_BASIC_DDL)
    conn.execute(
        "INSERT INTO core_instruments "
        "(id,symbol,code,market,exchange,name,instrument_type,governance_flag,is_index) "
        "VALUES (1,'AAPL.US','AAPL','US','NASDAQ',NULL,'other','unclassified',0),"
        " (2,'ZZZ.US','ZZZ','US',NULL,'旧名','equity','unclassified',0),"
        " (3,'OLD.US','OLD','US','AMEX','旧美交所','equity','active',0),"
        " (4,'600519.US','600519','US',NULL,NULL,'other','unclassified',0)"
    )
    conn.commit()
    conn.close()

    def fetch_page(offset, limit, fields):
        if offset:
            return []
        return [
            {"ts_code": "AAPL", "name": "苹果", "classify": "EQ"},
            {"ts_code": "IBM", "name": "IBM", "classify": "EQ", "exchange": "NYSE"},
            {"ts_code": "SPY", "name": "标普", "classify": "ETF"},
            {"ts_code": "GLD", "name": "黄金", "classify": "ETF"},
            {"ts_code": "PINK1", "name": "粉单", "classify": "EQ"},
            {"ts_code": "ZZZ", "name": "未知", "classify": "EQ"},
            {"ts_code": "600519", "name": "茅台", "classify": "EQ"},
        ]

    def venues():
        def fetch(exchange, offset, limit):
            if offset:
                return []
            if exchange == "NAS":
                return [{"ts_code": "AAPL"}, {"ts_code": "IBM"}]
            if exchange == "NYS":
                return []
            if exchange == "OTC":
                return [{"ts_code": "PINK1"}]
            if exchange == US_DAILY_ADJ_ALL:
                return [
                    {"ts_code": "SPY", "exchange": "ARC"},
                    {"ts_code": "GLD", "exchange": "AMEX"},
                    {"ts_code": "NOPE", "exchange": "MOON"},
                ]
            raise AssertionError(exchange)

        return collect_us_daily_adj_venues(fetch, trade_date="20261001", page_size=10)

    summary = run_us_basic(
        db_path=path,
        fetcher=fetch_page,
        venue_fetcher=venues,
        min_rows=1,
        page_size=10,
    )
    assert summary["deleted"] == 0
    assert summary["venue"]["status"] == "complete"
    assert summary["venue"]["conflicts"] == 0
    assert summary["venue"]["gaps"] == ["BATS", "IEX"]
    assert summary["venue"]["unmapped_exchanges"] == ["MOON"]

    conn = __import__("sqlite3").connect(path)
    conn.row_factory = __import__("sqlite3").Row
    rows = {row["symbol"]: row for row in conn.execute("SELECT * FROM core_instruments")}
    assert len(rows) == 8
    assert rows["AAPL.US"]["exchange"] == "NASDAQ"
    assert rows["AAPL.US"]["governance_flag"] == "active"
    assert rows["IBM.US"]["exchange"] == "NYSE"
    assert rows["IBM.US"]["governance_flag"] == "active"
    assert rows["SPY.US"]["exchange"] == "NYSEARCA"
    assert rows["SPY.US"]["governance_flag"] == "active"
    assert rows["GLD.US"]["exchange"] == "AMEX"
    assert rows["GLD.US"]["governance_flag"] == "active"
    assert rows["PINK1.US"]["exchange"] == "OTC"
    assert rows["PINK1.US"]["governance_flag"] == "unclassified"
    assert rows["ZZZ.US"]["exchange"] is None
    assert rows["ZZZ.US"]["governance_flag"] == "unclassified"
    assert rows["600519.US"]["governance_flag"] == "quarantine"
    assert rows["OLD.US"]["exchange"] == "AMEX"
    assert rows["OLD.US"]["governance_flag"] != "quarantine"
    sources = {
        row["ts_code"]: row["exchange_source"]
        for row in conn.execute("SELECT ts_code, exchange, exchange_source FROM us_basic")
    }
    assert sources["AAPL"] == "us_daily_adj"
    assert sources["IBM"] == "us_basic"
    assert sources["SPY"] == "us_daily_adj"
    assert sources["GLD"] == "us_daily_adj"
    assert sources["PINK1"] == "us_daily_adj"
    assert sources["ZZZ"] is None
    conn.close()
