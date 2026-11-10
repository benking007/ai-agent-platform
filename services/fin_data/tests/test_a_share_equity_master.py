# -*- coding: utf-8 -*-
"""A 股 stock_basic → core_instruments。不连生产库，不删除行。"""

from __future__ import annotations

import inspect
import json
import sqlite3

import pytest

from core.a_share_master import (
    apply_a_equity_master_plan,
    plan_a_equity_master,
)
from crawl import crawl_a_stock_basic as crawler
from crawl.crawl_a_stock_basic import run_a_stock_basic, run_refresh_statuses
from cron.cron_store import BUILTIN_CRON_TASKS, SOURCE_COMMANDS
from jobs.sync_definitions import SYNC_DEFINITIONS, validate_definition

CORE_DDL = """
CREATE TABLE core_instruments (
  id INTEGER PRIMARY KEY,
  symbol TEXT NOT NULL,
  code TEXT NOT NULL,
  market TEXT NOT NULL,
  exchange TEXT,
  name TEXT,
  name_en TEXT,
  industry_l1 TEXT,
  list_status TEXT,
  list_date TEXT,
  delist_date TEXT,
  currency TEXT,
  is_index INTEGER NOT NULL DEFAULT 0,
  source_priority TEXT,
  instrument_type TEXT,
  governance_flag TEXT NOT NULL DEFAULT 'active',
  asset_type TEXT,
  list_board TEXT,
  UNIQUE(symbol),
  UNIQUE(code, market)
);
CREATE TABLE a_stock_basic (
  ts_code TEXT PRIMARY KEY,
  name TEXT,
  enname TEXT,
  exchange TEXT,
  list_board TEXT,
  industry TEXT,
  list_status TEXT,
  list_date TEXT,
  delist_date TEXT,
  cached_at TEXT
);
"""


def _equity(row_id, code, market, name, **extra):
    item = {
        "id": row_id,
        "symbol": f"{code}.{market}",
        "code": code,
        "market": market,
        "exchange": {"SH": "SSE", "SZ": "SZSE", "BJ": "BSE"}[market],
        "name": name,
        "list_status": "L",
        "instrument_type": "equity",
        "governance_flag": "active",
        "asset_type": "EQUITY",
        "is_index": 0,
    }
    item.update(extra)
    return item


def _seed(path: str) -> None:
    conn = sqlite3.connect(path)
    conn.executescript(CORE_DDL)
    conn.executemany(
        "INSERT INTO core_instruments "
        "(id,symbol,code,market,exchange,name,list_status,instrument_type,governance_flag,asset_type,is_index) "
        "VALUES (:id,:symbol,:code,:market,:exchange,:name,:list_status,:instrument_type,:governance_flag,:asset_type,:is_index)",
        [
            _equity(1, "600000", "SH", "浦发银行(新)"),
            _equity(2, "000002", "SZ", "仅主表"),
            _equity(3, "000001", "SH", "上证指数", instrument_type="index", is_index=1, asset_type="INDEX"),
            _equity(4, "510300", "SH", "沪深300ETF", instrument_type="etf", asset_type="ETF"),
            _equity(5, "600519", "SH", "隔离", governance_flag="quarantine"),
            {
                "id": 6,
                "symbol": "00700.HK",
                "code": "00700",
                "market": "HK",
                "exchange": "HKEX",
                "name": "腾讯",
                "list_status": "L",
                "instrument_type": "equity",
                "governance_flag": "active",
                "asset_type": "EQUITY",
                "is_index": 0,
            },
        ],
    )
    conn.commit()
    conn.close()


def _listed(code, name, **extra):
    market = extra.pop("market_suffix", "SH")
    item = {
        "ts_code": f"{code}.{market}",
        "name": name,
        "list_status": "L",
        "exchange": extra.pop("exchange", "SSE"),
        "market": extra.pop("board", "主板"),
        "industry": extra.pop("industry", "银行"),
    }
    item.update(extra)
    return item


