#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""工信部《电子信息制造业运行情况》月报。规上口径，累计到当月。"""

from __future__ import annotations

import re

from . import common
from . import miit_cms

NAME = "MIIT-Electronics"
COLUMNS = (
    "https://www.miit.gov.cn/jgsj/yxj/xxfb/index.html",
    "https://www.miit.gov.cn/gxsj/tjfx/dzxx/index.html",
)
TITLE_KEY = "电子信息制造业运行情况"


def _period(title):
    m = re.search(r"(20\d{2})年\s*1\s*[—\-－]\s*(\d{1,2})\s*月", title)
    if m:
        return f"{m.group(1)}-{int(m.group(2)):02d}"
    m = re.search(r"(20\d{2})年一季度", title)
    if m:
        return f"{m.group(1)}-03"
    m = re.search(r"(20\d{2})年(\d{1,2})月份", title)
    if m:
        return f"{m.group(1)}-{int(m.group(2)):02d}"
    return None


def _signed(text, number, unit):
    v = common.to_float(number)
    if v is None:
        return None
    if unit == "倍":
        v *= 100
    if "下降" in text or "降低" in text:
        v = -abs(v)
    return round(v, 2)


def _money_to_100mn(value, unit):
    v = common.to_float(value)
    if v is None:
        return None
    if unit == "万亿元":
        return round(v * 10000, 4)
    return v


def _parse(text):
    row = {
        "value_added_yoy_pct": None,
        "value_added_month_yoy_pct": None,
        "revenue_100mn": None,
        "revenue_yoy_pct": None,
        "revenue_month_100mn": None,
        "revenue_month_yoy_pct": None,
        "profit_100mn": None,
        "profit_yoy_pct": None,
        "export_delivery_yoy_pct": None,
        "export_delivery_month_yoy_pct": None,
        "fai_yoy_pct": None,
    }
    m = re.search(
        r"1\s*[—\-－]\s*\d{1,2}月份，规模以上电子信息制造业增加值同比(增长|下降)\s*([0-9.]+)\s*%",
        text,
    )
    if m:
        row["value_added_yoy_pct"] = _signed(m.group(1), m.group(2), "%")
    m = re.search(
        r"(?<![0-9—\-－])(\d{1,2})月份，规模以上电子信息制造业增加值同比(增长|下降)\s*([0-9.]+)\s*%",
        text,
    )
    if m:
        row["value_added_month_yoy_pct"] = _signed(m.group(2), m.group(3), "%")
    m = re.search(
        r"实现营业收入\s*([0-9.]+)\s*(万亿元|亿元)，同比(增长|下降)\s*([0-9.]+)\s*(%|倍)",
        text,
    )
    if m:
        row["revenue_100mn"] = _money_to_100mn(m.group(1), m.group(2))
        row["revenue_yoy_pct"] = _signed(m.group(3), m.group(4), m.group(5))
    m = re.search(
        r"(?<![0-9—\-－])\d{1,2}月份，规模以上电子信息制造业营业收入\s*([0-9.]+)\s*(万亿元|亿元)，同比(增长|下降)\s*([0-9.]+)\s*(%|倍)",
        text,
    )
    if m:
        row["revenue_month_100mn"] = _money_to_100mn(m.group(1), m.group(2))
        row["revenue_month_yoy_pct"] = _signed(m.group(3), m.group(4), m.group(5))
    m = re.search(
        r"实现利润总额\s*([0-9.]+)\s*(万亿元|亿元)，同比(增长|下降)\s*([0-9.]+)\s*(%|倍)",
        text,
    )
    if m:
        row["profit_100mn"] = _money_to_100mn(m.group(1), m.group(2))
        row["profit_yoy_pct"] = _signed(m.group(3), m.group(4), m.group(5))
    m = re.search(
        r"1\s*[—\-－]\s*\d{1,2}月份，规模以上电子信息制造业(?:累计)?实现出口交货值同比(增长|下降)\s*([0-9.]+)\s*%",
        text,
    )
    if m:
        row["export_delivery_yoy_pct"] = _signed(m.group(1), m.group(2), "%")
    m = re.search(
        r"(?<![0-9—\-－])\d{1,2}月份，规模以上电子信息制造业实现出口交货值同比(增长|下降)\s*([0-9.]+)\s*%",
        text,
    )
    if m:
        row["export_delivery_month_yoy_pct"] = _signed(m.group(1), m.group(2), "%")
    m = re.search(r"固定资产投资同比(增长|下降)\s*([0-9.]+)\s*%", text)
    if m:
        row["fai_yoy_pct"] = _signed(m.group(1), m.group(2), "%")
    return row


def monthly(limit=6):
    found = []
    seen_period = set()
    for column in COLUMNS:
        for art in miit_cms.column_articles(column, TITLE_KEY, limit=max(int(limit) * 3, 12)):
            period = _period(art["title"])
            if not period or period in seen_period:
                continue
            seen_period.add(period)
            found.append({**art, "period": period})
    found.sort(key=lambda r: r["period"], reverse=True)
    found = found[: int(limit)]
    if not found:
        html = common.http_get_text(COLUMNS[0])
        return common.handoff_unparsed(
            html=html,
            stem="miit-electronics-list",
            url=COLUMNS[0],
            reason="工信部电子信息制造业栏目未列出运行情况稿，请阅读列表全文。",
        )
    rows = []
    for art in found:
        html = common.http_get_text(art["url"])
        text = common.strip_tags(html)
        parsed = _parse(text)
        if not any(v is not None for v in parsed.values()):
            return common.handoff_unparsed(
                html=html,
                stem="miit-electronics",
                url=art["url"],
                reason="电子信息制造业运行情况稿未抽出增加值/营收/利润，请阅读全文。",
            )
        rows.append({
            "source": NAME,
            "period": art["period"],
            "coverage": "ytd_through_period",
            "title": art["title"],
            "url": art["url"],
            **parsed,
        })
    return rows, {
        "endpoint": COLUMNS[0],
        "note": (
            "工信部电子信息制造业运行情况，规模以上口径。"
            "金额字段单位为亿元。增加值只有同比，没有绝对额。"
            "利润同比若原文为「倍」，已换算成百分数（1.1倍=110）。"
            "与 NBS 产品产量不是同一口径。"
        ),
        "count": len(rows),
    }
