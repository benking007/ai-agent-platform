#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""一次性：备份并删除 flow_dragon_tiger 的 2026-08-24 行（保留 2026-08-23）。"""
from __future__ import annotations

import csv
import os
import sys
from datetime import datetime

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core.db import get_connection  # noqa: E402
from core.db_config import DB_HOST, DB_NAME, is_mysql  # noqa: E402

BACKUP_DIR = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "data",
    "backups",
)
TARGET_DATES = ("2026-08-24", "20260824")
KEEP_DATES = ("2026-08-23", "20260823")


def main() -> int:
    os.makedirs(BACKUP_DIR, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d%H%M%S")
    backup = os.path.join(BACKUP_DIR, f"flow_dragon_tiger_20260824_{stamp}.csv")
    print(f"db mysql={is_mysql()} host={DB_HOST} name={DB_NAME}")
    conn = get_connection()
    try:
        cur = conn.cursor() if hasattr(conn, "cursor") else None
        ph = ",".join(["%s" if is_mysql() else "?"] * len(TARGET_DATES))
        sql_sel = (
            "SELECT * FROM flow_dragon_tiger "
            f"WHERE trade_date IN ({ph})"
        )
        params = TARGET_DATES
        if cur is not None:
            cur.execute(sql_sel, params)
            rows = cur.fetchall()
            cols = [d[0] for d in (cur.description or [])]
        else:
            raw = conn.execute(sql_sel, params)
            rows = raw.fetchall()
            cols = [d[0] for d in (raw.description or [])]
        items = []
        for r in rows or []:
            if isinstance(r, dict):
                items.append(r)
                if not cols:
                    cols = list(r.keys())
            else:
                items.append(dict(zip(cols, r)))
        print(f"select 2026-08-24 count={len(items)}")
        if items:
            with open(backup, "w", encoding="utf-8", newline="") as f:
                w = csv.DictWriter(f, fieldnames=cols or list(items[0].keys()))
                w.writeheader()
                w.writerows(items)
            print(f"backup={backup}")
        else:
            print("no 2026-08-24 rows; skip delete")
            return 0

        ph_keep = ",".join(["%s" if is_mysql() else "?"] * len(KEEP_DATES))
        sql_keep = f"SELECT COUNT(*) AS n FROM flow_dragon_tiger WHERE trade_date IN ({ph_keep})"
        if cur is not None:
            cur.execute(sql_keep, KEEP_DATES)
            keep_row = cur.fetchone()
        else:
            keep_row = conn.execute(sql_keep, KEEP_DATES).fetchone()
        keep_n = keep_row["n"] if isinstance(keep_row, dict) else (keep_row[0] if keep_row else 0)
        print(f"keep 2026-08-23 count={keep_n}")

        sql_del = f"DELETE FROM flow_dragon_tiger WHERE trade_date IN ({ph})"
        if cur is not None:
            cur.execute(sql_del, params)
            deleted = cur.rowcount
        else:
            cur2 = conn.execute(sql_del, params)
            deleted = cur2.rowcount
        conn.commit()
        print(f"deleted={deleted}")
        return 0
    except Exception as exc:  # noqa: BLE001
        try:
            conn.rollback()
        except Exception:  # noqa: BLE001
            pass
        print(f"FAIL: {exc}")
        return 1
    finally:
        conn.close()


if __name__ == "__main__":
    raise SystemExit(main())
