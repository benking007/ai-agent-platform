#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""工信部《软件业运行情况》月报。重点企业统计，不是全行业普查。"""

from __future__ import annotations

import re

from . import common
from . import miit_cms

NAME = "MIIT-Software"
COLUMNS = (
    "https://www.miit.gov.cn/jgsj/yxj/xxfb/index.html",
    "https://www.miit.gov.cn/gxsj/tjfx/rjy/index.html",
)
TITLE_KEY = "软件业运行情况"


def _period(title):
    m = re.search(r"(20\d{2})年\s*1\s*[—\-－]\s*(\d{1,2})\s*月", title)
    if m:
        return f"{m.group(1)}-{int(m.group(2)):02d}"
    m = re.search(r"(20\d{2})年(\d{1,2})月份", title)
    if m:
        return f"{m.group(1)}-{int(m.group(2)):02d}"
    return None


def _signed(word, number):
    v = common.to_float(number)
    if v is None:
        return None
    if word == "下降":
        return -abs(v)
    return v


def _parse(text):
    row = {
        "revenue_100mn": None,
        "revenue_yoy_pct": None,
        "profit_100mn": None,
        "profit_yoy_pct": None,
        "export_usd_100mn": None,
        "export_yoy_pct": None,
        "cloud_bigdata_100mn": None,
        "cloud_bigdata_yoy_pct": None,
        "cloud_bigdata_share_of_it_pct": None,
        "ic_design_100mn": None,
        "ic_design_yoy_pct": None,
    }
    m = re.search(r"软件业务收入(?:合计)?\s*([0-9.]+)\s*亿元，同比(增长|下降)\s*([0-9.]+)\s*%", text)
    if not m:
        m = re.search(r"软件业务收入同比(增长|下降)\s*([0-9.]+)\s*%", text)
        if m:
            row["revenue_yoy_pct"] = _signed(m.group(1), m.group(2))
    else:
        row["revenue_100mn"] = common.to_float(m.group(1))
        row["revenue_yoy_pct"] = _signed(m.group(2), m.group(3))
    m = re.search(r"利润总额\s*([0-9.]+)\s*亿元，同比(增长|下降)\s*([0-9.]+)\s*%", text)
    if m:
        row["profit_100mn"] = common.to_float(m.group(1))
        row["profit_yoy_pct"] = _signed(m.group(2), m.group(3))
    m = re.search(r"软件业务出口\s*([0-9.]+)\s*亿美元，同比(增长|下降)\s*([0-9.]+)\s*%", text)
    if m:
        row["export_usd_100mn"] = common.to_float(m.group(1))
        row["export_yoy_pct"] = _signed(m.group(2), m.group(3))
    m = re.search(
        r"云计算、大数据服务共实现收入(?:\s*([0-9.]+)\s*亿元，)?同比(增长|下降)\s*([0-9.]+)\s*%"
        r"(?:，占信息技术服务收入的\s*([0-9.]+)\s*%)?",
        text,
    )
    if m:
        row["cloud_bigdata_100mn"] = common.to_float(m.group(1)) if m.group(1) else None
        row["cloud_bigdata_yoy_pct"] = _signed(m.group(2), m.group(3))
        row["cloud_bigdata_share_of_it_pct"] = common.to_float(m.group(4)) if m.group(4) else None
    m = re.search(
        r"集成电路设计收入(?:\s*([0-9.]+)\s*亿元，)?同比(增长|下降)\s*([0-9.]+)\s*%",
        text,
    )
    if m:
        row["ic_design_100mn"] = common.to_float(m.group(1)) if m.group(1) else None
        row["ic_design_yoy_pct"] = _signed(m.group(2), m.group(3))
    return row


def monthly(limit=6):
    found = []
    seen = set()
    for column in COLUMNS:
        for art in miit_cms.column_articles(column, TITLE_KEY, limit=max(int(limit) * 3, 12)):
            period = _period(art["title"])
            if not period or period in seen:
                continue
            seen.add(period)
            found.append({**art, "period": period})
    found.sort(key=lambda r: r["period"], reverse=True)
    found = found[: int(limit)]
    if not found:
        html = common.http_get_text(COLUMNS[0])
        return common.handoff_unparsed(
            html=html,
            stem="miit-software-list",
            url=COLUMNS[0],
            reason="工信部软件业栏目未列出运行情况稿，请阅读列表全文。",
        )
    rows = []
    for art in found:
        html = common.http_get_text(art["url"])
        parsed = _parse(common.strip_tags(html))
        if parsed["revenue_100mn"] is None and parsed["revenue_yoy_pct"] is None:
            return common.handoff_unparsed(
                html=html,
                stem="miit-software",
                url=art["url"],
                reason="软件业运行情况稿未抽出软件业务收入，请阅读全文。",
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
            "工信部软件和信息技术服务业运行情况。收入、利润单位亿元，出口单位亿美元。"
            "统计范围是重点软件企业，不是全行业普查。"
            "云计算与大数据是合计数，不拆开。"
        ),
        "count": len(rows),
    }
