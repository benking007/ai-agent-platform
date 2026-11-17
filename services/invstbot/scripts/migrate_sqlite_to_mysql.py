#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""一次性：把 data/myfund.db 24 表导入 MySQL myfund。时间字段 UTC → +8h。

凭据只从环境变量 / .env 读取，不打印密码。
用法：
  .venv/bin/python scripts/migrate_sqlite_to_mysql.py
  .venv/bin/python scripts/migrate_sqlite_to_mysql.py --dry-run
"""
from __future__ import annotations

import argparse
import os
import sqlite3
import sys
from datetime import datetime, timedelta
from pathlib import Path

import pymysql

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app import config  # noqa: E402
from app.db import _mysql_drop_all, get_conn, init_db, is_mysql  # noqa: E402
from app.schema_mysql import MYSQL_TABLES  # noqa: E402

IMPORT_ORDER = list(reversed(MYSQL_TABLES))
SHIFT_COLS = {
    "created_at",
    "updated_at",
    "approved_at",
    "started_at",
    "finished_at",
    "confirmed_at",
    "sent_at",
    "build_started_at",
}
SKIP_INSERT_COLS = {"is_default_key"}
BATCH = 500


def _shift_utc(value: object) -> object:
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return value
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M:%S.%f"):
        try:
            dt = datetime.strptime(text[:26], fmt)
            return (dt + timedelta(hours=8)).strftime("%Y-%m-%d %H:%M:%S")
        except ValueError:
            continue
    try:
        dt = datetime.fromisoformat(text.replace("Z", "+00:00").replace("T", " ")[:19])
        return (dt + timedelta(hours=8)).strftime("%Y-%m-%d %H:%M:%S")
    except ValueError:
        return value


def _raw_mysql():
    return pymysql.connect(
        host=config.MYFUND_DB_HOST,
        port=int(config.MYFUND_DB_PORT),
        user=config.MYFUND_DB_USER,
        password=config.MYFUND_DB_PASSWORD,
        database=config.MYFUND_DB_NAME,
        charset="utf8mb4",
        autocommit=False,
        connect_timeout=15,
        read_timeout=120,
        write_timeout=120,
    )


def migrate(sqlite_path: Path, dry_run: bool = False) -> list[tuple[str, int, int, bool]]:
    if not sqlite_path.is_file():
        raise FileNotFoundError(f"SQLite 不存在: {sqlite_path}")
    if not is_mysql():
        raise RuntimeError("请设置 DB_ENGINE=mysql 后执行迁移")

    src = sqlite3.connect(str(sqlite_path))
    src.row_factory = sqlite3.Row
    src_tables = {
        r[0]
        for r in src.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
        )
    }
    report: list[tuple[str, int, int, bool]] = []

    if not dry_run:
        if os.environ.get("MYFUND_MIGRATE_RECREATE") == "1":
            with get_conn() as conn:
                _mysql_drop_all(conn)
        init_db()

    dst = _raw_mysql()
    cur = dst.cursor()
    if not dry_run:
        cur.execute("SET FOREIGN_KEY_CHECKS = 0")
        cur.execute("SET time_zone = '+08:00'")
    try:
        for table in IMPORT_ORDER:
            if table not in src_tables:
                report.append((table, 0, 0, True))
                print(f"skip {table} (absent in sqlite)", flush=True)
                continue
            src_info = src.execute(f'PRAGMA table_info("{table}")').fetchall()
            src_cols = [r[1] for r in src_info if r[1] not in SKIP_INSERT_COLS]
            rows = src.execute(f'SELECT * FROM "{table}"').fetchall()
            src_n = len(rows)
            if dry_run:
                report.append((table, src_n, -1, True))
                print(f"dry {table} src={src_n}", flush=True)
                continue
            cur.execute(
                "SELECT COLUMN_NAME FROM information_schema.columns "
                "WHERE table_schema = DATABASE() AND table_name = %s",
                (table,),
            )
            dst_all = {r[0] for r in cur.fetchall()}
            dst_cols = [c for c in src_cols if c in dst_all]
            cur.execute(f"DELETE FROM `{table}`")
            if rows and dst_cols:
                col_sql = ", ".join(f"`{c}`" for c in dst_cols)
                ph = ", ".join(["%s"] * len(dst_cols))
                sql = f"INSERT INTO `{table}` ({col_sql}) VALUES ({ph})"
                batch = []
                for row in rows:
                    vals = []
                    for c in dst_cols:
                        v = row[c]
                        if c in SHIFT_COLS:
                            v = _shift_utc(v)
                        vals.append(v)
                    batch.append(vals)
                for i in range(0, len(batch), BATCH):
                    cur.executemany(sql, batch[i : i + BATCH])
            cur.execute(f"SELECT COUNT(*) FROM `{table}`")
            dst_n = int(cur.fetchone()[0])
            ok = src_n == dst_n
            report.append((table, src_n, dst_n, ok))
            print(f"{'OK' if ok else 'DIFF'} {table} src={src_n} dst={dst_n}", flush=True)
        if not dry_run:
            cur.execute("SET FOREIGN_KEY_CHECKS = 1")
            dst.commit()
    except Exception:
        dst.rollback()
        raise
    finally:
        cur.close()
        dst.close()
        src.close()
    return report


def main() -> int:
    parser = argparse.ArgumentParser(description="SQLite → MySQL 数据迁移")
    parser.add_argument("--sqlite", default=str(ROOT / "data" / "myfund.db"))
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument(
        "--recreate",
        action="store_true",
        help="先 DROP 24 张表再 init_db（空库或需重建 DDL 时用）",
    )
    args = parser.parse_args()
    if args.recreate:
        os.environ["MYFUND_MIGRATE_RECREATE"] = "1"
    print(
        f"engine={config.DB_ENGINE} host={config.MYFUND_DB_HOST} "
        f"db={config.MYFUND_DB_NAME} sqlite={args.sqlite}",
        flush=True,
    )
    report = migrate(Path(args.sqlite), dry_run=args.dry_run)
    print(f"{'table':<28} {'src':>8} {'dst':>8} ok")
    all_ok = True
    for name, src_n, dst_n, ok in report:
        print(f"{name:<28} {src_n:>8} {dst_n:>8} {'Y' if ok else 'N'}")
        all_ok = all_ok and ok
    print("ALL_OK" if all_ok else "MISMATCH", flush=True)
    return 0 if all_ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
