#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""归档无读的 *_bak_20260819：SHOW CREATE TABLE 落盘 + CREATE TABLE LIKE 备份 + RENAME _archived。

禁止 DROP。仅处理已确认无代码读取的 bak 表。
"""
from __future__ import annotations

import os
import sys
import time
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core.db_connection import get_connection

BACKUP_ROOT = Path(f"/tmp/archive_backup_{int(time.time())}")
INSERT_MB_LIMIT = 50.0


def _ident(name: str) -> str:
    if not name.replace("_", "").isalnum():
        raise ValueError(name)
    return f"`{name}`"


def list_bak_tables(conn) -> list[dict]:
    cur = conn.execute(
        """
        SELECT TABLE_NAME AS name,
               TABLE_ROWS AS table_rows,
               ROUND(DATA_LENGTH/1024/1024, 1) AS mb
          FROM information_schema.TABLES
         WHERE TABLE_SCHEMA = DATABASE()
           AND TABLE_NAME LIKE '%\\_bak\\_20260819'
         ORDER BY TABLE_NAME
        """
    )
    return [dict(r) for r in cur.fetchall()]


def table_exists(conn, name: str) -> bool:
    cur = conn.execute("SHOW TABLES LIKE %s", (name,))
    return cur.fetchone() is not None


def main() -> int:
    BACKUP_ROOT.mkdir(parents=True, exist_ok=True)
    log_path = BACKUP_ROOT / "archive.log"
    results: list[dict] = []

    def log(msg: str) -> None:
        line = f"{time.strftime('%H:%M:%S')} {msg}"
        print(line, flush=True)
        with log_path.open("a", encoding="utf-8") as f:
            f.write(line + "\n")

    conn = get_connection()
    try:
        tables = list_bak_tables(conn)
        log(f"backup_dir={BACKUP_ROOT} tables={len(tables)}")
        if not tables:
            log("no bak tables")
            return 1

        for t in tables:
            name = t["name"]
            mb = float(t["mb"] or 0)
            new_name = f"{name}_archived"
            copy_name = f"{name}_copy"
            rec = {
                "old": name,
                "new": new_name,
                "copy": copy_name,
                "mb": mb,
                "rows": t["table_rows"],
                "ddl": None,
                "copied": False,
                "renamed": False,
                "error": None,
            }
            try:
                if not table_exists(conn, name):
                    rec["error"] = "missing"
                    log(f"SKIP missing {name}")
                    results.append(rec)
                    continue
                if table_exists(conn, new_name):
                    rec["error"] = "archived_exists"
                    log(f"SKIP already archived {new_name}")
                    results.append(rec)
                    continue

                cur = conn.execute(f"SHOW CREATE TABLE {_ident(name)}")
                row = cur.fetchone()
                ddl = row["Create Table"] if row and "Create Table" in row.keys() else str(list(row)[-1])
                ddl_path = BACKUP_ROOT / f"{name}.sql"
                ddl_path.write_text(ddl + ";\n", encoding="utf-8")
                rec["ddl"] = str(ddl_path)

                if not table_exists(conn, copy_name):
                    conn.execute(f"CREATE TABLE {_ident(copy_name)} LIKE {_ident(name)}")
                    log(f"LIKE {copy_name}")
                    if mb <= INSERT_MB_LIMIT:
                        conn.execute(
                            f"INSERT INTO {_ident(copy_name)} SELECT * FROM {_ident(name)}"
                        )
                        conn.commit()
                        rec["copied"] = True
                        log(f"INSERTED copy {copy_name} mb={mb}")
                    else:
                        log(f"LIKE-only (skip INSERT mb={mb} > {INSERT_MB_LIMIT}) {name}")
                else:
                    log(f"copy exists {copy_name}")

                conn.execute(f"RENAME TABLE {_ident(name)} TO {_ident(new_name)}")
                rec["renamed"] = True
                log(f"RENAME {name} -> {new_name}")
            except Exception as exc:
                rec["error"] = f"{type(exc).__name__}: {exc}"
                log(f"ERROR {name}: {rec['error']}")
                try:
                    conn.rollback()
                except Exception:
                    pass
            results.append(rec)

        manifest = BACKUP_ROOT / "manifest.txt"
        with manifest.open("w", encoding="utf-8") as f:
            f.write(f"backup_dir={BACKUP_ROOT}\n")
            for rec in results:
                f.write(
                    f"{rec['old']} -> {rec['new']} copy={rec['copy']} "
                    f"copied={rec['copied']} renamed={rec['renamed']} "
                    f"ddl={rec['ddl']} err={rec['error']}\n"
                )
        log(f"manifest={manifest}")
        renamed = sum(1 for r in results if r["renamed"])
        log(f"done renamed={renamed}/{len(results)}")
        return 0 if renamed == len(results) else 2
    finally:
        conn.close()


if __name__ == "__main__":
    raise SystemExit(main())