def test_listed_snapshot_inserts_and_keeps_core_only():
    basic = [
        _listed("600000", "浦发银行", enname="SPD"),
        _listed("688001", "新股", board="科创板", list_date="20260301"),
        {"ts_code": "600001.SH", "name": "退市不新增", "list_status": "D", "delist_date": "20200101"},
        {"ts_code": "000001.SH", "name": "不该覆盖指数", "list_status": "L", "market": "主板"},
        {"ts_code": "00700.HK", "name": "腾讯", "list_status": "L"},
    ]
    core = [
        _equity(1, "600000", "SH", "浦发银行(新)"),
        _equity(2, "000002", "SZ", "仅主表"),
        _equity(3, "000001", "SH", "上证指数", instrument_type="index", is_index=1, asset_type="INDEX"),
        _equity(4, "510300", "SH", "沪深300ETF", instrument_type="etf", asset_type="ETF"),
    ]
    plan = plan_a_equity_master(basic, core, statuses_covered=("L",), min_listed_rows=1)
    assert plan["reconcile_applied"] is False
    assert plan["reconcile_blocked"] == "not_complete_snapshot"
    assert plan["stats"]["deleted"] == 0
    assert plan["stats"]["inserted_symbols"] == ["688001.SH"]
    assert plan["stats"]["name_update_symbols"] == ["600000.SH"]
    assert plan["stats"]["core_only_symbols"] == ["000002.SZ"]
    assert plan["stats"]["core_only_demoted"] == 0
    assert plan["stats"]["index_preserved"] == 1
    assert plan["stats"]["etf_preserved"] == 1
    inserted = plan["inserts"][0]
    assert inserted["instrument_type"] == "equity"
    assert inserted["governance_flag"] == "active"
    assert inserted["exchange"] == "SSE"
    assert inserted["list_board"] == "科创板"
    assert "industry" not in inserted
    assert all("industry" not in item["fields"] for item in plan["updates"])
    assert plan["stats"]["skipped_unlisted"] == 1


def test_full_snapshot_demotes_only_above_floor_and_keeps_quarantine():
    basic = [
        _listed("600000", "浦发银行"),
        {"ts_code": "600001.SH", "name": "退市", "list_status": "D"},
        {"ts_code": "600002.SH", "name": "暂停", "list_status": "P"},
    ]
    core = [
        _equity(1, "600000", "SH", "浦发银行"),
        _equity(2, "000002", "SZ", "仅主表"),
        _equity(5, "600519", "SH", "隔离", governance_flag="quarantine"),
        _equity(4, "510300", "SH", "沪深300ETF", instrument_type="etf", asset_type="ETF"),
    ]
    blocked = plan_a_equity_master(basic, core, statuses_covered=("L", "D", "P"), min_listed_rows=4000)
    assert blocked["reconcile_blocked"] == "below_min_rows"
    assert blocked["stats"]["core_only_demoted"] == 0

    plan = plan_a_equity_master(basic, core, statuses_covered=("L", "D", "P"), min_listed_rows=1)
    assert plan["reconcile_applied"] is True
    actions = {row["symbol"]: row["action"] for row in plan["core_only"]}
    assert actions["000002.SZ"] == "demote"
    assert actions["600519.SH"] == "keep"
    assert "510300.SH" not in actions
    demoted = next(item for item in plan["updates"] if item["id"] == 2)
    assert demoted["fields"] == {"governance_flag": "unclassified"}


def test_incremental_crawl_does_not_demote_or_touch_other_markets(tmp_path):
    path = str(tmp_path / "a.db")
    _seed(path)

    def fetcher(status):
        assert status == "L"
        return [
            {
                "ts_code": "600000.SH",
                "name": "浦发银行",
                "enname": "SPD Bank",
                "exchange": "SSE",
                "market": "主板",
                "industry": "银行",
                "list_status": "L",
            },
            {
                "ts_code": "688001.SH",
                "name": "华兴源创",
                "exchange": "SSE",
                "market": "科创板",
                "industry": "半导体",
                "list_date": "20190722",
            },
        ]

    summary = run_a_stock_basic(db_path=path, fetcher=fetcher, min_listed_rows=1)
    assert summary["ok"] is True
    assert summary["deleted"] == 0
    assert summary["reconcile_applied"] is False
    assert summary["master"]["inserted_symbols"] == ["688001.SH"]
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    rows = {row["symbol"]: row for row in conn.execute("SELECT * FROM core_instruments")}
    assert rows["600000.SH"]["name"] == "浦发银行"
    assert rows["600000.SH"]["name_en"] == "SPD Bank"
    assert rows["600000.SH"]["industry_l1"] is None
    assert rows["000002.SZ"]["governance_flag"] == "active"
    assert rows["000001.SH"]["name"] == "上证指数"
    assert rows["000001.SH"]["instrument_type"] == "index"
    assert rows["510300.SH"]["instrument_type"] == "etf"
    assert rows["00700.HK"]["name"] == "腾讯"
    assert rows["688001.SH"]["exchange"] == "SSE"
    assert rows["688001.SH"]["list_board"] == "科创板"
    assert rows["688001.SH"]["instrument_type"] == "equity"
    mirror = conn.execute("SELECT industry FROM a_stock_basic WHERE ts_code='600000.SH'").fetchone()
    assert mirror["industry"] == "银行"
    assert conn.execute("SELECT COUNT(*) FROM core_instruments").fetchone()[0] == 7
    conn.close()


