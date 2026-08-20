# -*- coding: utf-8 -*-
"""ASPD P0 持久化：consensus_estimate / research_report（mock client，不打真上游）。"""
from __future__ import annotations

import os
import sys
from types import SimpleNamespace

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, _ROOT)
sys.path.insert(0, os.path.join(_ROOT, "crawl"))

from _aspd_persist import (  # noqa: E402
    build_instrument_index,
    call_with_backoff,
    lookup_instrument_id,
    parse_publish_date,
    resolve_codes_as_instruments,
    rotate_from_cursor,
)
from crawl_aspd_consensus import (  # noqa: E402
    HISTORY_INSERT_SQL,
    UPSERT_SQL as CONSENSUS_UPSERT_SQL,
    map_eps_records,
    run_consensus,
    snapshot_history,
    upsert_consensus,
)
from crawl_aspd_research import (  # noqa: E402
    UPSERT_SQL as RESEARCH_UPSERT_SQL,
    map_research_record,
    run_research,
    upsert_research,
)
from cron import cron_store  # noqa: E402


class _FakeResult:
    def __init__(self, rows=None):
        self._rows = rows or []

    def fetchall(self):
        return list(self._rows)

    def fetchone(self):
        return self._rows[0] if self._rows else None


class FakeConn:
    def __init__(self, tables=None, instruments=None):
        self.tables = set(tables or [])
        self.instruments = instruments or []
        self.executed: list[tuple] = []
        self.executemany_calls: list[tuple] = []
        self.commits = 0
        self.closed = False

    def execute(self, sql, params=None):
        self.executed.append((sql, params))
        sql_u = " ".join(sql.split()).upper()
        if "INFORMATION_SCHEMA.TABLES" in sql_u:
            schema, table = (params or (None, None))[:2]
            hit = f"{schema}.{table}" in self.tables
            return _FakeResult([{"TABLE_NAME": table}] if hit else [])
        if "FROM `CORE`.`INSTRUMENTS`" in sql_u or "FROM CORE.INSTRUMENTS" in sql_u:
            return _FakeResult(self.instruments)
        return _FakeResult([])

    def executemany(self, sql, rows):
        self.executemany_calls.append((sql, list(rows)))
        return SimpleNamespace(rowcount=len(rows))

    def commit(self):
        self.commits += 1

    def close(self):
        self.closed = True


def test_lookup_instrument_id_by_code_market():
    index = build_instrument_index([
        {"id": 11, "code": "600519", "market": "SH", "symbol": "600519.SH"},
        {"id": 22, "code": "000001", "market": "SZ", "symbol": "000001.SZ"},
    ])
    assert lookup_instrument_id(index, "600519", "SH") == 11
    assert lookup_instrument_id(index, "600519.SH") == 11
    assert lookup_instrument_id(index, "000001") == 22
    assert lookup_instrument_id(index, "999999") is None


def test_map_eps_records_ths_source():
    rows = map_eps_records(11, [
        {"year": 2026, "eps_avg": 1.06, "n_institutions": 13},
        {"year": 2027, "eps_avg": 1.54, "n_institutions": 12},
        {"year": "bad", "eps_avg": 1},
        {"year": 2026, "eps_avg": 9.9, "n_institutions": 99},  # dup year ignored
    ])
    assert len(rows) == 2
    assert rows[0] == (11, 2026, "ths", 1.06, None, None, None, None, 13)
    assert rows[1][1] == 2027 and rows[1][3] == 1.54


def test_map_research_record_info_code_and_null_instrument():
    row = map_research_record({
        "infoCode": "AP202605261676XXXXX",
        "title": "业绩快速增长",
        "orgSName": "国信证券",
        "researcher": "张三",
        "emRatingName": "增持",
        "publishDate": "2026-05-26 00:00:00",
        "predictThisYearEps": 4.21,
        "indvInduName": "半导体",
    }, None)
    assert row is not None
    assert row[0] == "AP202605261676XXXXX"
    assert row[2] == "国信证券"
    assert row[3] == "张三"
    assert row[4] == "增持"
    assert row[5] == "2026-05-26"
    assert row[6] is None
    assert row[7] is None
    assert "predictThisYearEps" in (row[8] or "")
    assert map_research_record({"title": "no id"}, 1) is None


