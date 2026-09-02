#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
SQLite → MySQL (阿里云 RDS) 数据迁移脚本。

用法：
  1. 配置 .env 文件（DB_TYPE=mysql, DB_HOST, DB_PORT, DB_NAME, DB_USER, DB_PASSWORD）
  2. python3 scripts/migrate_sqlite_to_mysql.py [--sqlite-path data/fin_data.db] [--dry-run]

流程：
  1. 连接 SQLite 源库，枚举所有表
  2. 连接 MySQL 目标库，建表（使用 adapt_schema 自动转换）
  3. 逐表读取 SQLite 数据，批量 INSERT 到 MySQL
  4. 输出每表迁移行数汇总

注意：
  - 不删除 MySQL 目标库已有数据（INSERT IGNORE 模式）
  - 需要先确保 .env 配置正确且 MySQL 服务可达
  - ths_flash 表的 id 是来自上游的大整数主键（非自增），迁移时保留原值
"""

from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys
import time

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, _ROOT)

from core.db_config import DB_SQLITE_PATH, is_mysql


def get_sqlite_conn(path: str) -> sqlite3.Connection:
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    return conn


def get_mysql_conn():
    import pymysql
    import pymysql.cursors
    from core.db_config import (
        DB_CHARSET,
        DB_HOST,
        DB_NAME,
        DB_PASSWORD,
        DB_PORT,
        DB_USER,
    )
    from core.db_connection import get_connection
    return get_connection(
        host=DB_HOST, port=DB_PORT, user=DB_USER, password=DB_PASSWORD,
        database=DB_NAME, charset=DB_CHARSET,
        cursorclass=pymysql.cursors.DictCursor,
        autocommit=False,
    )


SKIP_TABLES = {"sqlite_sequence"}

# 表的迁移顺序（有外键依赖的放后面）
TABLE_ORDER = [
    "ths_flash",
    "yp_topic_daily", "yp_topic_stocks",
    "xuangubao_pool",
    "eastmoney_org_trade",
    "emo_mover_interpret",
    "sentiment_popular",
    "sentiment_cache",
    "daily_kline", "kline_stats",
    "market_calendar",
    "industry_categories", "industry_leaders", "industry_leader_history",
    "cron_tasks", "cron_logs",
    "paper_strategy_runs", "paper_positions", "paper_trades",
    "paper_position_snapshots", "paper_position_signals",
]


def list_sqlite_tables(conn: sqlite3.Connection) -> list[str]:
    rows = conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' ORDER BY name"
    ).fetchall()
    return [r["name"] for r in rows if r["name"] not in SKIP_TABLES]


def get_column_names(conn: sqlite3.Connection, table: str) -> list[str]:
    rows = conn.execute(f"PRAGMA table_info([{table}])").fetchall()
    return [r["name"] for r in rows]


def create_mysql_tables(mysql_conn, sqlite_conn: sqlite3.Connection):
    """
    在 MySQL 中建表。优先使用代码中的 SCHEMA_SQL（最新定义），
    回退到 SQLite master 中的建表 SQL。
    """
    from core.db_connection import adapt_schema, execute_schema
    cursor = mysql_conn.cursor()

    # 1) 用代码中最新的 schema 建表（涵盖所有列包括 crawl_date 等）
    try:
        from core.db import SCHEMA_SQL as main_schema
        for stmt in main_schema.split(";"):
            stmt = stmt.strip()
            if not stmt or stmt.upper().startswith("PRAGMA"):
                continue
            mysql_sql = adapt_schema(stmt + ";")
            try:
                cursor.execute(mysql_sql.rstrip(";"))
            except Exception as e:
                if "1050" not in str(e):
                    print(f"  [WARN] 建表: {e}")
        mysql_conn.commit()
    except Exception as e:
        print(f"  [WARN] 主 schema 建表失败，回退到 SQLite master: {e}")

    # 2) 确保 _ensure_yp_topic_tables 中的辅助表也建好
    try:
        from core.db import _ensure_yp_topic_tables
    except ImportError:
        pass

    # 3) industry_leaders 表
    try:
        from industry_leaders.schema import SCHEMA_SQL as il_schema
        for stmt in il_schema.split(";"):
            stmt = stmt.strip()
            if not stmt or stmt.upper().startswith(("PRAGMA", "CREATE INDEX")):
                continue
            mysql_sql = adapt_schema(stmt + ";")
            try:
                cursor.execute(mysql_sql.rstrip(";"))
            except Exception as e:
                if "1050" not in str(e):
                    print(f"  [WARN] IL建表: {e}")
        mysql_conn.commit()
    except Exception as e:
        print(f"  [WARN] industry_leaders schema: {e}")

    # 4) cron 表
    try:
        from cron.cron_store import CRON_SCHEMA
        for stmt in CRON_SCHEMA.split(";"):
            stmt = stmt.strip()
            if not stmt:
                continue
            mysql_sql = adapt_schema(stmt + ";")
            try:
                cursor.execute(mysql_sql.rstrip(";"))
            except Exception as e:
                if "1050" not in str(e):
                    print(f"  [WARN] cron建表: {e}")
        mysql_conn.commit()
    except Exception as e:
        print(f"  [WARN] cron schema: {e}")

    # 5) 从 SQLite master 补充索引
    idx_rows = sqlite_conn.execute(
        "SELECT sql FROM sqlite_master WHERE type='index' AND sql IS NOT NULL"
    ).fetchall()
    for r in idx_rows:
        idx_sql = r["sql"]
        if not idx_sql:
            continue
        try:
            cursor.execute(idx_sql)
        except Exception:
            pass
    mysql_conn.commit()

    # 6) 补列：确保目标表包含源表所有列（ALTER TABLE ADD COLUMN）
    all_tables = list_sqlite_tables(sqlite_conn)
    for table in all_tables:
        src_cols = get_column_names(sqlite_conn, table)
        dst_cols = get_mysql_columns(mysql_conn, table)
        if not dst_cols:
            continue
        for col in src_cols:
            if col not in dst_cols:
                try:
                    cursor.execute(f"ALTER TABLE `{table}` ADD COLUMN `{col}` TEXT")
                    print(f"  [ADD] {table}.{col}")
                except Exception:
                    pass
    mysql_conn.commit()


def get_mysql_columns(mysql_conn, table: str) -> list[str]:
    """获取 MySQL 目标表的列名。"""
    cursor = mysql_conn.cursor()
    try:
        cursor.execute(f"SHOW COLUMNS FROM `{table}`")
        rows = cursor.fetchall()
        return [r["Field"] for r in rows]
    except Exception:
        return []


def migrate_table(
    sqlite_conn: sqlite3.Connection,
    mysql_conn,
    table: str,
    batch_size: int = 500,
    dry_run: bool = False,
) -> int:
    src_cols = get_column_names(sqlite_conn, table)
    if not src_cols:
        return 0

    total = sqlite_conn.execute(f"SELECT count(*) FROM [{table}]").fetchone()[0]
    if total == 0:
        return 0

    # 取 MySQL 目标表实际列名，只迁移两边都有的列
    if mysql_conn:
        dst_cols = get_mysql_columns(mysql_conn, table)
        if dst_cols:
            common = [c for c in src_cols if c in dst_cols]
            if not common:
                print(f"    [WARN] {table}: 源/目标无共同列，跳过")
                return 0
            if len(common) < len(src_cols):
                missing = set(src_cols) - set(common)
                print(f"    [INFO] {table}: 目标表缺列 {missing}，仅迁移 {len(common)} 列")
            cols = common
        else:
            cols = src_cols
    else:
        cols = src_cols

    placeholders = ", ".join(["%s"] * len(cols))
    col_list = ", ".join([f"`{c}`" for c in cols])
    select_list = ", ".join([f"[{c}]" for c in cols])
    insert_sql = f"INSERT IGNORE INTO `{table}` ({col_list}) VALUES ({placeholders})"

    cursor = mysql_conn.cursor() if mysql_conn else None
    offset = 0
    migrated = 0

    while offset < total:
        rows = sqlite_conn.execute(
            f"SELECT {select_list} FROM [{table}] LIMIT {batch_size} OFFSET {offset}"
        ).fetchall()
        if not rows:
            break

        batch = []
        for r in rows:
            values = tuple(r[c] for c in cols)
            batch.append(values)

        if not dry_run and cursor:
            try:
                cursor.executemany(insert_sql, batch)
                mysql_conn.commit()
            except Exception as e:
                print(f"    [ERROR] {table} batch at offset {offset}: {e}")
                mysql_conn.rollback()

        migrated += len(batch)
        offset += batch_size

    return migrated


def main():
    ap = argparse.ArgumentParser(description="SQLite → MySQL 数据迁移")
    ap.add_argument("--sqlite-path", default=DB_SQLITE_PATH, help="SQLite 数据库路径")
    ap.add_argument("--dry-run", action="store_true", help="仅统计不写入")
    ap.add_argument("--tables", default="", help="仅迁移指定表（逗号分隔），留空=全部")
    args = ap.parse_args()

    if not os.path.exists(args.sqlite_path):
        print(f"[ERROR] SQLite 文件不存在: {args.sqlite_path}")
        sys.exit(1)

    print(f"=== SQLite → MySQL 迁移 ===")
    print(f"源: {args.sqlite_path}")
    if args.dry_run:
        print("[DRY-RUN] 不会写入 MySQL")

    sqlite_conn = get_sqlite_conn(args.sqlite_path)
    all_tables = list_sqlite_tables(sqlite_conn)
    print(f"SQLite 表: {len(all_tables)} 张")

    target_tables = all_tables
    if args.tables:
        target_tables = [t.strip() for t in args.tables.split(",") if t.strip()]

    ordered = [t for t in TABLE_ORDER if t in target_tables]
    remaining = [t for t in target_tables if t not in ordered]
    target_tables = ordered + remaining

    if not args.dry_run:
        if not is_mysql():
            print("[ERROR] .env 中 DB_TYPE 不是 mysql，请先配置")
            sys.exit(1)
        mysql_conn = get_mysql_conn()
        print(f"目标: MySQL {os.environ.get('DB_HOST','')}:{os.environ.get('DB_PORT','')}/{os.environ.get('DB_NAME','')}")
        print("建表...")
        create_mysql_tables(mysql_conn, sqlite_conn)
    else:
        mysql_conn = None

    print(f"\n迁移 {len(target_tables)} 张表:")
    total_rows = 0
    for table in target_tables:
        start = time.time()
        src_count = sqlite_conn.execute(f"SELECT count(*) FROM [{table}]").fetchone()[0]
        if src_count == 0:
            print(f"  {table}: 0 rows (skip)")
            continue
        if mysql_conn:
            n = migrate_table(sqlite_conn, mysql_conn, table, dry_run=args.dry_run)
        else:
            n = src_count
        elapsed = time.time() - start
        print(f"  {table}: {n}/{src_count} rows ({elapsed:.1f}s)")
        total_rows += n

    print(f"\n=== 完成: {total_rows} rows 迁移 ===")
    sqlite_conn.close()
    if mysql_conn:
        mysql_conn.close()


if __name__ == "__main__":
    main()