def test_backfill_demotes_when_complete_and_empty_upstream_is_a_noop(tmp_path):
    path = str(tmp_path / "full.db")
    _seed(path)

    def fetcher(status):
        if status == "L":
            return [{"ts_code": "600000.SH", "name": "浦发银行", "list_status": "L", "exchange": "SSE"}]
        if status == "D":
            return [{"ts_code": "600001.SH", "name": "退市", "list_status": "D"}]
        return [{"ts_code": "600002.SH", "name": "暂停", "list_status": "P"}]

    summary = run_a_stock_basic(full=True, db_path=path, fetcher=fetcher, min_listed_rows=1, status_sleep_s=0)
    assert summary["reconcile_applied"] is True
    assert summary["statuses_covered"] == ["L", "D", "P"]
    assert summary["deleted"] == 0
    conn = sqlite3.connect(path)
    flag = conn.execute(
        "SELECT governance_flag FROM core_instruments WHERE symbol='000002.SZ'"
    ).fetchone()[0]
    quarantine = conn.execute(
        "SELECT governance_flag FROM core_instruments WHERE symbol='600519.SH'"
    ).fetchone()[0]
    missing = conn.execute(
        "SELECT COUNT(*) FROM core_instruments WHERE symbol='600001.SH'"
    ).fetchone()[0]
    assert flag == "unclassified"
    assert quarantine == "quarantine"
    assert missing == 0
    conn.close()

    empty = run_a_stock_basic(db_path=path, fetcher=lambda status: [], min_listed_rows=1)
    assert empty["ok"] is False
    assert empty["reconcile_blocked"] == "empty_upstream"
    assert empty["deleted"] == 0


def test_schedule_refreshes_statuses_without_backfill_and_phase2a_stays_disabled_in_seed():
    command = SOURCE_COMMANDS["a_stock_basic"]
    assert command[1:] == ["crawl/crawl_a_stock_basic.py", "--refresh-statuses"]
    assert "--backfill" not in command
    task = BUILTIN_CRON_TASKS["a_stock_basic"]
    assert task["enabled"] == 0
    assert task["cron_expr"] == "10 16 * * 0-4"
    item = next(row for row in SYNC_DEFINITIONS if row.key == "event_a_stock_basic")
    assert validate_definition(item) == []
    assert item.version == 1
    assert item.cron_expr == "10 16 * * 0-4"
    assert item.params["apply_master"] == "listed_snapshot_no_demote"
    assert item.params["live_writer"] == "sync_definition.event_a_stock_basic"
    assert item.params["write_targets"]["mirror"] == ["a_stock_basic"]
    assert item.params["write_targets"]["canonical"] == ["core_instruments"]
    assert "DELETE FROM" not in inspect.getsource(plan_a_equity_master).upper()
    assert "DELETE FROM" not in inspect.getsource(apply_a_equity_master_plan).upper()


def _db_snapshot(path):
    with sqlite3.connect(path) as conn:
        return (conn.execute('SELECT * FROM a_stock_basic ORDER BY ts_code').fetchall(),
                conn.execute('SELECT * FROM core_instruments ORDER BY id').fetchall())


