#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
将 data/ths_flash/*.json 按日文件回灌到数据库（SQLite 或 MySQL）。

数据库类型跟随项目配置：
- .env 里 DB_TYPE=mysql → 写入 MySQL（--db 参数被忽略，连接靠环境变量）
- .env 里 DB_TYPE=sqlite → 写入 SQLite（默认 data/fin_data.db，可用 --db 覆盖）

用法：
  python3 sync_to_db.py                        # 同步所有日期
  python3 sync_to_db.py --date 2026-03-11      # 仅同步指定日期
  python3 sync_to_db.py --init                 # 先初始化表再同步
  python3 sync_to_db.py --db /path/to/fin.db   # 仅 SQLite 模式有效
"""

import argparse
import json
import os
import re
from typing import Optional

from core.db import init_db, upsert_items

# 按日期命名的 JSON：YYYY-MM-DD.json
DATE_PATTERN = re.compile(r"^(\d{4}-\d{2}-\d{2})\.json$")


def _data_dir() -> str:
    root = os.path.dirname(os.path.abspath(__file__))
    return os.path.join(root, "data", "ths_flash")


def load_daily_file(date_str: str) -> list:
    """读取单日 JSON，返回 items 列表。"""
    path = os.path.join(_data_dir(), f"{date_str}.json")
    if not os.path.isfile(path):
        return []
    with open(path, "r", encoding="utf-8") as f:
        data = json.load(f)
    return data.get("items", [])


def list_daily_files() -> list:
    """返回 data/ths_flash 下所有 YYYY-MM-DD.json 的日期列表，升序。"""
    data_dir = _data_dir()
    if not os.path.isdir(data_dir):
        return []
    dates = []
    for name in os.listdir(data_dir):
        m = DATE_PATTERN.match(name)
        if m:
            dates.append(m.group(1))
    return sorted(dates)


def sync_all(
    init: bool = False,
    date_only: Optional[str] = None,
    db_path: Optional[str] = None,
) -> tuple:
    """
    同步 JSON 到数据库。若 init 则先 init_db。
    若 date_only 指定则只同步该日期，否则同步所有日期。
    db_path 可选，不传则使用默认路径。
    返回 (总写入行数, 已同步日期列表)。
    """
    if init:
        init_db(db_path)
    dates = [date_only] if date_only else list_daily_files()
    if not dates:
        return 0, []
    total = 0
    synced = []
    for d in dates:
        items = load_daily_file(d)
        if not items:
            continue
        n = upsert_items(items, d, db_path=db_path)
        total += n
        synced.append(d)
    return total, synced


def main() -> int:
    ap = argparse.ArgumentParser(
        description="同花快讯 JSON 回灌到数据库（DB_TYPE=mysql 或 sqlite 由 .env 决定）",
    )
    ap.add_argument("--init", action="store_true", help="先初始化数据库（建表）")
    ap.add_argument("--date", type=str, default=None, help="仅同步指定日期 YYYY-MM-DD")
    ap.add_argument(
        "--db", type=str, default=None,
        help="SQLite 数据库文件路径；MySQL 模式下被忽略（改用 .env 中的 DB_HOST/DB_USER/...）",
    )
    args = ap.parse_args()

    # MySQL 模式下提醒 --db 会被忽略
    if args.db:
        try:
            from core.db_connection import is_mysql
            if is_mysql():
                print("[warn] DB_TYPE=mysql，--db 参数被忽略（MySQL 连接来自 .env 的 DB_* 变量）")
                args.db = None
        except Exception:
            pass

    total, synced = sync_all(init=args.init, date_only=args.date, db_path=args.db)
    if synced:
        print(f"已同步 {len(synced)} 个日期，共写入 {total} 条：{', '.join(synced)}")
    else:
        print("没有可同步的日期或数据为空")
    return 0


if __name__ == "__main__":
    exit(main())
