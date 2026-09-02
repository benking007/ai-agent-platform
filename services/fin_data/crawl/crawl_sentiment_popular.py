#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
抓取同花顺人气股 TopN 并写入 SQLite（sentiment_popular 表）。

用法示例：

  # 抓取今天的人气 Top 100
  python3 crawl_sentiment_popular.py

  # 抓取指定日期的人气 Top 50
  python3 crawl_sentiment_popular.py --date 2026-03-12 --top-n 50
"""

from __future__ import annotations

import argparse
from datetime import date, datetime
from typing import Any, List

import requests

import _repo_root  # noqa: F401
from core.db import upsert_sentiment_popular_day


API_URL = "https://api.zizizaizai.com/open/sentiment/media/ths2/top"


def _parse_args() -> argparse.Namespace:
  ap = argparse.ArgumentParser(description="抓取同花顺人气股 TopN 并写入 SQLite")
  ap.add_argument(
      "--date",
      help="目标日期 YYYY-MM-DD（默认：今天）",
  )
  ap.add_argument(
      "--top-n",
      type=int,
      default=100,
      help="Top N（默认 100）",
  )
  ap.add_argument(
      "--timeout",
      type=float,
      default=5.0,
      help="HTTP 超时时间（秒），默认 5",
  )
  return ap.parse_args()


def _today_str() -> str:
  return date.today().strftime("%Y-%m-%d")


def fetch_sentiment_top(date_str: str, top_n: int, timeout: float = 5.0) -> List[Any]:
  """
  从远端接口拉取指定日期的人气股 TopN。
  直接返回接口中的 data 数组（若存在），否则返回空列表。
  """
  params = {
      "date1": date_str,
      "top_n": top_n,
  }
  resp = requests.get(API_URL, params=params, timeout=timeout)
  resp.raise_for_status()
  data = resp.json()
  if isinstance(data, dict) and "data" in data:
      items = data.get("data") or []
  elif isinstance(data, list):
      items = data
  else:
      items = []
  return items if isinstance(items, list) else []


def main() -> int:
  args = _parse_args()
  date_str = args.date or _today_str()
  top_n = max(1, min(args.top_n, 500))

  print(f"[INFO] fetching sentiment top{top_n} for {date_str} ...")
  items = fetch_sentiment_top(date_str, top_n=top_n, timeout=args.timeout)
  print(f"[INFO] fetched {len(items)} records from upstream")

  if not items:
      print("[WARN] no data returned from upstream")
      return 1

  invalid = [
      it for it in items
      if not isinstance(it, dict)
      or not str(it.get("symbol_code") or "").strip()
      or not str(it.get("symbol_name") or "").strip()
  ]
  if invalid:
      print(f"[ERROR] upstream returned {len(invalid)} invalid records")
      return 1

  written = upsert_sentiment_popular_day(date_str, items)
  print(f"[INFO] upsert_sentiment_popular_day wrote {written} rows for {date_str}")
  return 0


if __name__ == "__main__":
  raise SystemExit(main())
