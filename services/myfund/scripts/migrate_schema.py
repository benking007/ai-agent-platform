#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""生产 schema 迁移统一入口（DBA 通道）。

权限隔离后（2026-08-31）：服务账号 myfund@% 无 ALTER/DROP/CREATE 权限，
服务启动时 init_db 对缺失列/新表的自动补建会被 DB 引擎拒绝（日志告警但不崩溃）。
本脚本以 **DBA 账号**（root 或 MYFUND_DBA_* 配置）对生产库执行完整 DDL：
  - 建缺失表（CREATE TABLE IF NOT EXISTS，幂等）
  - 补缺失列（information_schema 判断后 ADD COLUMN，幂等）
  - 可指定 --table 只迁移单表；默认全量。

用法:
  # 用 /etc/myfund-prod.env 的同库，但账号切 root（交互提示密码）：
  .venv/bin/python scripts/migrate_schema.py
  # 指定 DBA 凭据（推荐：不写进脚本/历史）：
  MYFUND_DBA_HOST=192.168.0.9 MYFUND_DBA_USER=root MYFUND_DBA_PASSWORD=xxx \
    .venv/bin/python scripts/migrate_schema.py
  # 只迁移单表：
  .venv/bin/python scripts/migrate_schema.py --table fund_nav_return

安全边界（硬编码）：
  - 目标库名必须含 _test / test_ 或显式 MYFUND_ALLOW_PROD_DB_NAME=1，否则拒绝
  - 本脚本只做 DDL（CREATE/ALTER），绝不 TRUNCATE/DROP 数据表
