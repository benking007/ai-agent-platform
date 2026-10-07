#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
cleanup_tables.py — 按 retention 天数定期清理 fin-data MySQL 库的旧数据。

设计：
  - 配置在 config/cleanup_config.json，每张表显式声明 column/type/retention_days
  - 保留天数偏保守（见配置里的 _note），避免一次清掉排障需要的历史
  - 默认 dry-run（打印 would_delete），加 --apply 才真实 DELETE；apply 前也会先打 would_delete
  - DELETE 按 LIMIT 分批提交，避免首跑积压时长时间锁表
  - 计数兼容 DictCursor（列名）和元组游标（row[0]）；不能对 dict 用下标 0
  - DELETE 后跑 OPTIMIZE TABLE 让 InnoDB 把空间还给 OS
  - 输出结构化日志（每张表一行 + 合计），方便注册成 cron_tasks 后查 cron_logs

用法：
  python3 cleanup_tables.py                # dry-run（默认）
  python3 cleanup_tables.py --apply        # 真实清理
  python3 cleanup_tables.py --table cron_logs --apply   # 仅清单表

退出码：0=成功；1=配置错或连接错；2=部分表清理失败（其余仍会尝试）。
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path

# 直接走 raw pymysql，不经 db_connection 的 _adapt_sql 包装层
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import pymysql
from core.db_config import DB_CHARSET, DB_HOST, DB_NAME, DB_PORT, DB_USER
from core.db_connection import get_connection

# 首跑可能删掉停更以来的积压。2000 行一批并在批间让出锁，避免一次大 DELETE。
DELETE_BATCH_SIZE = 2_000
BATCH_PAUSE_SECONDS = 0.05
_IDENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def _count_cell(row) -> int:
    """DictCursor 的 COUNT 行没有下标 0；元组游标仍走 row[0]。"""
    if row is None:
        return 0
    if isinstance(row, dict):
        if "n" in row:
            value = row["n"]
        elif not row:
            value = 0
        else:
            value = next(iter(row.values()))
        return int(value or 0)
    return int(row[0] or 0)


def _ident(name: str) -> str:
    if not _IDENT.fullmatch(str(name or "")):
        raise ValueError(f"illegal identifier: {name!r}")
    return str(name)


# ── 时间字段类型 → cutoff 字符串（datetime → SQL 可比较的字面量） ─────

def cutoff_value(col_type: str, days: int, *, now: datetime | None = None) -> str | int:
    """把 retention_days 折算成对应字段类型的 cutoff 值。

    所有 < cutoff 的行视为"过期"。语义上等价于"保留近 days 天"，
    边界处的行（exactly cutoff）保留。
    """
    now = now or datetime.now()
    cutoff = now - timedelta(days=days)
    if col_type == "date_str":          # YYYY-MM-DD
        return cutoff.strftime("%Y-%m-%d")
    if col_type == "iso_str":           # YYYY-MM-DDTHH:MM:SS（cron_logs 用）
        return cutoff.strftime("%Y-%m-%dT%H:%M:%S")
    if col_type == "datetime":          # MySQL DATETIME 列
        return cutoff.strftime("%Y-%m-%d %H:%M:%S")
    if col_type == "unix_seconds":      # int 时间戳，秒
        return int(cutoff.timestamp())
    if col_type == "unix_ms":           # int 时间戳，毫秒
        return int(cutoff.timestamp() * 1000)
    if col_type == "date_int":          # 20260224 形式的 int
        return int(cutoff.strftime("%Y%m%d"))
    raise ValueError(f"unknown column type: {col_type}")


# ── 单表清理 ─────────────────────────────────────────────

def cleanup_one_table(
    conn,
    table: str,
    cfg: dict,
    apply: bool,
    *,
    optimize: bool = True,
    batch_size: int = DELETE_BATCH_SIZE,
) -> dict:
    """对一张表执行 dry-run 或 apply。返回结构化结果。

    apply 之前一定先数出 rows_to_delete（would-delete）。真实删除按
    batch_size 分批提交。

    Returns:
      {table, retention_days, cutoff, rows_total, rows_to_delete, deleted, error?}
    """
    out = {"table": table, "ok": False}
    try:
        table_name = _ident(table)
        col = _ident(cfg["column"])
        col_type = cfg["type"]
        days = int(cfg["retention_days"])
        if days < 1:
            raise ValueError(f"retention_days must be >= 1, got {days}")
        batch = int(batch_size)
        if batch < 1:
            raise ValueError("batch_size must be positive")
        cutoff = cutoff_value(col_type, days)

        out.update(retention_days=days, column=col, cutoff=cutoff)

        with conn.cursor() as cur:
            cur.execute(f"SELECT COUNT(*) AS n FROM `{table_name}`")
            n_total = _count_cell(cur.fetchone())
            cur.execute(
                f"SELECT COUNT(*) AS n FROM `{table_name}` WHERE `{col}` < %s",
                (cutoff,),
            )
            n_old = _count_cell(cur.fetchone())
            out.update(rows_total=n_total, rows_to_delete=n_old, deleted=0)
            # apply 也先打出将会删除的行数，方便对账和首跑积压评估。
            print(
                f"  [would-delete] {table_name} retention={days}d "
                f"cutoff={cutoff} rows={n_old}"
            )

            if not apply or n_old == 0:
                out["ok"] = True
                return out

            deleted_total = 0
            t0 = time.time()
            while True:
                cur.execute(
                    f"DELETE FROM `{table_name}` WHERE `{col}` < %s LIMIT {batch}",
                    (cutoff,),
                )
                conn.commit()
                rc = int(cur.rowcount or 0)
                deleted_total += rc
                if rc < batch:
                    break
                if BATCH_PAUSE_SECONDS:
                    time.sleep(BATCH_PAUSE_SECONDS)
                if time.time() - t0 > 600:
                    out["deleted"] = deleted_total
                    out["error"] = f"delete batched but timed out at {deleted_total}"
                    return out
            out["deleted"] = deleted_total

            # OPTIMIZE TABLE — InnoDB 默认 file_per_table 时能把磁盘还给 OS。
            # 错误（如 MySQL 老版本不支持）日志化但不致命。
            if optimize and deleted_total > 0:
                try:
                    cur.execute(f"OPTIMIZE TABLE `{table_name}`")
                    cur.fetchall()
                    out["optimized"] = True
                except Exception as e:
                    out["optimize_error"] = str(e)[:120]

        out["ok"] = True
        return out

    except Exception as e:
        out["error"] = f"{type(e).__name__}: {e}"
        return out


