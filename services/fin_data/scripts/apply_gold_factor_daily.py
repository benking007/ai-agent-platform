#!/usr/bin/env python3
"""执行 migrations/20260911_gold_factor_daily.sql（幂等）。

只允许 SQLite 或本机/测试库。生产执行由主代理完成，本脚本默认拒绝远程生产库。

用法（在 services/fin_data 下）：
  ./.venv/bin/python3 scripts/apply_gold_factor_daily.py
  DB_TYPE=sqlite DB_SQLITE_PATH=/tmp/gold_factor_test.db \\
    ./.venv/bin/python3 scripts/apply_gold_factor_daily.py
"""

from __future__ import annotations

import os
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))
_FINDATA_ROOT = os.path.dirname(_HERE)
_SQL = os.path.join(_FINDATA_ROOT, "migrations", "20260911_gold_factor_daily.sql")
if _FINDATA_ROOT not in sys.path:
    sys.path.insert(0, _FINDATA_ROOT)


def _refuse_remote_prod() -> None:
    from core.db_config import DB_HOST, DB_NAME, DB_TYPE

    if DB_TYPE != "mysql":
        return
    host = (DB_HOST or "").strip().lower()
    name = (DB_NAME or "").strip().lower()
    local = host.startswith(("127.", "localhost", "::1"))
    test = "_test" in name or name.startswith("test_")
    if os.environ.get("FIN_DATA_APPLY_PROD") == "1":
        return
    if not local and not test:
        raise SystemExit(
            f"refuse: {DB_NAME!r}@{DB_HOST} looks like remote production; "
            "set FIN_DATA_APPLY_PROD=1 only when the main agent applies this DDL"
        )


def main() -> int:
    _refuse_remote_prod()
    from core.db_config import DB_HOST, DB_NAME, DB_TYPE, is_mysql
    from core.gold_factor_db import init_table, latest_date

    if not os.path.isfile(_SQL):
        print(f"missing {_SQL}")
        return 1
    init_table()
    mx = latest_date()
    print(
        f"applied gold_factor_daily on {DB_TYPE} "
        f"{DB_HOST}/{DB_NAME if is_mysql() else os.environ.get('DB_SQLITE_PATH', '')} "
        f"latest_date={mx or 'empty'}"
    )
    print("ddl:", "mysql" if is_mysql() else "sqlite")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