def _seed_stale_mirror(path):
    with sqlite3.connect(path) as conn:
        conn.executemany('INSERT INTO a_stock_basic(ts_code,name,list_status,cached_at) VALUES(?,?,?,?)', [
            ('600000.SH', 'Old listed to paused', 'L', '2026-10-01 09:00:00'),
            ('600519.SH', 'Old listed to delisted', 'L', '2026-10-01 09:00:00'),
            ('920001.BJ', 'Old paused', 'P', '2026-10-01 09:00:00'),
            ('600099.SH', 'Not returned, do not forge freshness', 'P', '2026-10-01 09:00:00'),
        ])


def test_explicit_upsert_only_plan_never_demotes_even_with_all_statuses_and_floor_met():
    plan = plan_a_equity_master([_listed('600000', 'Current listed')],
        [_equity(1, '600000', 'SH', 'Old name'), _equity(2, '000002', 'SZ', 'Absent core-only')],
        statuses_covered=('L', 'D', 'P'), min_listed_rows=1, allow_reconcile=False)
    assert plan['reconcile_applied'] is False
    assert plan['reconcile_blocked'] == 'upsert_only'
    assert plan['stats']['core_only_demoted'] == 0
    assert plan['core_only'][0]['action'] == 'keep'
    assert plan['updates'][0]['fields']['name'] == 'Current listed'


def test_refresh_statuses_really_updates_l_to_p_d_and_paused_without_demoting_absent_core(tmp_path, monkeypatch):
    path = str(tmp_path / 'refresh.db')
    _seed(path)
    _seed_stale_mirror(path)
    stamp = '2026-11-03 16:12:00'
    monkeypatch.setattr(crawler, '_now_cached_at', lambda: stamp)
    calls = []
    def fetch(status):
        calls.append(status)
        return {
            'L': [{'ts_code': '688001.SH', 'name': 'Synthetic new listed', 'list_status': 'L'}],
            'D': [{'ts_code': '600519.SH', 'name': 'Synthetic now delisted', 'list_status': 'D', 'delist_date': '20261030'}],
            # Missing list_status is stamped only from its actual P request.
            'P': [{'ts_code': '600000.SH', 'name': 'Synthetic now paused'},
                  {'ts_code': '920001.BJ', 'name': 'Synthetic still paused', 'list_status': 'P'}],
        }[status]
    summary = run_a_stock_basic(refresh_statuses=True, db_path=path, fetcher=fetch, min_listed_rows=1)
    assert calls == ['L', 'D', 'P']
    assert summary['ok'] is True and summary['mode'] == 'refresh-statuses'
    assert summary['statuses_covered'] == ['L', 'D', 'P']
    assert summary['written'] == 4 and summary['deleted'] == 0
    assert summary['reconcile_applied'] is False and summary['reconcile_blocked'] == 'upsert_only'
    assert summary['master']['core_only_demoted'] == 0
    with sqlite3.connect(path) as conn:
        conn.row_factory = sqlite3.Row
        mirror = {row['ts_code']: dict(row) for row in conn.execute('SELECT * FROM a_stock_basic')}
        core = {row['symbol']: dict(row) for row in conn.execute('SELECT * FROM core_instruments')}
    for code in ('688001.SH', '600519.SH', '600000.SH', '920001.BJ'):
        assert mirror[code]['cached_at'] == stamp
    assert mirror['600000.SH']['list_status'] == 'P'
    assert mirror['600519.SH']['list_status'] == 'D'
    assert mirror['920001.BJ']['list_status'] == 'P'
    assert mirror['600099.SH']['cached_at'] == '2026-10-01 09:00:00'
    assert mirror['600099.SH']['list_status'] == 'P'
    assert core['600000.SH']['list_status'] == 'P'
    assert core['600519.SH']['list_status'] == 'D'
    assert core['600519.SH']['governance_flag'] == 'quarantine'
    assert core['000002.SZ']['governance_flag'] == 'active'
    assert core['688001.SH']['instrument_type'] == 'equity'
    assert core['000001.SH']['instrument_type'] == 'index'
    assert core['510300.SH']['instrument_type'] == 'etf'
    assert core['00700.HK']['name'] == '腾讯'


