#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""海关总署英文统计快讯：集成电路、手机、自动数据处理设备进出口。中文站脚本访问被拦，用同一张重点商品表。"""

from __future__ import annotations

import re
from html import unescape

from . import common


MONTHS = {
    "jan": "01",
    "january": "01",
    "feb": "02",
    "february": "02",
    "mar": "03",
    "march": "03",
    "apr": "04",
    "april": "04",
    "may": "05",
    "jun": "06",
    "june": "06",
    "jul": "07",
    "july": "07",
    "aug": "08",
    "august": "08",
    "sep": "09",
    "sept": "09",
    "september": "09",
    "oct": "10",
    "october": "10",
    "nov": "11",
    "november": "11",
    "dec": "12",
    "december": "12",
}
CUSTOMS_LIST = "http://english.customs.gov.cn/Statistics/Statistics"
# 表头之后 8 列：当月数量、当月金额、累计数量、累计金额、上年累计数量、上年累计金额、数量同比、金额同比
_NUM = r"(-?[0-9][0-9,.]*|-)"
ITEMS = {
    "ic": {
        "name": "集成电路",
        "qty_unit": "亿个",
        "pattern": re.compile(
            r"[Ii]ntegrated\s+circuits\s+100 Million PCS\s+"
            + r"\s+".join([_NUM] * 8)
        ),
    },
    "phone": {
        "name": "手机",
        "qty_unit": "万台",
        "pattern": re.compile(
            r"Mobile phones\s+10,000 Sets\s+"
            + r"\s+".join([_NUM] * 8)
        ),
    },
    "adp": {
        "name": "自动数据处理设备及其零部件",
        "qty_unit": None,
        "pattern": re.compile(
            r"Automatic data processing machines and parts thereof\s+-\s+"
            + r"\s+".join([_NUM] * 8)
        ),
    },
}
CUSTOMS_ITEM_RE = re.compile(
    r'href="(https?://english\.customs\.gov\.cn/Statics/[^"]+)"[^>]*>([^<]{20,200})',
    flags=re.I,
)


def _customs_period(title):
    m = re.search(
        r"Major\s+(Exports|Imports)\s+by Quantity and Value,\s*([A-Za-z]+)\s+(\d{4})\s*\(in USD\)",
        title,
        flags=re.I,
    )
    if not m:
        return None, None
    mon = MONTHS.get(m.group(2).lower())
    if not mon:
        return None, None
    return f"{m.group(3)}-{mon}", m.group(1).lower()


def _customs_list(limit, flow):
    want = max(int(limit) * 2, 4)
    found = []
    seen = set()
    for page in range(1, 40):
        html = common.http_get_text(f"{CUSTOMS_LIST}?page={page}")
        batch = CUSTOMS_ITEM_RE.findall(html)
        if not batch:
            break
        for href, title in batch:
            title = unescape(common.strip_tags(title)).replace("\xa0", " ")
            title = re.sub(r"\s+", " ", title)
            if "(in USD)" not in title or "Major" not in title:
                continue
            period, kind = _customs_period(title)
            if not period:
                continue
            if flow != "all" and kind != flow:
                continue
            if href in seen:
                continue
            seen.add(href)
            found.append({"url": href, "title": title, "period": period, "flow": kind})
        months = {r["period"] for r in found}
        if len(months) >= int(limit):
            break
    return found


def _num(token):
    if token is None or token == "-":
        return None
    return common.to_float(token)


def _parse_item(html, item):
    spec = ITEMS[item]
    text = common.strip_tags(html).replace("\xa0", " ")
    text = re.sub(r"\s+", " ", text)
    m = spec["pattern"].search(text)
    if not m:
        return None
    month_val = _num(m.group(2))
    ytd_val = _num(m.group(4))
    return {
        "month_qty": _num(m.group(1)),
        "month_value_usd_mn": month_val,
        "month_value_usd_100mn": None if month_val is None else round(month_val / 100.0, 4),
        "ytd_qty": _num(m.group(3)),
        "ytd_value_usd_mn": ytd_val,
        "ytd_value_usd_100mn": None if ytd_val is None else round(ytd_val / 100.0, 4),
        "ytd_yoy_qty_pct": _num(m.group(7)),
        "ytd_yoy_value_pct": _num(m.group(8)),
        "qty_unit": spec["qty_unit"],
    }


def trade(flow="all", item="ic", limit=12):
    flow = (flow or "all").strip().lower()
    item = (item or "ic").strip().lower()
    if flow not in ("all", "exports", "imports"):
        raise SystemExit("[错误] cn customs --flow 为 all|exports|imports")
    if item == "all":
        keys = list(ITEMS)
    elif item in ITEMS:
        keys = [item]
    else:
        raise SystemExit("[错误] cn customs --item 为 ic|phone|adp|all")
    pages = _customs_list(limit, flow)
    rows = []
    for a in pages:
        html = common.http_get_text(a["url"])
        for key in keys:
            parsed = _parse_item(html, key)
            if not parsed:
                continue
            rows.append(
                {
                    "period": a["period"],
                    "flow": "exports" if a["flow"] == "exports" else "imports",
                    "item": key,
                    "name": ITEMS[key]["name"],
                    "value_unit": "百万美元；*_usd_100mn 为亿美元",
                    "title": a["title"],
                    "url": a["url"],
                    **parsed,
                }
            )
    if not rows:
        html = ""
        url = CUSTOMS_LIST
        if pages:
            html = common.http_get_text(pages[0]["url"])
            url = pages[0]["url"]
        else:
            html = common.http_get_text(CUSTOMS_LIST)
        return common.handoff_unparsed(
            html=html or None,
            stem="china-trade",
            url=url,
            reason="海关重点商品表未抽出集成电路/手机/自动数据处理设备，请阅读全文。",
        )
    rows.sort(key=lambda r: (str(r["period"]), r["flow"]), reverse=True)
    keep = []
    months = []
    for r in rows:
        if r["period"] not in months:
            if len(months) >= int(limit):
                continue
            months.append(r["period"])
        if r["period"] in months:
            keep.append(r)
    return keep, {
        "page": CUSTOMS_LIST,
        "note": (
            "海关总署英文统计快讯《重点商品量值表》，金额单位百万美元。"
            "中文站脚本访问被拦，这张表就是快讯原文。"
            "集成电路数量单位亿个，手机万台；自动数据处理设备无数量。"
            "不含半导体设备（HS 8486），快讯重点商品表里没有这一行。"
            "与 NBS 人民币产量不可直接比较。"
        ),
        "count": len(keep),
    }