def test_parse_publish_date_formats():
    assert parse_publish_date("2026-05-26 00:00:00") == "2026-05-26"
    assert parse_publish_date("20260526") == "2026-05-26"
    assert parse_publish_date(None) is None


def test_backoff_stops_after_max_retries():
    sleeps: list[float] = []
    n = {"i": 0}

    def boom():
        n["i"] += 1
        err = RuntimeError("upstream 503")
        err.status_code = 503  # type: ignore[attr-defined]
        raise err

    try:
        call_with_backoff(boom, max_retries=2, base_delay=1.0, sleeper=sleeps.append)
        assert False, "should raise"
    except RuntimeError as exc:
        assert "503" in str(exc)
    assert n["i"] == 3  # 首次 + 2 次重试
    assert sleeps == [1.0, 2.0]


def test_backoff_does_not_retry_4xx():
    n = {"i": 0}

    def boom():
        n["i"] += 1
        err = RuntimeError("bad request")
        err.status_code = 400  # type: ignore[attr-defined]
        raise err

    try:
        call_with_backoff(boom, max_retries=5, sleeper=lambda _: None)
        assert False, "should raise"
    except RuntimeError:
        pass
    assert n["i"] == 1


def test_snapshot_history_skipped_when_table_missing():
    conn = FakeConn(tables=[])
    n = snapshot_history(conn, [(11, 2026, "ths", 1.0, None, None, None, None, 3)], "2026-08-20")
    assert n == 0
    assert any("INFORMATION_SCHEMA.TABLES" in sql.upper() for sql, _ in conn.executed)
    assert not any("consensus_estimate_history" in (sql or "") and "INSERT" in sql.upper()
                   for sql, _ in conn.executed)


def test_snapshot_history_then_upsert_sql():
    conn = FakeConn(tables=["fundamental.consensus_estimate_history"])
    rows = [(11, 2026, "ths", 1.06, None, None, None, None, 13)]
    assert snapshot_history(conn, rows, "2026-08-20") == 1
    hist_sql, hist_params = conn.executed[-1]
    assert "consensus_estimate_history" in hist_sql
    assert hist_params == ("2026-08-20", 11, 2026, "ths")
    assert HISTORY_INSERT_SQL.split()[0] == "INSERT"

    n = upsert_consensus(conn, rows)
    assert n == 1
    assert conn.commits == 1
    sql, payload = conn.executemany_calls[0]
    assert sql == CONSENSUS_UPSERT_SQL
    assert payload == rows
    assert "ON DUPLICATE KEY UPDATE" in sql


def test_upsert_research_dedup_by_report_id():
    conn = FakeConn()
    a = map_research_record({
        "infoCode": "AP1", "title": "t1", "orgSName": "A",
        "publishDate": "2026-08-01",
    }, 11)
    b = map_research_record({
        "infoCode": "AP1", "title": "t2", "orgSName": "B",
        "publishDate": "2026-08-02",
    }, 22)
    n = upsert_research(conn, [a, b])
    assert n == 1
    sql, payload = conn.executemany_calls[0]
    assert sql == RESEARCH_UPSERT_SQL
    assert payload[0][0] == "AP1"
    assert payload[0][1] == "t2"
    assert payload[0][6] == 22


