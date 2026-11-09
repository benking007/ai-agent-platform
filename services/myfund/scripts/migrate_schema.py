#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""生产 schema 迁移统一入口（myfund 账号执行）。

2026-09-10 起 root 已收回，生产库仅 myfund 账号可连；该账号实际具备
CREATE/ALTER/INDEX/REFERENCES（无 DROP/TRUNCATE，详见 docs/myfund-ops.md §8）。
服务启动时 init_db 的自动补列/建表通常可自愈，被拒时只日志告警不崩溃。
本脚本以 **myfund 账号**（MYFUND_DBA_* 配置，等价 /etc/myfund-prod.env 凭据）执行完整 DDL：
  - 建缺失表（CREATE TABLE IF NOT EXISTS，幂等）
  - 补缺失列（information_schema 判断后 ADD COLUMN，幂等）
  - 可指定 --table 只迁移单表；默认全量。

用法:
  # 用 myfund 账号（生产仅此账号可连；凭据在 /etc/myfund-prod.env）：
  set -a; . /etc/myfund-prod.env; set +a
  MYFUND_ALLOW_PROD_DB_NAME=1 \
  MYFUND_DBA_HOST=$MYFUND_DB_HOST MYFUND_DBA_USER=$MYFUND_DB_USER MYFUND_DBA_PASSWORD=$MYFUND_DB_PASSWORD \
    .venv/bin/python scripts/migrate_schema.py
  # 只迁移单表：
  MYFUND_ALLOW_PROD_DB_NAME=1 MYFUND_DBA_HOST=$MYFUND_DB_HOST MYFUND_DBA_USER=$MYFUND_DB_USER \
  MYFUND_DBA_PASSWORD=$MYFUND_DB_PASSWORD .venv/bin/python scripts/migrate_schema.py --table fund_nav_return

