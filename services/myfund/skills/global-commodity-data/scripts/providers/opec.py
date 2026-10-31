#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""OPEC：momr=月报附录表；news=官网新闻稿。两条命令不要混。"""

from __future__ import annotations

import datetime as dt
import os
import re
from urllib.parse import urljoin

from . import common

NAME = "opec"
PRESS = "https://www.opec.org/press-releases.html"
ASSET = "https://www.opec.org/assets/assetdb"
MONTHS = (
    "january", "february", "march", "april", "may", "june",
    "july", "august", "september", "october", "november", "december",
)
MONTH_RE = "|".join(MONTHS)
ARTICLE_RE = re.compile(r"https?://www\.opec\.org/pr-detail/[\w.-]+\.html", re.I)
DATE_RE = re.compile(rf"(\d{{1,2}})\s+({MONTH_RE})\s+(\d{{4}})", re.I)


def _abs(href, base=PRESS):
    return urljoin(base, href.replace("&amp;", "&"))


def _iso(text):
    m = DATE_RE.search(text or "")
    if not m:
        return None
    return f"{int(m.group(3)):04d}-{MONTHS.index(m.group(2).lower()) + 1:02d}-{int(m.group(1)):02d}"


def _parse_list(html, query=None, limit=15):
    items = []
    seen = set()
    for block in re.split(r'class="[^"]*pritem"', html)[1:]:
        titles = re.findall(r'<h1 class="text-2xl font-semibold">(.*?)</h1>', block, flags=re.S)
        hrefs = re.findall(r'(?<!&quot;)href="(\./pr-detail/[^"]+)"', block)
        if not titles or not hrefs:
            continue
        url = _abs(hrefs[-1])
        if url in seen:
            continue
        headline = common.strip_tags(titles[-1])
        if query and query.lower() not in headline.lower() and query.lower() not in block.lower():
            continue
        seen.add(url)
        loc = ""
        loc_m = re.search(r'<p class="p-0 m-0 text-sm text-opecgray">.*?\|\s*([^<]+)', block, flags=re.S)
        if loc_m:
            loc = loc_m.group(1).strip()
        items.append({"date": _iso(block), "title": headline, "url": url, "place": loc})
        if len(items) >= limit:
            break
    return items


def _article(url):
    if not ARTICLE_RE.fullmatch(url.strip()):
        raise RuntimeError("只接受 OPEC 新闻稿页，例如 https://www.opec.org/pr-detail/619-12-october-2026.html")
    html = common.chrome_html(url, warm_url=PRESS)
    title = re.search(r"<h1[^>]*>(.*?)</h1>", html, re.S | re.I)
    body = re.search(r"(?is)<article[^>]*>(.*?)</article>", html) or re.search(
        r'(?is)<div[^>]+class="[^"]*(?:content|prose|article)[^"]*"[^>]*>(.*?)</div>', html
    )
    text = common.strip_tags(body.group(1)) if body else ""
    if not text:
        return common.handoff_unparsed(html=html, stem="opec-article", url=url, reason="正文未抽出")
    return (
        [{"date": _iso(html), "title": common.strip_tags(title.group(1)) if title else None, "url": url, "text": text}],
        {"page": url, "count": 1},
    )


def press(query=None, limit=15, url=None):
    if url:
        return _article(url)
    html = common.chrome_html(PRESS)
    items = _parse_list(html, query=query, limit=limit)
    if not items:
        return common.handoff_unparsed(html=html, stem="opec-press", url=PRESS, reason="列表未抽出")
    return items, {"page": PRESS, "count": len(items)}


def _period(month):
    if not month:
        today = dt.date.today()
        return today.year, today.month
    m = re.fullmatch(r"(\d{4})-(\d{1,2})", month.strip())
    if not m:
        raise SystemExit("[错误] --month 格式为 YYYY-MM，例如 2026-10")
    year, mon = int(m.group(1)), int(m.group(2))
    if mon < 1 or mon > 12:
        raise SystemExit("[错误] --month 月份必须 01–12")
    return year, mon


def appendix_url(year, mon):
    return f"{ASSET}/momr-appendix-{MONTHS[mon - 1]}-{year}.xlsx"


def momr(out_dir=None, file_path=None, month=None):
    if file_path:
        rows = common.read_workbook_grids(file_path)
        return rows, {"file": file_path, "mode": "local", "sheets": [r["sheet"] for r in rows]}
    if not out_dir:
        raise SystemExit("[错误] opec momr 必须 --out 或 --file")
    year, mon = _period(month)
    url = appendix_url(year, mon)
    name = f"momr-appendix-{MONTHS[mon - 1]}-{year}.xlsx"
    dest = os.path.join(out_dir, name)
    common.chrome_download(PRESS, url, dest)
    common.assert_xlsx(dest, url)
    rows = common.read_workbook_grids(dest)
    return rows, {
        "url": url,
        "file": dest,
        "period": f"{year}-{mon:02d}",
        "sheets": [r["sheet"] for r in rows],
    }