def test_run_consensus_dry_run_mocked_client(monkeypatch):
    inst = [{"id": 11, "code": "600519", "market": "SH", "symbol": "600519.SH"}]
    monkeypatch.setattr(
        "crawl_aspd_consensus._load_universe",
        lambda codes, listed_only, limit: inst,
    )

    def fake_fetch(code):
        assert code == "600519"
        return [{"year": 2026, "eps_avg": 1.06, "n_institutions": 13}]

    stats = run_consensus(
        codes=["600519"],
        dry_run=True,
        fetch_fn=fake_fetch,
        sleeper=lambda _: None,
        batch_interval=0,
        request_interval=0,
        resume=False,
    )
    assert stats["dry_run"] is True
    assert stats["mapped"] == 1
    assert stats["upserted"] == 0
    assert stats["sample"][0]["instrument_id"] == 11


def test_run_research_dry_run_unlinked_ok(monkeypatch):
    inst = [{"id": None, "code": "600519", "market": "SH", "symbol": "600519.SH"}]
    monkeypatch.setattr(
        "crawl_aspd_research._load_universe",
        lambda codes, listed_only, limit: inst,
    )

    def fake_fetch(code):
        return [{
            "infoCode": "APX",
            "title": "demo",
            "orgSName": "中信",
            "publishDate": "2026-08-20 00:00:00",
        }]

    stats = run_research(
        codes=["600519"],
        dry_run=True,
        fetch_fn=fake_fetch,
        sleeper=lambda _: None,
        batch_interval=0,
        resume=False,
    )
    assert stats["mapped"] == 1
    assert stats["unlinked"] == 1
    assert stats["upserted"] == 0
    assert stats["sample"][0]["instrument_id"] is None


def test_run_consensus_upserts_with_mocked_db(monkeypatch):
    inst = [{"id": 11, "code": "600519", "market": "SH", "symbol": "600519.SH"}]
    monkeypatch.setattr(
        "crawl_aspd_consensus._load_universe",
        lambda codes, listed_only, limit: inst,
    )
    conn = FakeConn(tables=[])
    monkeypatch.setattr("crawl_aspd_consensus.get_connection", lambda: conn)

    stats = run_consensus(
        codes=["600519"],
        dry_run=False,
        fetch_fn=lambda _c: [{"year": 2026, "eps_avg": 2.5, "n_institutions": 8}],
        sleeper=lambda _: None,
        batch_interval=0,
        request_interval=0,
        resume=False,
    )
    assert stats["upserted"] == 1
    assert stats["history"] == 0
    assert conn.executemany_calls[0][1][0][0] == 11
    assert conn.executemany_calls[0][1][0][3] == 2.5


def test_cron_builtin_aspd_tasks():
    assert cron_store.SOURCE_COMMANDS["aspd_consensus_daily"][-1].endswith("crawl_aspd_consensus.py")
    assert cron_store.SOURCE_COMMANDS["aspd_research_daily"][-1].endswith("crawl_aspd_research.py")
    assert cron_store.BUILTIN_CRON_TASKS["aspd_consensus_daily"]["cron_expr"] == "30 19 * * 0-4"
    assert cron_store.BUILTIN_CRON_TASKS["aspd_research_daily"]["cron_expr"] == "30 18 * * 0-4"
    assert cron_store.BUILTIN_CRON_TASKS["aspd_consensus_daily"]["enabled"] == 1
    assert cron_store.BUILTIN_CRON_TASKS["aspd_research_daily"]["enabled"] == 1


def test_rotate_and_resolve_codes():
    uni = [
        {"symbol": "000001.SZ"},
        {"symbol": "600519.SH"},
        {"symbol": "688017.SH"},
    ]
    rotated = rotate_from_cursor(uni, "600519.SH")
    assert [r["symbol"] for r in rotated] == ["688017.SH", "000001.SZ", "600519.SH"]
    resolved = resolve_codes_as_instruments(["600519", "000001.SZ"])
    assert resolved[0]["code"] == "600519" and resolved[0]["market"] == "SH"
    assert resolved[1]["code"] == "000001" and resolved[1]["market"] == "SZ"
