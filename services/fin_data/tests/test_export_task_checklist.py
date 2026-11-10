from __future__ import annotations

import csv
import sqlite3

from scripts import export_task_checklist as checklist


def test_every_row_has_a_chinese_name_and_open_platform_builtins_yield_to_the_collector():
    rows = checklist.build_rows()
    assert rows and all(row["中文名称"] for row in rows)
    by_id = {(row["平面"], row["任务ID"]): row for row in rows}
    assert by_id[("APScheduler 内置任务", "mkt_hk_metrics")]["建议"] == "停用"
    assert by_id[("APScheduler 内置任务", "rt_a_stock_feed")]["重复情况"] == "独立采集服务:market-rt_stock"
    assert by_id[("APScheduler 内置任务", "ths_flash")]["建议"] == "保留"
    assert by_id[("独立采集服务", "base-industry-SW2021")]["中文名称"] == "申万行业分类（SW2021）"
    assert ("只有命令、无内置行", "reversal_pick_v2") not in by_id
    strategy = next(row for (plane, task_id), row in by_id.items() if task_id.startswith("strategy:")
                    and row["中文名称"].startswith("反转选股"))
    assert (strategy["平面"], strategy["建议"]) == ("系统 crontab", "保留")
    assert by_id[("版本化同步定义", "event_us_basic@1")]["建议"] == "保留"
    assert all(row["决定"] == "" for row in rows)


def test_master_data_moves_to_sync_definitions_and_each_dataset_keeps_one_writer():
    by_id = {(row["平面"], row["任务ID"]): row for row in checklist.build_rows()}
    assert by_id[("APScheduler 内置任务", "a_stock_basic")]["建议"] == "停用"
    assert by_id[("APScheduler 内置任务", "a_stock_basic")]["代码默认启用"] == "否"
    assert by_id[("版本化同步定义", "event_hsgt@2")]["建议"] == "启用"
    assert by_id[("版本化同步定义", "event_a_stock_basic@1")]["建议"] == "启用"
    assert by_id[("APScheduler 内置任务", "tushare_announcements_daily")]["建议"] == "停用"
    assert by_id[("APScheduler 内置任务", "aspd_announcements_daily")]["建议"] == "保留"
    assert by_id[("版本化同步定义", "a_eod_bundle@1")]["建议"] == "停用"
    assert by_id[("进程内硬编码", "ops_incremental_daily_1510")]["建议"] == "保留"
    assert by_id[("进程内硬编码", "data_mirror_daily_refresh")]["建议"] == "改造"


def test_database_rows_fill_production_state_and_database_only_tasks(tmp_path):
    rows = checklist.build_rows([
        {"id": 7, "source_id": "ths_flash", "label": "x", "cron_expr": "*/15 * * * *", "enabled": 0, "builtin_key": "ths_flash"},
        {"id": 99, "source_id": "cleanup_tables", "label": "运维手工清理", "cron_expr": "0 3 * * *", "enabled": 1, "builtin_key": None},
    ])
    builtin = next(r for r in rows if r["任务ID"] == "ths_flash")
    assert (builtin["生产启用"], builtin["生产触发"]) == ("否", "*/15 * * * *")
    extra = next(r for r in rows if r["任务ID"] == "cron_tasks#99")
    assert (extra["平面"], extra["中文名称"], extra["建议"], extra["生产启用"]) == ("仅生产库", "运维手工清理", "待确认", "是")
    assert extra["命令签名"] == "scripts.cleanup_tables --apply"

    csv_path, md_path = tmp_path / "list.csv", tmp_path / "list.md"
    checklist.write_csv(rows, csv_path)
    checklist.write_markdown(rows, md_path, from_db=True)
    with csv_path.open(encoding="utf-8-sig") as handle:
        assert len(list(csv.DictReader(handle))) == len(rows)
    assert "## 仅生产库（1）" in md_path.read_text(encoding="utf-8")


def test_database_read_is_a_read_only_select(monkeypatch, tmp_path):
    import core.db_connection as db_connection

    path = tmp_path / "cron.db"
    with sqlite3.connect(path) as conn:
        conn.execute("CREATE TABLE cron_tasks(id INTEGER, source_id TEXT, label TEXT, cron_expr TEXT, enabled INTEGER, builtin_key TEXT)")
        conn.execute("INSERT INTO cron_tasks VALUES(1,'ths_flash','快讯','*/10 * * * *',1,'ths_flash')")
    monkeypatch.setattr(db_connection, "get_connection", lambda: _sqlite(path))
    assert checklist.load_database_rows()[0]["source_id"] == "ths_flash"


def _sqlite(path):
    from core.db_connection import _SQLiteConnectionWrapper

    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    return _SQLiteConnectionWrapper(conn)


def test_trigger_text_is_readable():
    assert checklist.trigger_text("every 21600s") == "每 6 小时"
    assert checklist.trigger_text("every 20s") == "每 20 秒"
    assert checklist.trigger_text("long-running") == "常驻循环"
    assert checklist.trigger_text("30 15 * * 0-4") == "30 15 * * 0-4"
