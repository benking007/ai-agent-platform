#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
国家统计局（NBS）月度工业产品产量 - 电子信息品类
数据：集成电路（亿块）、手机（万部）、微型计算机（万台）、彩色电视（万台）、工业机器人（套）、服务机器人（套）
来源：https://www.stats.gov.cn/sj/zxfb/（月度「规模以上工业增加值」新闻稿，HTML格式）
无需 API Key。easyquery.htm 已被 WAF UrlACL 拦截，不用。
"""

from __future__ import annotations

import re
from html import unescape
from urllib.parse import urljoin

from . import common

NAME = "NBS"
LIST = "https://www.stats.gov.cn/sj/zxfb/"

# 匹配"规模以上工业增加值"类月报链接
ARTICLE_RE = re.compile(
    r"href=\"(\./\d{6}/t\d+_\d+\.html)\"[^>]*title='([^']*规模以上工业增加值[^']*)'",
    flags=re.I,
)

# 期次解析：2026年3月份 / 2026年1—2月份
PERIOD_RE = re.compile(r"(\d{4})年(?:1\s*[—\-]\s*2月份|(\d{1,2})月份)")

# 各产品正则（从文章文字表格中提取当月值和同比）
# 格式通常：产品名（单位） 当月值 同比% 累计值 累计同比%
PRODUCT_PATTERNS = {
    "ic": re.compile(
        r"集成电路[（(]亿块[）)]\s*([0-9.]+)\s+(-?[0-9.]+)\s+([0-9.]+)\s+(-?[0-9.]+)"
    ),
    "phone": re.compile(
        r"移动通信手持机[（(][^）)]*[）)]\s*([0-9.]+)\s+(-?[0-9.]+)\s+([0-9.]+)\s+(-?[0-9.]+)"
    ),
    "pc": re.compile(
        r"微型计算机设备[（(][^）)]*[）)]\s*([0-9.]+)\s+(-?[0-9.]+)\s+([0-9.]+)\s+(-?[0-9.]+)"
    ),
    "tv": re.compile(
        r"彩色电视机[（(][^）)]*[）)]\s*([0-9.]+)\s+(-?[0-9.]+)\s+([0-9.]+)\s+(-?[0-9.]+)"
    ),
    "robot": re.compile(
        r"工业机器人[（(]套[）)]\s*([0-9.]+)\s+(-?[0-9.]+)\s+([0-9.]+)\s+(-?[0-9.]+)"
    ),
    "service_robot": re.compile(
        r"服务机器人[（(]套[）)]\s*([0-9.]+)\s+(-?[0-9.]+)\s+([0-9.]+)\s+(-?[0-9.]+)"
    ),
}

ITEM_META = {
    "ic":    ("集成电路", "亿块"),
    "phone": ("移动通信手持机（手机）", "万部"),
    "pc":    ("微型计算机设备", "万台"),
    "tv":    ("彩色电视机", "万台"),
    "robot": ("工业机器人", "套"),
    "service_robot": ("服务机器人", "套"),
}


def _parse_period(title):
    m = PERIOD_RE.search(unescape(title or ""))
    if not m:
        return None, None
    year = m.group(1)
    if m.group(2):
        return f"{year}-{int(m.group(2)):02d}", "month"
    return f"{year}-02", "jan_feb"


def _list_articles(limit=12):
    want = max(int(limit) * 4, 16)
    found = []
    seen = set()
    for i in range(0, (want // 10) + 2):
        page_url = LIST if i == 0 else urljoin(LIST, f"index_{i}.html")
        try:
            html = common.http_get_text(page_url)
        except Exception:
            break
        for href, title in ARTICLE_RE.findall(html):
            title = unescape(title).strip()
            if "国民经济" in title:
                continue
            url = urljoin(page_url, href)
            if url in seen:
                continue
            seen.add(url)
            period, coverage = _parse_period(title)
            if not period:
                continue
            found.append({"url": url, "title": title, "period": period, "coverage": coverage})
        if len(found) >= int(limit):
            break
    return found[:int(limit)], LIST


def _parse_article(html, items):
    text = common.strip_tags(html)
    result = {}
    for key in items:
        pat = PRODUCT_PATTERNS.get(key)
        if not pat:
            continue
        m = pat.search(text)
        if m:
            result[key] = {
                "value": common.to_float(m.group(1)),
                "yoy_pct": common.to_float(m.group(2)),
                "ytd_value": common.to_float(m.group(3)),
                "ytd_yoy_pct": common.to_float(m.group(4)),
            }
    return result


def monthly(item="ic", limit=12):
    """
    拉取 NBS 月度电子产品产量。
    item: ic | phone | pc | tv | all
    """
    item = item.strip().lower()
    if item == "all":
        items_to_parse = list(ITEM_META.keys())
    elif item in ITEM_META:
        items_to_parse = [item]
    else:
        raise SystemExit(
            f"[错误] nbs --item 为 {'|'.join(ITEM_META.keys())}|all"
        )

    articles, list_url = _list_articles(limit)
    if not articles:
        html = common.http_get_text(LIST)
        return common.handoff_unparsed(
            html=html,
            stem="nbs-elec-list",
            url=LIST,
            reason="国家统计局列表正则未抽出「规模以上工业增加值」稿，请阅读列表全文。",
        )
    rows = []
    for art in articles:
        try:
            html = common.http_get_text(art["url"])
        except Exception as e:
            rows.append({"source": "NBS", "period": art["period"], "error": str(e)})
            continue
        parsed = _parse_article(html, items_to_parse)
        for key in items_to_parse:
            name, unit = ITEM_META[key]
            if key in parsed:
                d = parsed[key]
                rows.append({
                    "source": "NBS",
                    "item": key,
                    "name": name,
                    "unit": unit,
                    "period": art["period"],
                    "coverage": art["coverage"],
                    "value": d["value"],
                    "yoy_pct": d["yoy_pct"],
                    "ytd_value": d["ytd_value"],
                    "ytd_yoy_pct": d["ytd_yoy_pct"],
                    "title": art["title"],
                    "url": art["url"],
                })
            else:
                rows.append({
                    "source": "NBS",
                    "item": key,
                    "name": name,
                    "unit": unit,
                    "period": art["period"],
                    "coverage": art["coverage"],
                    "value": None,
                    "note": f"本期新闻稿中未找到 {name} 数据",
                    "url": art["url"],
                })

    if not any(r.get("value") is not None for r in rows):
        html = common.http_get_text(articles[0]["url"])
        return common.handoff_unparsed(
            html=html,
            stem="nbs-elec",
            url=articles[0]["url"],
            reason="国家统计局工业产量稿正则未抽出电子产品数据，请阅读全文。",
        )

    rows.sort(key=lambda r: str(r.get("period", "")), reverse=True)
    meta = {
        "endpoint": LIST,
        "note": (
            "国家统计局规模以上工业月度产量，从新闻稿 HTML 表格提取。"
            "1—2月合并发表（period=YYYY-02，coverage=jan_feb）。"
            "value 为当月产量，ytd_value 为累计。"
            "产量≠销售额，不代表市场消费口径。"
        ),
        "count": len(rows),
    }
    return rows, meta
