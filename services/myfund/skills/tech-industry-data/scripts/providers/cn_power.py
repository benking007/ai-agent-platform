#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""中电联全国电力消费系列指数（CNECI）中的信息传输、软件和信息技术服务业。

这是 2020=100 的用电指数和同比，不是用电量（TWh）。
"""

from __future__ import annotations

import re
from html import unescape

from . import common

NAME = "CEC-CNECI"
LIST_URL = "https://www.chinapower.org.cn/search?keyword=CNECI"
TITLE_RE = re.compile(r"(20\d{2})年(\d{1,2})月全国电力消费系列指数")
INDEX_RE = re.compile(
    r"信息传输、软件和信息技术服务业用电指数为\s*([0-9.]+)，"
    r"比2020年基期增长了\s*([0-9.]+)%，年均增长\s*([0-9.]+)%，同比(?:增长|下降)\s*([0-9.]+)%"
)


def monthly(limit=6):
    html = common.http_get_text(LIST_URL)
    found = []
    seen = set()
    for href, title in re.findall(r'href="([^"]+)"[^>]*>([^<]{8,80})', html):
        title = unescape(common.strip_tags(title)).strip()
        m = TITLE_RE.search(title)
        if not m:
            continue
        period = f"{m.group(1)}-{int(m.group(2)):02d}"
        if period in seen:
            continue
        seen.add(period)
        url = href if href.startswith("http") else "https://www.chinapower.org.cn" + href
        found.append({"period": period, "title": title, "url": url})
    found.sort(key=lambda r: r["period"], reverse=True)
    found = found[: int(limit)]
    if not found:
        return common.handoff_unparsed(
            html=html,
            stem="cneci-list",
            url=LIST_URL,
            reason="中电联 CNECI 列表未抽出月度稿，请阅读全文。",
        )
    rows = []
    for art in found:
        page = common.http_get_text(art["url"])
        text = common.strip_tags(page)
        m = INDEX_RE.search(text)
        if not m:
            return common.handoff_unparsed(
                html=page,
                stem="cneci",
                url=art["url"],
                reason="CNECI 稿未抽出信息传输业用电指数，请阅读全文。",
            )
        yoy = common.to_float(m.group(4))
        if "同比下降" in text[m.start(): m.end()]:
            yoy = -abs(yoy) if yoy is not None else None
        rows.append({
            "source": NAME,
            "period": art["period"],
            "it_power_index": common.to_float(m.group(1)),
            "vs_2020_pct": common.to_float(m.group(2)),
            "cagr_pct": common.to_float(m.group(3)),
            "yoy_pct": yoy,
            "base": "2020=100",
            "title": art["title"],
            "url": art["url"],
        })
    return rows, {
        "endpoint": LIST_URL,
        "note": (
            "中国电力企业联合会 CNECI，信息传输、软件和信息技术服务业用电指数，2020=100。"
            "不是用电量，不能与 IEA/LBNL 的 TWh 相加或换算。"
            "行业用电含数据中心、5G，不是数据中心专用电量。"
        ),
        "count": len(rows),
    }
