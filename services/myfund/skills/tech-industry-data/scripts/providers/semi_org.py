#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""SEMI 硅片季度出货（MSI）与设备 billings 新闻稿。"""

from __future__ import annotations

import re

from . import common

NAME = "semi"
WAFER_PAGE = "https://www.semi.org/en/products-services/market-data/materials/si-shipment-statistics"


def wafer():
    html = common.http_get_text(WAFER_PAGE)
    table_m = re.search(r"<table[^>]*>(.*?)</table>", html, flags=re.I | re.S)
    if not table_m:
        return common.handoff_unparsed(
            html=html,
            stem="semi-wafer",
            url=WAFER_PAGE,
            reason="SEMI 硅片页无表格，请阅读全文。",
        )
    rows = []
    for tr in re.findall(r"<tr[^>]*>(.*?)</tr>", table_m.group(1), flags=re.I | re.S):
        cells = re.findall(r"<t[hd][^>]*>(.*?)</t[hd]>", tr, flags=re.I | re.S)
        cells = [common.strip_tags(c).replace("\xa0", " ").strip() for c in cells]
        if not cells:
            continue
        year_m = re.search(r"(20\d{2})", cells[0])
        if not year_m:
            continue
        year = int(year_m.group(1))
        for cell in cells[1:]:
            qm = re.search(r"Q([1-4])\s+([\d,]+)", cell)
            if not qm:
                continue
            rows.append(
                {
                    "period": f"{year}Q{qm.group(1)}",
                    "msi": common.to_float(qm.group(2)),
                    "unit": "million square inches",
                    "scope": "semiconductor wafers, exclude solar",
                }
            )
    if not rows:
        return common.handoff_unparsed(
            html=html,
            stem="semi-wafer",
            url=WAFER_PAGE,
            reason="SEMI 硅片表格未解析出季度数据，请阅读全文。",
        )
    rows.sort(key=lambda r: r["period"], reverse=True)
    return rows, {"page": WAFER_PAGE, "count": len(rows)}


def _quarter(blob):
    m = re.search(r"Q([1-4])\s*(20\d{2})", blob)
    if m:
        return f"{m.group(2)}Q{m.group(1)}"
    m = re.search(r"(20\d{2})\s*Q([1-4])", blob)
    if m:
        return f"{m.group(1)}Q{m.group(2)}"
    return None


def billings(limit=8):
    page = "https://www.semi.org/en/news-media-press/newsroom"
    html = common.http_get_text(page)
    items = []
    seen = set()
    for href in re.findall(r'href\s*=\s*"(/en/semi-press-release/[^"]*billings[^"]*)"', html, flags=re.I):
        url = "https://www.semi.org" + href.split("?")[0]
        if url in seen:
            continue
        seen.add(url)
        items.append(url)
    if not items:
        return common.handoff_unparsed(
            html=html,
            stem="semi-billings-list",
            url=page,
            reason="SEMI newsroom 正则未抽出设备 billings 稿链接，请阅读列表全文。",
        )
    rows = []
    last_html, last_url = "", page
    for url in items[: int(limit)]:
        art = common.http_get_text(url)
        last_html, last_url = art, url
        text = common.strip_tags(art)
        title_m = re.search(r"<h1[^>]*>(.*?)</h1>", art, flags=re.I | re.S)
        title = common.strip_tags(title_m.group(1)) if title_m else url.rsplit("/", 1)[-1]
        usd_bn = None
        m = re.search(r"\$([0-9.]+)\s+billion", text)
        if m:
            usd_bn = common.to_float(m.group(1))
        yoy = None
        ym = re.search(r"([0-9.]+)%\s+year[- ]over[- ]year", text, flags=re.I)
        if ym:
            yoy = common.to_float(ym.group(1))
        rows.append(
            {
                "period": _quarter(title + " " + text),
                "usd_bn": usd_bn,
                "yoy_pct": yoy,
                "title": title,
                "url": url,
            }
        )
    if not any(r.get("usd_bn") is not None for r in rows):
        return common.handoff_unparsed(
            html=last_html or html,
            stem="semi-billings",
            url=last_url,
            reason="SEMI 设备 billings 稿正则未抽出销售额，请阅读全文。",
        )
    return rows, {"page": page, "count": len(rows)}