# ── 入口 ─────────────────────────────────────────────────

def load_config(path: Path) -> dict:
    cfg = json.loads(path.read_text(encoding="utf-8"))
    tables = cfg.get("tables") or {}
    if not tables:
        raise ValueError("config: tables 节为空")
    return cfg


def db_password() -> str:
    """从 .env 或环境变量读 DB_PASSWORD。.env 优先级低于环境变量。"""
    pw = os.environ.get("DB_PASSWORD")
    if pw:
        return pw
    env_path = Path(__file__).resolve().parent.parent / ".env"
    if env_path.exists():
        for line in env_path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line.startswith("DB_PASSWORD="):
                v = line.split("=", 1)[1].strip().strip('"').strip("'")
                if v:
                    return v
    raise RuntimeError("DB_PASSWORD not set (env or .env)")


def main() -> int:
    parser = argparse.ArgumentParser(description="fin-data 表清理")
    parser.add_argument("--config", default=str(Path(__file__).resolve().parent.parent / "config" / "cleanup_config.json"),
                        help="清理配置 JSON 路径")
    parser.add_argument("--apply", action="store_true",
                        help="真实清理（默认 dry-run 仅显示将删除的行数）")
    parser.add_argument("--table", help="仅清单表（不传则按 config 全跑）")
    parser.add_argument("--no-optimize", action="store_true",
                        help="清理后不跑 OPTIMIZE TABLE（OPTIMIZE 会持表锁，业务高峰期可关）")
    args = parser.parse_args()

    try:
        cfg = load_config(Path(args.config))
        pw = db_password()
    except Exception as e:
        print(f"[FATAL] {e}", file=sys.stderr)
        return 1

    conn = get_connection(
        host=DB_HOST, port=DB_PORT, user=DB_USER, password=pw,
        database=DB_NAME, charset=DB_CHARSET, autocommit=False,
    )

    tables_cfg = cfg["tables"]
    targets = [args.table] if args.table else list(tables_cfg.keys())
    mode = "APPLY" if args.apply else "DRY-RUN"
    print(f"=== fin-data cleanup [{mode}] start at {datetime.now():%Y-%m-%d %H:%M:%S} ===")

    results = []
    failures = 0
    for t in targets:
        if t.startswith("_"):
            continue
        if t not in tables_cfg:
            print(f"  [SKIP] {t}: 不在配置里")
            continue
        r = cleanup_one_table(conn, t, tables_cfg[t], args.apply, optimize=not args.no_optimize)
        results.append(r)
        if not r.get("ok"):
            failures += 1
        # 行内汇总
        if r.get("ok"):
            line = (f"  {r['table']:<28} keep={r.get('retention_days','?')}d "
                    f"cutoff={r.get('cutoff')!s:<22} "
                    f"total={r.get('rows_total',0):>9,} "
                    f"old={r.get('rows_to_delete',0):>9,} "
                    f"deleted={r.get('deleted',0):>9,}")
            if r.get("optimize_error"):
                line += f"  ⚠ OPTIMIZE: {r['optimize_error'][:60]}"
            print(line)
        else:
            print(f"  {r['table']:<28} ❌ {r.get('error','?')}")

    conn.close()

    total_old = sum(r.get("rows_to_delete", 0) for r in results)
    total_deleted = sum(r.get("deleted", 0) for r in results)
    print(f"\n=== summary ===")
    print(f"  tables: {len(results)}    failures: {failures}")
    print(f"  rows_old (would-delete): {total_old:,}")
    print(f"  rows_deleted_actual:     {total_deleted:,}")
    if not args.apply:
        print(f"  (dry-run — pass --apply to actually delete)")

    return 0 if failures == 0 else 2


if __name__ == "__main__":
    sys.exit(main())