schema_migrations 台账（migrations/*.sql 是否已在本库执行；服务启动会对未登记文件打 WARNING）：
  scripts/migrate_schema.py --list-migrations                 # 逐文件显示 已登记 / 未登记
  scripts/migrate_schema.py --reconcile-ledger               # 只标完整核验通过的4项遗留，不执行迁移SQL
  scripts/migrate_schema.py --mark-present <文件名> [...]     # 指定文件：present才标，missing/unknown/changed不标
  scripts/migrate_schema.py --mark-applied 20260910_harness_badcase_scope.sql [...]
  scripts/migrate_schema.py --unmark-applied <文件名>           # 登记错了才用
  手工执行完 migrations/*.sql 后必须 --mark-applied 登记，不再把执行记录写在文件头注释里。

安全边界（硬编码）：
  - 目标库名必须含 _test / test_ 或显式 MYFUND_ALLOW_PROD_DB_NAME=1，否则拒绝
  - 本脚本只做 DDL（CREATE/ALTER），绝不 TRUNCATE/DROP 数据表
"""
from __future__ import annotations

import argparse
import os
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

# 生产运维通道：本脚本以生产账号（myfund，见 /etc/myfund-prod.env）操作生产库，属于显式运维放行。
# app.config 的 import 期硬闸会拦「远程+生产库名」，这里在 import app 前显式声明，
# 避免误伤。真正的安全由下方 _guard_db_name 二次校验兜底（非测试库且未放行→拒绝）。
_PROD_DB_ACKNOWLEDGED = os.getenv("MYFUND_ALLOW_PROD_DB_NAME") == "1"
os.environ.setdefault("MYFUND_ALLOW_PROD_DB_NAME", "1")

from app import config  # noqa: E402  # pylint: disable=wrong-import-position
from app.db_engine import _split_script  # noqa: E402
from app.schema_migrations import (  # noqa: E402
    MYSQL_LEDGER_DDL,
    MIGRATIONS_DIR,
    VERIFIED_MIGRATION_HASHES,
    list_migration_files,
    probe_migration_cursor,
)
from app.schema_mysql import MYSQL_SCHEMA, MYSQL_TABLES  # noqa: E402


def _dba_env(name: str) -> str:
    val = os.getenv(name) or os.getenv(name.replace("MYFUND_DBA_", "MYFUND_DB_"))
    return (val or "").strip()


def _guard_db_name(host: str, name: str) -> None:
    name_l = name.lower()
    if not name_l or name_l in {"mysql", "information_schema", "performance_schema", "sys"}:
        raise SystemExit(f"[migrate_schema] 拒绝对 MySQL 系统库执行迁移: {name!r}")
    # 测试库规则：myfund_test / myfund_test_local / xxx_test / test_yyy
    if "_test" in name_l or name_l.startswith("test_"):
        return
    if _PROD_DB_ACKNOWLEDGED:
        return
    raise SystemExit(
        f"[migrate_schema] 目标库 {name!r} 不是测试库，且未显式放行生产库名。"
        "迁移仅应对 myfund_test* 执行；生产库请显式设置 MYFUND_ALLOW_PROD_DB_NAME=1（运维级确认）。"
    )


_CREATE_TABLE_RE = re.compile(
    r"CREATE\s+TABLE\s+IF\s+NOT\s+EXISTS\s+`?([A-Za-z0-9_]+)`?", flags=re.IGNORECASE
)


def create_table_statements(script: str) -> dict[str, str]:
    """表名 → 该表的 CREATE TABLE IF NOT EXISTS 语句（注释已去掉）。

    不能直接 ``script.split(";")``：DDL 前的 ``--`` 注释会让语句不以 CREATE TABLE 开头而被漏掉，
    字面量或注释里的 ``;`` 也会把一条语句切断。
    """
    statements: dict[str, str] = {}
    for stmt in _split_script(script):
        match = _CREATE_TABLE_RE.match(stmt)
        if match is not None:
            statements.setdefault(match.group(1), stmt)
    return statements


def _ledger_command(cur, args, applied_by: str) -> int:
    """schema_migrations 台账子命令：列出 / 登记 / 撤销登记。只写台账表，不碰业务表。"""
    files = list_migration_files()
    known = set(files)
    cur.execute("SELECT TABLE_NAME FROM information_schema.TABLES "
                "WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME=%s", ("schema_migrations",))
    ledger_exists = bool(cur.fetchall())
    applied = {}
    if ledger_exists:
        cur.execute("SELECT name, applied_at, applied_by FROM schema_migrations")
        applied = {r[0]: (r[1], r[2]) for r in cur.fetchall()}

    mark_present = getattr(args, "mark_present", None)
    reconcile = bool(getattr(args, "reconcile_ledger", False))
    return_code = 0
    if mark_present or reconcile:
        names = (sorted(VERIFIED_MIGRATION_HASHES) if reconcile
                 else list(dict.fromkeys(Path(n).name for n in mark_present)))
        unknown = [n for n in names if n not in known]
        if unknown:
            print(f"[migrate_schema] migrations/ 目录下没有: {', '.join(unknown)}")
            return 2
        # Complete all read-only proofs before the first possible ledger write.
        probes = [probe_migration_cursor(cur, MIGRATIONS_DIR / name) for name in names]
        for result in probes:
            name, state = result["name"], result["state"]
            print(f"  [{state}] {name}")
            for issue in result["issues"]:
                print("    - " + issue)
            if state != "present":
                return_code = 1
                continue
            if name in applied:
                print(f"[migrate_schema] 早已登记 {name}")
                continue
            if not ledger_exists:
                cur.execute(MYSQL_LEDGER_DDL)
                ledger_exists = True
            cur.execute("INSERT IGNORE INTO schema_migrations (name, applied_by, note) VALUES (%s, %s, %s)",
                        (name, applied_by, args.note or "verified present-only ledger reconciliation"))
            print(f"[migrate_schema] 已核验登记 {name}" if cur.rowcount else f"[migrate_schema] 早已登记 {name}")

    if args.mark_applied or args.unmark_applied:
        names = [Path(n).name for n in (args.mark_applied or args.unmark_applied)]
        unknown = [n for n in names if n not in known]
        if unknown:
            print(f"[migrate_schema] migrations/ 目录下没有: {', '.join(unknown)}")
            return 2
        if not ledger_exists:
            cur.execute(MYSQL_LEDGER_DDL)
            ledger_exists = True
        for name in names:
            if args.mark_applied:
                cur.execute(
                    "INSERT IGNORE INTO schema_migrations (name, applied_by, note) "
                    "VALUES (%s, %s, %s)",
                    (name, applied_by, args.note),
                )
                print(
                    f"[migrate_schema] 已登记 {name}"
                    if cur.rowcount
                    else f"[migrate_schema] 早已登记 {name}"
                )
            else:
                cur.execute("DELETE FROM schema_migrations WHERE name = %s", (name,))
                print(
                    f"[migrate_schema] 已撤销 {name}"
                    if cur.rowcount
                    else f"[migrate_schema] 本就未登记 {name}"
                )

    if ledger_exists:
        cur.execute("SELECT name, applied_at, applied_by FROM schema_migrations")
        applied = {r[0]: (r[1], r[2]) for r in cur.fetchall()}
    pending = 0
    for name in files:
        if name in applied:
            when, who = applied[name]
            print(f"  [applied] {name}  {when}  {who or ''}".rstrip())
        else:
            pending += 1
            print(f"  [PENDING] {name}")
    for name in sorted(set(applied) - known):
        print(f"  [orphan ] {name}  (台账有、目录无)")
    print(f"[migrate_schema] migrations: {len(files)}, 未登记: {pending}")
    return return_code


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="myfund schema 迁移（myfund 账号执行）")
    ap.add_argument("--table", default=None, help="只迁移单表（默认全量）")
    ap.add_argument("--dry-run", action="store_true", help="只打印将执行的 DDL，不执行")
    mode = ap.add_mutually_exclusive_group()
    mode.add_argument(
        "--verify-only",
        action="store_true",
        help="只读校验策略平台表、关联列和索引，不执行 DDL",
    )
    mode.add_argument(
        "--list-migrations",
        action="store_true",
        help="列出 migrations/*.sql 在 schema_migrations 台账中的登记状态，不执行 DDL",
    )
    mode.add_argument(
        "--mark-applied",
        nargs="+",
        metavar="FILE",
        help="把已手工执行的迁移文件登记到 schema_migrations（幂等），不执行 DDL",
    )
    mode.add_argument(
        "--unmark-applied",
        nargs="+",
        metavar="FILE",
        help="撤销登记（登记错了才用）",
    )
    mode.add_argument("--reconcile-ledger", action="store_true",
                     help="只核验4项已审阅遗留，完整present才登记；绝不执行迁移SQL")
    mode.add_argument("--mark-present", nargs="+", metavar="FILE",
                     help="指定迁移只在全部schema/data契约已验证present时登记，否则打印诊断并返回非零")
    ap.add_argument(
        "--note",
        default=None,
        help="配合台账登记：备注（如执行人/工单号）",
    )
    args = ap.parse_args(argv)
    ledger_mode = bool(args.list_migrations or args.mark_applied or args.unmark_applied
                       or args.reconcile_ledger or args.mark_present)
    if (ledger_mode or args.verify_only) and (args.table or args.dry_run):
        ap.error("台账/只读核验模式不能与 --table 或 --dry-run 混用")

    host = _dba_env("MYFUND_DBA_HOST")
    user = _dba_env("MYFUND_DBA_USER") or config.MYFUND_DB_USER or "myfund"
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

    def index_exists(table: str, index_name: str) -> bool:
        cur.execute(
            "SELECT COUNT(*) FROM information_schema.STATISTICS "
            "WHERE TABLE_SCHEMA=%s AND TABLE_NAME=%s AND INDEX_NAME=%s",
            (name, table, index_name),
        )
        return int(cur.fetchone()[0] or 0) > 0

    def strategy_schema_issues() -> list[str]:
        issues: list[str] = []
        present = tables_now()
        required_tables = {
            "portfolio",
            "portfolio_snapshot",
            "strategy",
            "strategy_revision",
            "strategy_binding",
            "strategy_evaluation",
        }
        for table in sorted(required_tables - present):
            issues.append(f"missing table: {table}")
        required_columns = {
            "portfolio": {
                "id", "user_id", "name", "description", "base_currency", "status",
                "version", "current_snapshot_id", "client_request_id", "created_at",
                "updated_at",
            },
            "portfolio_snapshot": {
                "id", "portfolio_id", "user_id", "version", "request_id", "as_of",
                "source", "valuation_currency", "total_value", "positions_json",
                "content_hash", "created_at",
            },
            "strategy": {
                "id", "user_id", "name", "description", "status",
                "current_revision_id", "client_request_id", "created_at", "updated_at",
            },
            "strategy_revision": {
                "id", "strategy_id", "user_id", "version", "definition_json",
                "definition_hash", "state", "based_on_revision_id", "created_by_type",
                "change_note", "created_at",
            },
            "strategy_binding": {
                "id", "user_id", "strategy_id", "strategy_revision_id", "portfolio_id",
                "automation_task_id", "binding_key", "status", "created_at", "updated_at",
            },
            "strategy_evaluation": {
                "id", "user_id", "strategy_id", "strategy_revision_id", "run_id",
                "horizon", "benchmark", "status", "contract_json", "metrics_json",
                "outcome_json", "evidence_json", "error", "user_rating",
                "user_feedback", "evaluated_at", "created_at", "updated_at",
            },
            "automation_task": {"strategy_id", "strategy_revision_id", "portfolio_id"},
            "automation_run": {
                "strategy_id",
                "strategy_revision_id",
                "portfolio_snapshot_id",
                "strategy_hash",
            },
        }
        for table, required in required_columns.items():
            if table not in present:
                issues.append(f"missing table: {table}")
                continue
            for column in sorted(required - cols_of(table)):
                issues.append(f"missing column: {table}.{column}")
        required_indexes = {
            "portfolio": {"uq_portfolio_user_request", "idx_portfolio_user_status"},
            "portfolio_snapshot": {
                "uq_portfolio_snapshot_version",
                "uq_portfolio_snapshot_request",
                "idx_portfolio_snapshot_user",
            },
            "strategy": {"uq_strategy_user_request", "idx_strategy_user_status"},
            "strategy_revision": {
                "uq_strategy_revision_version",
                "uq_strategy_revision_hash",
                "idx_strategy_revision_user",
            },
            "strategy_binding": {
                "uq_strategy_binding_key",
                "uq_strategy_binding_task",
                "idx_strategy_binding_strategy",
            },
            "strategy_evaluation": {
                "uq_strategy_evaluation_run_horizon",
                "idx_strategy_evaluation_due",
            },
            "automation_task": {"idx_automation_task_strategy"},
            "automation_run": {"idx_automation_run_strategy"},
        }
        for table, index_names in required_indexes.items():
            if table not in present:
                continue
            for index_name in sorted(index_names):
                if not index_exists(table, index_name):
                    issues.append(f"missing index: {table}.{index_name}")
        return issues

    if ledger_mode:
        try:
            return _ledger_command(cur, args, user)
        finally:
            conn.close()

    if args.verify_only:
        issues = strategy_schema_issues()
        conn.close()
        if issues:
            print("[migrate_schema] strategy schema NOT READY")
            for issue in issues:
                print(f"  - {issue}")
            return 1
        print("[migrate_schema] strategy schema READY")
        return 0

    existing = tables_now()
    # 迁移台账表随全量迁移一起建（服务账号无 CREATE 权限时启动期建不出来）。
    if not args.table and "schema_migrations" not in existing:
        if args.dry_run:
            print("[dry-run] CREATE TABLE schema_migrations（迁移台账）")
        else:
            cur.execute(MYSQL_LEDGER_DDL)
            print("[migrate_schema] 建表 schema_migrations（迁移台账）")
    # 只对缺表逐条执行 MYSQL_SCHEMA 里对应的 CREATE TABLE IF NOT EXISTS（幂等）。
    missing = [t for t in MYSQL_TABLES if t not in existing]
    if args.table:
        if args.table not in MYSQL_TABLES:
            print(f"[migrate_schema] 未知表 {args.table}")
            return 2
        missing = [t for t in missing if t == args.table]

    if missing:
        print(f"[migrate_schema] 缺表: {', '.join(missing)}")
        if not args.dry_run:
            ddl = create_table_statements(MYSQL_SCHEMA)
            target_tables = set(missing)
            no_ddl = [t for t in missing if t not in ddl]
            if no_ddl:
                print(f"[migrate_schema] MYSQL_SCHEMA 里找不到建表语句: {', '.join(no_ddl)}")
                conn.close()
                return 1
            # 按 MYSQL_SCHEMA 原顺序建，外键引用的父表在前。
            for table, stmt in ddl.items():
                if table in target_tables:
                    cur.execute(stmt)
            still_missing = [t for t in missing if t not in tables_now()]
            if still_missing:
                print(f"[migrate_schema] 建表后仍缺表: {', '.join(still_missing)}")
                conn.close()
                return 1
            print("[migrate_schema] 建表完成（IF NOT EXISTS 幂等）")
        else:
            print("[dry-run] 将执行 MYSQL_SCHEMA 建表段")
    else:
        print("[migrate_schema] 无缺失表")

    # 幂等补列：只比对缺失列并 ALTER，避免对既有表做破坏式重建。
    expected = {
        "chat_session": [
            "name", "is_pinned", "is_archived", "updated_at", "automation_id",
            "session_uuid",
        ],
        "user": [
            "role", "enabled", "display_name", "avatar_type", "avatar_text",
            "avatar_color", "avatar_url", "preferences", "token_version",
        ],
        "model": [
            "base_url", "api_key", "timeout_sec", "max_tokens", "temperature",
            "top_p", "seed", "extra_config",
        ],
        "task_template": ["card_config"],
        "automation_task": [
            "prompt", "notify_channel", "build_started_at", "exec_lease_until",
            "definition", "source", "template_id", "plugin", "strategy_id",
            "strategy_revision_id", "portfolio_id",
        ],
        "automation_run": [
            "task_name", "pending_question", "pending_choices", "confirm_answer",
            "confirmed_at", "pending_proposal", "proposal_status", "warning",
            "strategy_id", "strategy_revision_id", "portfolio_snapshot_id",
            "strategy_hash",
        ],
        "notification_channel": ["is_default"],
        "fund_estimate_cache": ["bias", "bias_n"],
        "watchlist_item": ["group_id", "exchange"],
        "screen_badcase": [
            "fail_category", "call_id", "owner", "fix_version",
            "regression_sample", "verified", "record_source",
        ],
    }
    added_any = False
    for table, cols in expected.items():
        if args.table and args.table != table:
            continue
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
                "token_version": "INT NOT NULL DEFAULT 0",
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
                "exec_lease_until": "DATETIME NULL",
                "definition": "LONGTEXT NULL",
                "source": "VARCHAR(64) NOT NULL DEFAULT 'custom'",
                "template_id": "VARCHAR(64) NULL",
                "plugin": "VARCHAR(128) NULL",
                "task_name": "TEXT",
                "pending_question": "TEXT",
                "pending_choices": "TEXT",
                "confirm_answer": "TEXT",
                "confirmed_at": "VARCHAR(32) NULL",
                "pending_proposal": "TEXT",
                "proposal_status": "TEXT",
                "warning": "TEXT NULL",
                "strategy_id": "BIGINT NULL",
                "strategy_revision_id": "BIGINT NULL",
                "portfolio_id": "BIGINT NULL",
                "portfolio_snapshot_id": "BIGINT NULL",
                "strategy_hash": "CHAR(64) NULL",
                "is_default": "TINYINT(1) NOT NULL DEFAULT 0",
                "bias": "DOUBLE NULL",
                "bias_n": "INT NULL",
                "group_id": "BIGINT NULL",
                "exchange": "VARCHAR(32) NULL",
                "session_uuid": "VARCHAR(64) NULL",
                "fail_category": "VARCHAR(32) NOT NULL DEFAULT 'upstream'",
                "call_id": "VARCHAR(64) NULL",
                "owner": "VARCHAR(64) NULL",
                "fix_version": "VARCHAR(128) NULL",
                "regression_sample": "TEXT NULL",
                "verified": "TINYINT(1) NOT NULL DEFAULT 0",
                "record_source": "VARCHAR(32) NOT NULL DEFAULT 'prod'",
            }[col]
            sql = f"ALTER TABLE `{table}` ADD COLUMN `{col}` {decl}"
            if args.dry_run:
                print(f"[dry-run] {sql}")
            else:
                cur.execute(sql)
                print(f"[migrate_schema] ADD {table}.{col}")
            added_any = True

    indexes = {
        "automation_task": {
            "idx_automation_task_strategy": ("strategy_id", "strategy_revision_id"),
        },
        "automation_run": {
            "idx_automation_run_strategy": ("strategy_id", "strategy_revision_id"),
        },
    }
    for table, definitions in indexes.items():
        if args.table and args.table != table:
            continue
        if table not in tables_now():
            continue
        for index_name, columns in definitions.items():
            if index_exists(table, index_name):
                continue
            column_sql = ", ".join(f"`{column}`" for column in columns)
            sql = f"ALTER TABLE `{table}` ADD INDEX `{index_name}` ({column_sql})"
            if args.dry_run:
                print(f"[dry-run] {sql}")
            else:
                cur.execute(sql)
                print(f"[migrate_schema] ADD INDEX {table}.{index_name}")
            added_any = True

    issues = [] if args.dry_run or args.table else strategy_schema_issues()
    conn.close()
    if issues:
        print("[migrate_schema] DDL 完成但 strategy schema 仍未就绪:")
        for issue in issues:
            print(f"  - {issue}")
        return 1
    print("[migrate_schema] done" if not added_any else "[migrate_schema] done (有变更)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
