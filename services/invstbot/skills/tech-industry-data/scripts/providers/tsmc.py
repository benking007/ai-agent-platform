#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""台积电月营收：官网投资人页面（合并营收，百万新台币，当年数字未经审计）。"""

from __future__ import annotations

import re
from datetime import date

from . import common

NAME = "tsmc"
PAGE = "https://investor.tsmc.com/english/monthly-revenue/{year}"
_MONTHS = {"Jan": 1, "Feb": 2, "Mar": 3, "Apr": 4, "May": 5, "Jun": 6,
           "Jul": 7, "Aug": 8, "Sept": 9, "Oct": 10, "Nov": 11, "Dec": 12}
_ROW = re.compile(r"(Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sept|Oct|Nov|Dec)\.?\s+([\d,]+)\s+(-?[\d.]+)%")


def _year(year):
    url = PAGE.format(year=year)
    text = common.strip_tags(common.http_get_text(url, timeout=60))
    table = text[text.index("Consolidated Net Revenue"):]
    rows = [{
        "period": f"{year}-{_MONTHS[m]:02d}",
        "revenue_twd_mn": common.to_float(v),
        "yoy_pct": common.to_float(y),
        "url": url,
    } for m, v, y in _ROW.findall(table[: table.index("Total")])]
    return rows


def monthly(limit=12):
    rows, year = [], date.today().year
    while len(rows) < int(limit) + 1 and year >= 2013:
        rows = _year(year) + rows
        year -= 1
    for prev, cur in zip(rows, rows[1:]):
        cur["mom_pct"] = round((cur["revenue_twd_mn"] / prev["revenue_twd_mn"] - 1) * 100, 1)
    rows = sorted(rows, key=lambda r: r["period"], reverse=True)[: int(limit)]
    return rows, {
        "note": "台积电合并营收，新台币，当年数字未经审计；含汇率影响，不是美元口径。mom 为本脚本按相邻月自行计算。",
        "count": len(rows),
    }
