#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""信通院国内手机市场运行分析。官网目录有 WAF，用信通院 gma 站点上的同一份月报正文。"""

from __future__ import annotations

import re
from html import unescape

from . import common

NAME = "CAICT-Phone"
LIST_URL = "https://gma.caict.ac.cn/plat/news"
TITLE_RE = re.compile(r"(20\d{2})年(\d{1,2})月国内手机市场运行分析报告")


def _signed(blob, number):
    v = common.to_float(number)
    if v is None:
        return None
    if "下降" in blob:
        return -abs(v)
    return v


def _parse(text):
    row = {
        "shipments_10k": None,
        "shipments_yoy_pct": None,
        "5g_shipments_10k": None,
        "5g_yoy_pct": None,
        "5g_share_pct": None,
        "ytd_shipments_10k": None,
        "ytd_yoy_pct": None,
        "domestic_brand_10k": None,
        "domestic_brand_share_pct": None,
        "smartphone_10k": None,
        "smartphone_share_pct": None,
        "new_models": None,
    }
    m = re.search(
        r"(\d{1,2})月，国内市场手机出货量\s*([0-9.]+)\s*万部，同比(增长|下降)\s*([0-9.]+)\s*%，"
        r"其中，\s*5G手机\s*([0-9.]+)\s*万部，同比(增长|下降)\s*([0-9.]+)\s*%，占同期手机出货量的\s*([0-9.]+)\s*%",
        text,
    )
    if m:
        row["shipments_10k"] = common.to_float(m.group(2))
        row["shipments_yoy_pct"] = _signed(m.group(3), m.group(4))
        row["5g_shipments_10k"] = common.to_float(m.group(5))
        row["5g_yoy_pct"] = _signed(m.group(6), m.group(7))
        row["5g_share_pct"] = common.to_float(m.group(8))
    m = re.search(
        r"1\s*[-—－]\s*\d{1,2}\s*月，国内市场手机出货量\s*([0-9.]+)\s*万部，同比(增长|下降)\s*([0-9.]+)\s*%",
        text,
    )
    if m:
        row["ytd_shipments_10k"] = common.to_float(m.group(1))
        row["ytd_yoy_pct"] = _signed(m.group(2), m.group(3))
    m = re.search(
        r"(\d{1,2})月，国产品牌手机出货量\s*([0-9.]+)\s*万部，同比(增长|下降)\s*([0-9.]+)\s*%，占同期手机出货量的\s*([0-9.]+)\s*%",
        text,
    )
    if m:
        row["domestic_brand_10k"] = common.to_float(m.group(2))
        row["domestic_brand_share_pct"] = common.to_float(m.group(5))
    m = re.search(
        r"(\d{1,2})月，智能手机出货量\s*([0-9.]+)\s*万部，同比(增长|下降)\s*([0-9.]+)\s*%，占同期手机出货量的\s*([0-9.]+)\s*%",
        text,
    )
    if m:
        row["smartphone_10k"] = common.to_float(m.group(2))
        row["smartphone_share_pct"] = common.to_float(m.group(5))
    m = re.search(r"(\d{1,2})月，国内手机上市新机型\s*([0-9.]+)\s*款", text)
    if m:
        row["new_models"] = common.to_float(m.group(2))
    return row


def monthly(limit=6):
    html = common.http_get_text(LIST_URL)
    found = []
    seen = set()
    for href, title in re.findall(r'href="([^"]+)"[^>]*>([^<]{10,160})', html):
        title = unescape(common.strip_tags(title)).strip()
        m = TITLE_RE.search(title)
        if not m:
            continue
        period = f"{m.group(1)}-{int(m.group(2)):02d}"
        if period in seen:
            continue
        seen.add(period)
        url = href if href.startswith("http") else "https://gma.caict.ac.cn" + href
        found.append({"period": period, "title": title, "url": url})
    found.sort(key=lambda r: r["period"], reverse=True)
    found = found[: int(limit)]
    if not found:
        return common.handoff_unparsed(
            html=html,
            stem="caict-phone-list",
            url=LIST_URL,
            reason="信通院手机月报列表未抽出，请阅读全文。",
        )
    rows = []
    for art in found:
        page = common.http_get_text(art["url"])
        parsed = _parse(common.strip_tags(page))
        if parsed["shipments_10k"] is None:
            return common.handoff_unparsed(
                html=page,
                stem="caict-phone",
                url=art["url"],
                reason="国内手机市场运行分析报告未抽出出货量，请阅读全文。",
            )
        rows.append({"source": NAME, "period": art["period"], "title": art["title"], "url": art["url"], **parsed})
    return rows, {
        "endpoint": LIST_URL,
        "note": (
            "中国信通院国内手机市场运行分析报告，国内市场出货，单位万部。"
            "不是 NBS 产量，也不是 IDC 全球出货。"
            "正文来自信通院 gma 站点，官网目录页脚本访问被拦。"
        ),
        "count": len(rows),
    }