def test_refresh_request_failure_never_partially_refreshes_cached_at(tmp_path, monkeypatch, capsys):
    path = str(tmp_path / 'fetch-failure.db')
    _seed(path)
    _seed_stale_mirror(path)
    before = _db_snapshot(path)
    calls = []
    def fetch(status):
        calls.append(status)
        if status == 'D':
            raise RuntimeError('synthetic D request failure')
        return [{'ts_code': '600000.SH', 'name': 'Fetched L must not be written', 'list_status': 'L'}]
    with pytest.raises(RuntimeError, match='synthetic D request failure'):
        run_refresh_statuses(db_path=path, fetcher=fetch)
    assert calls == ['L', 'D']
    assert _db_snapshot(path) == before
    monkeypatch.setattr(crawler, 'fetch_a_stock_basic_status', fetch)
    assert crawler.main(['--refresh-statuses', '--db-path', path, '--status-sleep', '0']) == 1
    assert json.loads(capsys.readouterr().out)['ok'] is False
    assert _db_snapshot(path) == before


@pytest.mark.parametrize('mode', [[], ['--backfill'], ['--refresh-statuses']])
def test_empty_upstream_modes_fail_cli_without_refreshing_or_deleting(tmp_path, monkeypatch, capsys, mode):
    path = str(tmp_path / 'empty-source.db')
    _seed(path)
    _seed_stale_mirror(path)
    before = _db_snapshot(path)
    monkeypatch.setattr(crawler, 'fetch_a_stock_basic_status', lambda _status: [])
    assert crawler.main([*mode, '--db-path', path, '--status-sleep', '0']) == 1
    summary = json.loads(capsys.readouterr().out)
    assert summary['ok'] is False and summary['fetched'] == summary['written'] == 0
    assert summary['deleted'] == 0 and summary['reconcile_blocked'] == 'empty_upstream'
    assert _db_snapshot(path) == before


@pytest.mark.parametrize('source_status', ['invalid_status', 'P'])
def test_refresh_rejects_unknown_or_wrong_bucket_status_before_any_write(tmp_path, monkeypatch, capsys, source_status):
    path = str(tmp_path / 'invalid-status.db')
    _seed(path)
    _seed_stale_mirror(path)
    before = _db_snapshot(path)
    monkeypatch.setattr(crawler, 'fetch_a_stock_basic_status', lambda status: [
        {'ts_code': '600000.SH', 'name': 'Synthetic invalid status', 'list_status': source_status}
    ] if status == 'L' else [])
    assert crawler.main(['--refresh-statuses', '--db-path', path, '--status-sleep', '0']) == 1
    summary = json.loads(capsys.readouterr().out)
    assert summary['ok'] is False and summary['fetched'] == 0
    assert 'invalid status' in summary['error']
    assert _db_snapshot(path) == before


@pytest.mark.parametrize('mode', [[], ['--backfill'], ['--refresh-statuses']])
def test_nonempty_but_unusable_source_fails_cli_without_forging_freshness(tmp_path, monkeypatch, capsys, mode):
    path = str(tmp_path / 'malformed-source.db')
    _seed(path)
    _seed_stale_mirror(path)
    before = _db_snapshot(path)
    monkeypatch.setattr(crawler, 'fetch_a_stock_basic_status', lambda status: [
        {'ts_code': 'not_a_stock', 'name': 'Synthetic unusable record', 'list_status': status}])
    assert crawler.main([*mode, '--db-path', path, '--status-sleep', '0']) == 1
    summary = json.loads(capsys.readouterr().out)
    assert summary['ok'] is False and summary['fetched'] > 0 and summary['written'] == 0
    assert summary['deleted'] == 0 and summary['reconcile_applied'] is False
    assert _db_snapshot(path) == before


def test_refresh_keeps_l_first_duplicate_and_empty_d_p_buckets_are_allowed(tmp_path):
    path = str(tmp_path / 'duplicate.db')
    _seed(path)
    def fetch(status):
        return [{'ts_code': '600000.SH', 'name': f'Synthetic {status}', 'list_status': status}] if status != 'P' else []
    summary = run_refresh_statuses(db_path=path, fetcher=fetch, min_listed_rows=1)
    assert summary['ok'] is True and summary['fetched'] == summary['written'] == 1
    assert summary['statuses_covered'] == ['L', 'D', 'P']
    with sqlite3.connect(path) as conn:
        assert conn.execute("SELECT name,list_status FROM a_stock_basic WHERE ts_code='600000.SH'").fetchone() == ('Synthetic L', 'L')
        assert conn.execute("SELECT governance_flag FROM core_instruments WHERE symbol='000002.SZ'").fetchone()[0] == 'active'


