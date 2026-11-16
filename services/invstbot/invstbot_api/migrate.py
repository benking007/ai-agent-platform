"""Explicit additive Agim migrations. Check never creates or repairs tables.

This command only owns new Harness/Gateway/ledger/command tables. Existing
product schema is a prerequisite and remains under the platform migration tool.
MySQL DDL autocommits: a failed apply is safe to inspect and rerun, not atomic.
"""
from __future__ import annotations

import argparse
import hashlib
import os
from pathlib import Path
import re
import sqlite3


def migration_bundle(mysql=False):
    from app.mybot_harness_binding import harness_binding_schema
    from app.service_commands import command_schema
    from .agent_gateway.ledger_schema import mysql_ledger_schema, sqlite_ledger_schema
    from .agent_gateway.schema import gateway_schema
    from .harness.store import engine_schema
    from .harness.children import child_schema
    from .harness.child_runtime_store import child_runtime_schema
    from .harness.microapp_store import microapp_schema as microapp_domain_schema
    from .agent_gateway.microapp_tools import microapp_schema as microapp_workspace_schema
    from .retention import retention_schema
    root = Path(__file__).resolve().parents[1]
    sources = [
        ("20261114_agim_harness_binding.sql", root.parent / "myfund/migrations/20261114_agim_harness_binding.sql", harness_binding_schema),
        ("20261114_agim_model_ledger.sql", root / "migrations/20261114_agim_model_ledger.sql", lambda mysql=False: mysql_ledger_schema() if mysql else sqlite_ledger_schema()),
        ("20261115_agim_gateway.sql", root / "migrations/20261115_agim_gateway.sql", gateway_schema),
        ("20261115_agim_engine.sql", root / "migrations/20261115_agim_engine.sql", engine_schema),
        ("20261115_invstbot_service_commands.sql", root.parent / "myfund/migrations/20261115_invstbot_service_commands.sql", command_schema),
        ("20261115_agim_children.sql",root / "migrations/20261115_agim_children.sql",lambda mysql=False:child_schema(mysql)+child_runtime_schema(mysql)),
        ("20261115_agim_microapp_domain.sql",root / "migrations/20261115_agim_microapp_domain.sql",microapp_domain_schema),
        ("20261115_agim_microapp_workspace.sql",root / "migrations/20261115_agim_microapp_workspace.sql",microapp_workspace_schema),
        ("20261116_agim_retention.sql",root / "migrations/20261116_agim_retention.sql",retention_schema),
    ]
    return [(name, path.read_text(encoding="utf-8") if mysql else factory(False)) for name, path, factory in sources]


def expected_columns():
    # Parse the SQLite contracts in a disposable in-memory connection. Nothing
    # on the target connection is created by --check, including migration logs.
    with sqlite3.connect(":memory:") as oracle:
        for _, sql in migration_bundle():
            oracle.executescript(sql)
        tables = oracle.execute("SELECT name FROM sqlite_master WHERE type='table' AND name LIKE 'invstbot_%'").fetchall()
        return {table: [row[1] for row in oracle.execute(f'PRAGMA table_info("{table}")')] for table, in tables}


def expected_indexes():
    with sqlite3.connect(":memory:") as oracle:
        for _,sql in migration_bundle():oracle.executescript(sql)
        result={}
        for table in expected_columns():
            indexes=set()
            primary=tuple(row[1] for row in sorted(oracle.execute(f'PRAGMA table_info("{table}")'),key=lambda row:row[5]) if row[5])
            if primary:indexes.add((primary,True))
            for row in oracle.execute(f'PRAGMA index_list("{table}")'):
                indexes.add((tuple(item[2] for item in oracle.execute(f'PRAGMA index_info("{row[1]}")')),bool(row[2])))
            result[table]=indexes
        return result


