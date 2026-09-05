#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""刷新全部用户自选的 quote_cache。

独立运行：
  FIN_DATA_BASE_URL=http://127.0.0.1:8000 python3 scripts/refresh_quotes.py

实时价：一次批量调用 fin-data /api/v1/realtime/quotes。
52 周高低：A 股/港股/ETF 优先读本地 market_daily_kline，失败跳过。
"""
from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.db import init_db  # noqa: E402
from app.quotes import refresh_all_quotes  # noqa: E402


def main() -> int:
    init_db()
    stats = asyncio.run(refresh_all_quotes())
    print(json.dumps(stats, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