def test_refresh_sleep_defaults_and_override_use_fake_fetches_without_waiting(tmp_path, monkeypatch):
    path = str(tmp_path / 'sleep.db')
    _seed(path)
    sleeps = []
    monkeypatch.setattr(crawler.time, 'sleep', sleeps.append)
    def fetch(status):
        return [_listed('600000', 'Synthetic current')] if status == 'L' else []
    monkeypatch.setattr(crawler, 'fetch_a_stock_basic_status', fetch)
    assert run_refresh_statuses(db_path=path, apply_master=False)['ok'] is True
    assert sleeps == [crawler.STATUS_FETCH_SLEEP_S, crawler.STATUS_FETCH_SLEEP_S]
    sleeps.clear()
    assert run_refresh_statuses(db_path=path, apply_master=False, fetcher=fetch)['ok'] is True
    assert sleeps == []
    assert run_refresh_statuses(db_path=path, apply_master=False, fetcher=fetch, status_sleep_s=3.5)['ok'] is True
    assert sleeps == [3.5, 3.5]


def test_refresh_can_update_only_mirror_and_cli_passes_sleep_option(tmp_path, monkeypatch, capsys):
    path = str(tmp_path / 'mirror-only.db')
    _seed(path)
    before_core = _db_snapshot(path)[1]
    sleeps = []
    monkeypatch.setattr(crawler.time, 'sleep', sleeps.append)
    monkeypatch.setattr(crawler, 'fetch_a_stock_basic_status', lambda status: [
        {'ts_code': '600000.SH', 'name': 'Mirror-only paused', 'list_status': 'P'}] if status == 'P' else [])
    assert crawler.main(['--refresh-statuses', '--no-apply-master', '--db-path', path, '--status-sleep', '2']) == 0
    summary = json.loads(capsys.readouterr().out)
    assert summary['ok'] is True and summary['statuses_covered'] == ['L', 'D', 'P']
    assert sleeps == [2.0, 2.0]
    assert _db_snapshot(path)[1] == before_core
    with sqlite3.connect(path) as conn:
        assert conn.execute("SELECT list_status FROM a_stock_basic WHERE ts_code='600000.SH'").fetchone()[0] == 'P'


def test_apply_only_nonempty_mirror_remains_successful_without_refreshing_cached_at(tmp_path):
    path = str(tmp_path / 'apply-existing.db')
    _seed(path)
    _seed_stale_mirror(path)
    original_mirror = _db_snapshot(path)[0]
    summary = run_a_stock_basic(apply_only=True, db_path=path, min_listed_rows=1)
    assert summary['ok'] is True and summary['mode'] == 'apply-only'
    assert summary['fetched'] == 4 and summary['written'] == 0
    assert summary['reconcile_applied'] is False
    assert _db_snapshot(path)[0] == original_mirror


@pytest.mark.parametrize('other', ['--backfill', '--full', '--apply-only'])
def test_refresh_mode_cannot_accidentally_select_reconciling_or_apply_only_mode(other):
    with pytest.raises(SystemExit) as error:
        crawler.main(['--refresh-statuses', other])
    assert error.value.code == 2
    with pytest.raises(ValueError, match='cannot be combined'):
        run_a_stock_basic(refresh_statuses=True, full=other != '--apply-only', apply_only=other == '--apply-only')


def test_apply_only_empty_mirror_keeps_rows(tmp_path):
    from crawl.crawl_a_stock_basic import main

    path = str(tmp_path / "empty.db")
    raw = sqlite3.connect(path)
    raw.executescript(CORE_DDL)
    raw.execute(
        "INSERT INTO core_instruments (id,symbol,code,market,name,instrument_type,governance_flag,is_index) "
        "VALUES (1,'600000.SH','600000','SH','保持','equity','active',0)"
    )
    raw.commit()
    raw.close()
    assert main(["--apply-only", "--db-path", path, "--min-listed", "1"]) == 1
    conn = sqlite3.connect(path)
    assert conn.execute("SELECT name, governance_flag FROM core_instruments").fetchone() == ("保持", "active")
    conn.close()