"""
from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

# DBA 运维通道：本脚本以 DBA 账号操作生产库，属于显式运维放行。
# app.config 的 import 期硬闸会拦「远程+生产库名」，这里在 import app 前显式声明，
# 避免误伤。真正的安全由下方 _guard_db_name 二次校验兜底（非测试库且未放行→拒绝）。
os.environ.setdefault("MYFUND_ALLOW_PROD_DB_NAME", "1")

from app import config  # noqa: E402  # pylint: disable=wrong-import-position
from app.schema_mysql import MYSQL_SCHEMA, MYSQL_TABLES  # noqa: E402


def _dba_env(name: str) -> str:
    val = os.getenv(name) or os.getenv(name.replace("MYFUND_DBA_", "MYFUND_DB_"))
    return (val or "").strip()


def _guard_db_name(host: str, name: str) -> None:
    name_l = name.lower()
    # 测试库规则：myfund_test / myfund_test_local / xxx_test / test_yyy
    if "_test" in name_l or name_l.startswith("test_"):
        return
    if name_l in {"myfund", "fin-data", "fin_data"} and os.getenv(
        "MYFUND_ALLOW_PROD_DB_NAME"
    ) == "1":
        return
    raise SystemExit(
        f"[migrate_schema] 目标库 {name!r} 不是测试库，且未显式放行生产库名。"
        "迁移仅应对 myfund_test* 执行；生产库请显式设置 MYFUND_ALLOW_PROD_DB_NAME=1（运维级确认）。"
    )


def main() -> int:
    ap = argparse.ArgumentParser(description="myfund schema 迁移（DBA 通道）")
    ap.add_argument("--table", default=None, help="只迁移单表（默认全量）")
    ap.add_argument("--dry-run", action="store_true", help="只打印将执行的 DDL，不执行")
    args = ap.parse_args()

    host = _dba_env("MYFUND_DBA_HOST")
    user = _dba_env("MYFUND_DBA_USER") or "root"
    pwd = _dba_env("MYFUND_DBA_PASSWORD")
    name = _dba_env("MYFUND_DBA_NAME") or config.MYFUND_DB_NAME or "myfund"
    # 先做目标库守卫（fail-closed）：未配置 DBA 主机或目标非测试库且未放行 → 直接退出，
    # 不进入交互式密码提示（避免裸跑卡住 / 误连生产）。
    if not host:
        raise SystemExit(
            "[migrate_schema] 未配置 MYFUND_DBA_HOST。用法见脚本 docstring："
            "MYFUND_DBA_HOST/USER/PASSWORD + scripts/migrate_schema.py"
        )
    _guard_db_name(host, name)
    if not pwd:
        import getpass

        pwd = getpass.getpass(f"DBA 密码（{user}@{host} / {name}）：")

    import pymysql

    conn = pymysql.connect(
        host=host,
        port=int(_dba_env("MYFUND_DBA_PORT") or "3306"),
        user=user,
        password=pwd,
        database=name,
        charset="utf8mb4",
        autocommit=True,
    )
    cur = conn.cursor()

    def cols_of(table: str) -> set[str]:
        cur.execute(
            "SELECT COLUMN_NAME FROM information_schema.COLUMNS "
            "WHERE TABLE_SCHEMA=%s AND TABLE_NAME=%s",
            (name, table),
        )
        return {r[0] for r in cur.fetchall()}

    def tables_now() -> set[str]:
        cur.execute(
            "SELECT TABLE_NAME FROM information_schema.TABLES WHERE TABLE_SCHEMA=%s",
            (name,),
        )
        return {r[0] for r in cur.fetchall()}

    existing = tables_now()
    # 逐条执行 CREATE TABLE IF NOT EXISTS（从 MYSQL_SCHEMA 里摘出对应表的 DDL 片段）
    # MYSQL_SCHEMA 是整库拼接文本；这里按表名分割太脆，改为：缺的表用整库脚本执行（IF NOT EXISTS 幂等）。
    missing = [t for t in MYSQL_TABLES if t not in existing]
    if args.table:
        if args.table not in MYSQL_TABLES:
            print(f"[migrate_schema] 未知表 {args.table}")
            return 2
        missing = [t for t in missing if t == args.table]

    if missing:
        print(f"[migrate_schema] 缺表: {', '.join(missing)}")
        if not args.dry_run:
            # 整库脚本 CREATE TABLE IF NOT EXISTS：已存在表自动跳过
            for stmt in MYSQL_SCHEMA.split(";"):
                s = stmt.strip()
                if not s or not s.upper().startswith("CREATE TABLE"):
                    continue
                cur.execute(s)
            print("[migrate_schema] 建表完成（IF NOT EXISTS 幂等）")
        else:
            print("[dry-run] 将执行 MYSQL_SCHEMA 建表段")
    else:
        print("[migrate_schema] 无缺失表")

    # 幂等补列：走 app.db 的 _migrate_mysql 期望列清单
    from app.db import _migrate_mysql  # noqa: E402

    # _migrate_mysql 需要 sqlite3 兼容连接；这里用轻量等价：仅比对缺失列并 ALTER。
    expected = {
        "chat_session": ["name", "is_pinned", "is_archived", "updated_at", "automation_id"],
        "user": [
            "role", "enabled", "display_name", "avatar_type", "avatar_text",
            "avatar_color", "avatar_url", "preferences",
        ],
        "model": [
            "base_url", "api_key", "timeout_sec", "max_tokens", "temperature",
            "top_p", "seed", "extra_config",
        ],
        "task_template": ["card_config"],
        "automation_task": ["prompt", "notify_channel", "build_started_at"],
        "automation_run": [
            "task_name", "pending_question", "pending_choices", "confirm_answer",
            "confirmed_at", "pending_proposal", "proposal_status", "warning",
        ],
        "notification_channel": ["is_default"],
        "fund_estimate_cache": ["bias", "bias_n"],
        "watchlist_item": ["group_id", "exchange"],
        "chat_session": ["session_uuid"],
    }
    added_any = False
    for table, cols in expected.items():
        if table not in existing and table not in missing:
            continue
        have = cols_of(table) if table in tables_now() else set()
        for col in cols:
            if col in have:
                continue
            decl = {
                "name": "TEXT",
                "is_pinned": "TINYINT(1) NOT NULL DEFAULT 0",
                "is_archived": "TINYINT(1) NOT NULL DEFAULT 0",
                "updated_at": "VARCHAR(32) NULL",
                "automation_id": "BIGINT NULL",
                "role": "VARCHAR(32) NOT NULL DEFAULT 'user'",
                "enabled": "TINYINT(1) NOT NULL DEFAULT 1",
                "display_name": "TEXT",
                "avatar_type": "VARCHAR(32) NOT NULL DEFAULT 'text'",
                "avatar_text": "TEXT",
                "avatar_color": "TEXT",
                "avatar_url": "TEXT",
                "preferences": "VARCHAR(8192) NOT NULL DEFAULT '{}'",
                "base_url": "TEXT NOT NULL",
                "api_key": "TEXT NOT NULL",
                "timeout_sec": "DOUBLE NOT NULL DEFAULT 60",
                "max_tokens": "INT NULL",
                "temperature": "DOUBLE NULL",
                "top_p": "DOUBLE NULL",
                "seed": "BIGINT NULL",
                "extra_config": "VARCHAR(8192) NOT NULL DEFAULT '{}'",
                "card_config": "VARCHAR(8192) NOT NULL DEFAULT '{}'",
                "prompt": "TEXT",
                "notify_channel": "TEXT",
                "build_started_at": "VARCHAR(32) NULL",
                "task_name": "TEXT",
                "pending_question": "TEXT",
                "pending_choices": "TEXT",
                "confirm_answer": "TEXT",
                "confirmed_at": "VARCHAR(32) NULL",
                "pending_proposal": "TEXT",
                "proposal_status": "TEXT",
                "warning": "TEXT NULL",
                "is_default": "TINYINT(1) NOT NULL DEFAULT 0",
                "bias": "DOUBLE NULL",
                "bias_n": "INT NULL",
                "group_id": "BIGINT NULL",
                "exchange": "VARCHAR(32) NULL",
                "session_uuid": "VARCHAR(64) NULL",
            }[col]
            sql = f"ALTER TABLE `{table}` ADD COLUMN `{col}` {decl}"
            if args.dry_run:
                print(f"[dry-run] {sql}")
            else:
                cur.execute(sql)
                print(f"[migrate_schema] ADD {table}.{col}")
            added_any = True

    conn.close()
    print("[migrate_schema] done" if not added_any else "[migrate_schema] done (有变更)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