def _indexes(conn,table):
    from app.db import _is_mysql_conn
    if _is_mysql_conn(conn):
        grouped={}
        for row in conn.execute("SHOW INDEX FROM `"+table+"`").fetchall():
            index=grouped.setdefault(row["Key_name"],{"columns":{},"unique":not bool(row["Non_unique"])})
            index["columns"][int(row["Seq_in_index"])]=row["Column_name"]
        return {(tuple(index["columns"][key] for key in sorted(index["columns"])),index["unique"]) for index in grouped.values()}
    indexes=set()
    primary=tuple(row[1] for row in sorted(conn.execute(f'PRAGMA table_info("{table}")'),key=lambda row:row[5]) if row[5])
    if primary:indexes.add((primary,True))
    for row in conn.execute(f'PRAGMA index_list("{table}")'):
        indexes.add((tuple(item[2] for item in conn.execute(f'PRAGMA index_info("{row[1]}")')),bool(row[2])))
    return indexes


def check_schema(conn):
    for table, columns in expected_columns().items():
        conn.execute("SELECT " + ",".join("`" + column + "`" for column in columns) + " FROM `" + table + "` LIMIT 0")
    for table,indexes in expected_indexes().items():
        if not indexes<=_indexes(conn,table):
            raise RuntimeError("required index missing on "+table)


def apply_migrations(conn):
    from app.db import _is_mysql_conn
    from app.schema_migrations import ensure_schema_migrations_table, record_migration
    mysql = _is_mysql_conn(conn)
    ensure_schema_migrations_table(conn)
    applied = []
    for name, sql in migration_bundle(mysql):
        if not re.fullmatch(r"[0-9]{8}_[a-z_]+\.sql", name):
            raise RuntimeError("invalid packaged migration name")
        checksum = hashlib.sha256(sql.encode()).hexdigest()
        old = conn.execute("SELECT note FROM schema_migrations WHERE name=?", (name,)).fetchone()
        if old is not None and str(old["note"] or "").startswith("agim-sha256:") and old["note"] != "agim-sha256:" + checksum:
            raise RuntimeError("applied migration differs from packaged migration: " + name)
        if mysql:
            if name=='20261116_agim_retention.sql':
                # MySQL lacks CREATE INDEX IF NOT EXISTS. Verify the index on
                # the older grant table before an idempotent migration retry.
                from app.db_engine import _split_script
                for statement in _split_script(sql):
                    match=re.fullmatch(r'CREATE INDEX (\w+) ON (\w+)\(([^)]+)\)',statement.strip(),re.I)
                    if match:
                        index,table,raw_columns=match.groups();columns=tuple(c.strip() for c in raw_columns.split(','))
                        rows=conn.execute('SHOW INDEX FROM `'+table+'` WHERE Key_name=?',(index,)).fetchall()
                        if rows:
                            actual=tuple(r['Column_name'] for r in sorted(rows,key=lambda r:r['Seq_in_index']))
                            if actual!=columns or any(r['Non_unique']!=1 for r in rows):raise RuntimeError('required index differs on '+table)
                            continue
                    conn.executescript_native(statement)
            else:conn.executescript_native(sql)
        else:
            conn.executescript(sql)
        record_migration(conn, name, applied_by="invstbot-migrate", note="agim-sha256:" + checksum)
        applied.append(name)
    check_schema(conn)
    return applied


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--check", action="store_true", help="read-only column and privilege check")
    mode.add_argument("--apply", action="store_true", help="explicitly apply only packaged additive migrations")
    args = parser.parse_args(argv)
    # Gateway role loads only InvstBot .env and allows this explicit CLI to use
    # the shared library without importing the product HTTP application.
    from .gateway import prepare_environment
    prepare_environment()
    from app.db import get_conn
    with get_conn() as conn:
        if args.apply:
            applied = apply_migrations(conn)
            print("Applied/verified " + str(len(applied)) + " additive migrations")
        else:
            check_schema(conn)
            print("Agim schema ready")


if __name__ == "__main__":
    main()
