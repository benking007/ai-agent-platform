#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""美国财政部日度国债收益率曲线。官方 CSV，无 key。不是 FRED 转载。"""

from __future__ import annotations

import csv
import io
from datetime import date

from .common import http_get_text, to_float

NAME = "treasury"
BASE = (
    "https://home.treasury.gov/resource-center/data-chart-center/interest-rates/"
    "daily-treasury-rates.csv"
)

# 官网表头 → 输出字段
COLMAP = {
    "Date": "date",
    "1 Mo": "m1",
    "1.5 Month": "m1_5",
    "2 Mo": "m2",
    "3 Mo": "m3",
    "4 Mo": "m4",
    "6 Mo": "m6",
    "1 Yr": "y1",
    "2 Yr": "y2",
    "3 Yr": "y3",
    "5 Yr": "y5",
    "7 Yr": "y7",
    "10 Yr": "y10",
    "20 Yr": "y20",
    "30 Yr": "y30",
}


def _ymd(raw):
    s = (raw or "").strip()
    parts = s.split("/")
    if len(parts) != 3:
        return s or None
    m, d, y = parts
    return f"{int(y):04d}-{int(m):02d}-{int(d):02d}"


def yield_curve(year=None, limit=10):
    """整条曲线（1M–30Y），最新在前。另给 t10y2y = 10Y − 2Y。"""
    year = int(year or date.today().year)
    url = (
        f"{BASE}/{year}/all?type=daily_treasury_yield_curve"
        f"&field_tdr_date_value={year}&page&_format=csv"
    )
    raw = http_get_text(url)
    reader = csv.DictReader(io.StringIO(raw))
    rows = []
    for rec in reader:
        row = {}
        for k, v in rec.items():
            key = COLMAP.get((k or "").strip())
            if not key:
                continue
            if key == "date":
                row["date"] = _ymd(v)
            else:
                row[key] = to_float(v)
        if not row.get("date"):
            continue
        y10, y2 = row.get("y10"), row.get("y2")
        if y10 is not None and y2 is not None:
            row["t10y2y"] = round(y10 - y2, 4)
        rows.append(row)
    if not rows:
        raise RuntimeError(f"美国财政部该年无收益率曲线: {year}")
    if limit:
        rows = rows[: int(limit)]
    return rows, f"daily_treasury_yield_curve_{year}"