SITEMAP = "https://www.semi.org/sitemap.xml"


def _forecast_urls(limit):
    index = common.http_get_text(SITEMAP)
    pages = re.findall(r"<loc>(https://www\.semi\.org/sitemap\.xml\?page=\d+)</loc>", index)
    if not pages:
        pages = [SITEMAP]
    found = []
    seen = set()
    for page in pages:
        xml = common.http_get_text(page)
        for block in re.findall(r"<url>(.*?)</url>", xml, flags=re.S):
            loc_m = re.search(r"<loc>([^<]+)</loc>", block)
            if not loc_m:
                continue
            loc = loc_m.group(1)
            if "/en/semi-press-release/" not in loc:
                continue
            low = loc.lower()
            if "forecast" not in low or "equipment" not in low or "sales" not in low:
                continue
            if "world-fab" in low or "300mm" in low or "/zh/" in low:
                continue
            url = loc.split("?")[0]
            if url in seen:
                continue
            seen.add(url)
            last_m = re.search(r"<lastmod>([^<]+)</lastmod>", block)
            found.append((last_m.group(1) if last_m else "", url))
    found.sort(reverse=True)
    return [u for _, u in found[: int(limit)]]


def _forecast_edition(title, text):
    blob = title or ""
    if re.search(r"mid[- ]year", blob, flags=re.I):
        return "mid_year"
    if re.search(r"year[- ]end", blob, flags=re.I):
        return "year_end"
    if re.search(r"mid[- ]year", text, flags=re.I):
        return "mid_year"
    if re.search(r"year[- ]end", text, flags=re.I):
        return "year_end"
    return None


def forecast(limit=4):
    rows = []
    last_html, last_url = "", SITEMAP
    for url in _forecast_urls(limit):
        art = common.http_get_text(url)
        last_html, last_url = art, url
        title_m = re.search(r"<h1[^>]*>(.*?)</h1>", art, flags=re.I | re.S)
        title = common.strip_tags(title_m.group(1)) if title_m else url.rsplit("/", 1)[-1]
        text = common.strip_tags(art)
        edition = _forecast_edition(title, text)
        seen = set()
        for m in re.finditer(
            r"\$([0-9.]+)\s+billion in (20\d{2})(?:, increasing ([0-9.]+)%\s+year[- ]on[- ]year)?",
            text,
            flags=re.I,
        ):
            key = ("total", m.group(2))
            if key in seen:
                continue
            seen.add(key)
            rows.append(
                {
                    "year": m.group(2),
                    "item": "total_equipment",
                    "usd_bn": common.to_float(m.group(1)),
                    "yoy_pct": common.to_float(m.group(3)) if m.group(3) else None,
                    "edition": edition,
                    "title": title,
                    "url": url,
                }
            )
        wm = re.search(
            r"Wafer Fab Equipment \(WFE\).*?\$([0-9.]+)\s+billion in (20\d{2})",
            text,
            flags=re.I | re.S,
        )
        if wm:
            rows.append(
                {
                    "year": wm.group(2),
                    "item": "wfe",
                    "usd_bn": common.to_float(wm.group(1)),
                    "yoy_pct": None,
                    "edition": edition,
                    "title": title,
                    "url": url,
                }
            )
        yoy_wfe = re.search(r"projected to increase ([0-9.]+)% to \$([0-9.]+)\s+billion in (20\d{2})", text, flags=re.I)
        if yoy_wfe and wm and yoy_wfe.group(2) == wm.group(1):
            for r in rows:
                if r["url"] == url and r["item"] == "wfe":
                    r["yoy_pct"] = common.to_float(yoy_wfe.group(1))
    if not rows:
        return common.handoff_unparsed(
            html=last_html or common.http_get_text(SITEMAP),
            stem="semi-forecast",
            url=last_url,
            reason="SEMI 设备预测稿正则未抽出销售额，请阅读全文。",
        )
    return rows, {
        "page": SITEMAP,
        "note": "Mid-Year/Year-End OEM 预测，不是 semi billings 季度实际，也不是 World Fab Forecast",
        "count": len(rows),
    }
