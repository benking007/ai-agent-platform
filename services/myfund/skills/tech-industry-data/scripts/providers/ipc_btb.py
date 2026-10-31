#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
IPC 北美 PCB 统计月报
来源：https://www.ipc.org/ipc-releases-north-america-pcb-statistics-report
数据：North America PCB Book-to-Bill 比率、出货额、订单额（月度）
注意：IPC 免费发布月度新闻稿，PCB 行业景气先行指标。
"""

from __future__ import annotations

import re
from html import unescape
from urllib.parse import urljoin

from . import common

NAME = "IPC"
SEARCH_URL = "https://www.ipc.org/ipc-releases-north-america-pcb-statistics-report"
NEWS_URL = "https://www.ipc.org/news-and-views/"

_MONTH_MAP = {
    "january": "01", "february": "02", "march": "03", "april": "04",
    "may": "05", "june": "06", "july": "07", "august": "08",
    "september": "09", "october": "10", "november": "11", "december": "12",
    "jan": "01", "feb": "02", "mar": "03", "apr": "04",
    "jun": "06", "jul": "07", "aug": "08", "sep": "09",
    "oct": "10", "nov": "11", "dec": "12",
}


def _list_from_news(limit=6):
    """从 IPC 新闻页面抓取 PCB 统计报告链接。"""
    html = common.http_get_text(NEWS_URL)
    items = []
    for href, title in re.findall(
        r'href="([^"]*pcb-statistics[^"]*)"[^>]*>([^<]{5,120})',
        html, flags=re.I,
    ):
        title = unescape(common.strip_tags(title)).strip()
        url = href if href.startswith("http") else urljoin("https://www.ipc.org", href)
        items.append((url, title))
    # 去重
    seen = set()
    out = []
    for url, title in items:
        if url in seen:
            continue
        seen.add(url)
        out.append((url, title))
        if len(out) >= int(limit):
            break
    return out


def _parse_period_from_text(text):
    """从文章文本推断统计期次，如 'July 2026' → '2026-07'。"""
    m = re.search(
        r"(?:for|of|in)\s+(January|February|March|April|May|June|July|August|"
        r"September|October|November|December|Jan|Feb|Mar|Apr|Jun|Jul|Aug|Sep|Oct|Nov|Dec)"
        r"\s+(20\d{2})",
        text, flags=re.I,
    )
    if m:
        mo = _MONTH_MAP.get(m.group(1).lower(), "00")
        return f"{m.group(2)}-{mo}"
    return None


def _parse_article(url):
    html = common.http_get_text(url)
    text = common.strip_tags(html)
    period = _parse_period_from_text(text)
    # Book-to-Bill
    btb = None
    bm = re.search(r"book[- ]to[- ]bill[^.]*?([0-9]\.[0-9]+)", text, flags=re.I)
    if bm:
        btb = common.to_float(bm.group(1))
    # 出货额
    shipments = None
    sm = re.search(r"(?:shipments?|billings?)[^.]*?\$([0-9][0-9.,]+)\s*million", text, flags=re.I)
    if sm:
        shipments = common.to_float(sm.group(1))
    # 订单额
    bookings = None
    om = re.search(r"(?:orders?|bookings?)[^.]*?\$([0-9][0-9.,]+)\s*million", text, flags=re.I)
    if om:
        bookings = common.to_float(om.group(1))
    # 同比
    yoy = None
    ym = re.search(r"(increased?|decreased?|grew?|declined?|up|down)\s+([0-9.]+)\s*%", text, flags=re.I)
    if ym:
        yoy = common.to_float(ym.group(2))
        if ym.group(1).lower() in ("decreased", "declined", "down"):
            yoy = -abs(yoy) if yoy is not None else None
    return period, btb, shipments, bookings, yoy


def btb(limit=6):
    """获取 IPC 北美 PCB Book-to-Bill 月度数据。"""
    # 先尝试直接从搜索页抓链接
    items = []
    try:
        html = common.http_get_text(SEARCH_URL)
        for href, title in re.findall(
            r'href="([^"]*(?:pcb|electronic)[^"]*statistics[^"]*)"[^>]*>([^<]{5,120})',
            html, flags=re.I,
        ):
            title = unescape(common.strip_tags(title)).strip()
            url = href if href.startswith("http") else urljoin("https://www.ipc.org", href)
            items.append((url, title))
    except Exception:
        pass

    if not items:
        items = _list_from_news(limit)

    if not items:
        # 直接解析入口页本身
        try:
            html = common.http_get_text(SEARCH_URL)
            text = common.strip_tags(html)
            period, btb_val, ship, book, yoy = _parse_article(SEARCH_URL)
            rows = [{
                "source": "IPC",
                "period": period,
                "title": "IPC North America PCB Statistics",
                "url": SEARCH_URL,
                "book_to_bill": btb_val,
                "shipments_usd_mn": ship,
                "bookings_usd_mn": book,
                "yoy_pct": yoy,
            }]
            meta = {
                "endpoint": SEARCH_URL,
                "note": "IPC 北美 PCB Book-to-Bill 月报。B2B>1 说明订单超出货（景气扩张）。",
                "count": len(rows),
            }
            return rows, meta
        except Exception as e:
            html = common.http_get_text(SEARCH_URL)
            return common.handoff_unparsed(
                html=html,
                stem="ipc-btb",
                url=SEARCH_URL,
                reason=f"IPC PCB 统计页正则未抽出 Book-to-Bill，请阅读全文。({e})",
            )

    rows = []
    for url, title in items[:int(limit)]:
        try:
            period, btb_val, ship, book, yoy = _parse_article(url)
        except Exception as e:
            rows.append({
                "source": "IPC",
                "title": title,
                "url": url,
                "error": str(e),
            })
            continue
        rows.append({
            "source": "IPC",
            "period": period,
            "title": title,
            "url": url,
            "book_to_bill": btb_val,
            "shipments_usd_mn": ship,
            "bookings_usd_mn": book,
            "yoy_pct": yoy,
        })

    if not any(r.get("book_to_bill") is not None for r in rows):
        url, title = items[0]
        html = common.http_get_text(url)
        return common.handoff_unparsed(
            html=html,
            stem="ipc-btb",
            url=url,
            reason="IPC PCB 稿正则未抽出 Book-to-Bill，请阅读全文。",
        )

    meta = {
        "endpoint": SEARCH_URL,
        "note": (
            "IPC 北美 PCB Statistics Report 月报。"
            "B2B>1：订单超出货，行业扩张；B2B<1：订单低于出货，行业收缩。"
            "金额单位：百万美元。"
        ),
        "count": len(rows),
    }
    return rows, meta
