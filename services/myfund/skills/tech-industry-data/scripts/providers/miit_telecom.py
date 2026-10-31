#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
工信部通信业统计月报
来源：https://www.miit.gov.cn/gxsj/tjfx/txy/
数据：5G用户数、宽带用户数、移动用户总数、电信业务收入
"""

from __future__ import annotations

import re

from . import common
from . import miit_cms

NAME = "MIIT-Telecom"
LIST_URL = "https://www.miit.gov.cn/gxsj/tjfx/txy/index.html"

_TITLE_KEY = "通信业"

_PATTERNS = {
    "mobile_users_100mn": (r"移动电话用户总数达\s*(\d+[\d.,]*)\s*亿", "亿户"),
    "5g_users_100mn": (r"5G移动电话用户达\s*(\d+[\d.,]*)\s*亿", "亿户"),
    "broadband_users_100mn": (r"固定互联网宽带接入用户总数达\s*(\d+[\d.,]*)\s*亿", "亿户"),
    "gigabit_users_100mn": (r"1000Mbps及以上接入速率的固定互联网宽带接入用户达\s*(\d+[\d.,]*)\s*亿", "亿户"),
    "5g_base_stations_10k": (r"5G基站总数达\s*(\d+[\d.,]*)\s*万", "万个"),
    "telecom_revenue_100mn": (r"电信业务收入累计完成\s*(\d+[\d.,]*)\s*万亿", "万亿元，入库时换算成亿元"),
    "telecom_revenue_yoy_pct": (r"电信业务收入[^。；]{0,30}?同比(增长|下降)\s*([-\d.]+)\s*%", "%"),
    "mobile_traffic_100mn_gb": (r"移动互联网累计流量达\s*(\d+[\d.,]*)\s*亿\s*G", "亿GB"),
    "mobile_traffic_yoy_pct": (r"移动互联网累计流量[^。；]{0,24}?同比(增长|下降)\s*([-\d.]+)\s*%", "%"),
    "iot_users_100mn": (r"(?:蜂窝|移动)物联网终端用户\s*(\d+[\d.,]*)\s*亿", "亿户"),
}


def _list_articles(limit=6):
    items = []
    for art in miit_cms.column_articles(LIST_URL, _TITLE_KEY, limit=max(int(limit) * 4, 16)):
        if "运行" not in art["title"] and "统计" not in art["title"]:
            continue
        items.append((art["url"], art["title"]))
        if len(items) >= int(limit):
            break
    return items


def _parse_period(title):
    m = re.search(r"(20\d{2})年前(\d{1,2})个?月", title)
    if m:
        return f"{m.group(1)}-{int(m.group(2)):02d}"
    m = re.search(r"(20\d{2})年\s*1\s*[—\-－]\s*(\d{1,2})\s*月", title)
    if m:
        return f"{m.group(1)}-{int(m.group(2)):02d}"
    m = re.search(r"(20\d{2})年(\d{1,2})月", title)
    if m:
        return f"{m.group(1)}-{int(m.group(2)):02d}"
    return None


def _parse_article(url):
    html = common.http_get_text(url)
    text = common.strip_tags(html)
    row = {}
    for field, (pat, _unit) in _PATTERNS.items():
        m = re.search(pat, text)
        if not m:
            row[field] = None
            continue
        if field == "telecom_revenue_100mn":
            v = common.to_float(m.group(1))
            row[field] = None if v is None else round(v * 10000, 2)
            continue
        if m.lastindex and m.lastindex >= 2 and m.group(1) in ("增长", "下降"):
            v = common.to_float(m.group(2))
            if v is not None and m.group(1) == "下降":
                v = -abs(v)
            row[field] = v
            continue
        row[field] = common.to_float(m.group(1))
    return row


def monthly(limit=6):
    """拉取工信部通信业统计月报。"""
    articles = _list_articles(limit)
    if not articles:
        html = common.http_get_text(LIST_URL)
        return common.handoff_unparsed(
            html=html,
            stem="miit-telecom-list",
            url=LIST_URL,
            reason="工信部通信业月报列表未抽出链接，请阅读列表全文。",
        )
    rows = []
    for url, title in articles:
        period = _parse_period(title)
        try:
            data = _parse_article(url)
        except Exception as e:
            data = {"parse_error": str(e)}
        rows.append({
            "source": "MIIT-Telecom",
            "period": period,
            "title": title,
            "url": url,
            **data,
        })
    numeric = [k for k in _PATTERNS if any(r.get(k) is not None for r in rows)]
    if not numeric:
        html = common.http_get_text(articles[0][0])
        return common.handoff_unparsed(
            html=html,
            stem="miit-telecom",
            url=articles[0][0],
            reason="工信部通信业月报正则未抽出用户/基站数字，请阅读全文。",
        )
    meta = {
        "endpoint": LIST_URL,
        "note": (
            "工信部通信业统计月报，累计到当月。"
            "用户、基站是到达数。电信业务收入已换算成亿元。"
            "不是三家运营商各自的季度公告。"
        ),
        "count": len(rows),
    }
    return rows, meta
