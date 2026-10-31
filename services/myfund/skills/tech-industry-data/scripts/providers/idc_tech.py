#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
IDC 官方免费新闻稿：智能手机、PC、服务器/数据中心出货量。
端点：IDC WordPress REST API（press-release post type）。
注意：只爬免费 press-release，不含 IDC Tracker 付费库。
"""

from __future__ import annotations

import re
from html import unescape

from . import common

NAME = "idc-tech"
IDC_WP = "https://www.idc.com/wp-json/wp/v2/press-release"


def _plain(html):
    return common.strip_tags(unescape(html or ""))


def _quarter(blob):
    m = re.search(r"\b([1-4])Q\s*(20\d{2}|\d{2})\b", blob, flags=re.I)
    if m:
        year = m.group(2)
        if len(year) == 2:
            year = "20" + year
        return f"{year}Q{m.group(1)}"
    m = re.search(r"\bQ([1-4])\s*(20\d{2})\b", blob, flags=re.I)
    if m:
        return f"{m.group(2)}Q{m.group(1)}"
    return None


def _total_and_yoy(text):
    total = None
    yoy = None
    tm = re.search(
        r"(?:to|reached?|at|totaled?)\s+([0-9][0-9.,]*)\s+million\s+units?",
        text, flags=re.I,
    )
    if tm:
        total = common.to_float(tm.group(1))
    ym = re.search(
        r"(grew|increased|rose|fell|declined|decreased|shrank|down|up)\s+(?:by\s*)?"
        r"([0-9.]+)\s*%",
        text, flags=re.I,
    )
    if ym:
        yoy = common.to_float(ym.group(2))
        if ym.group(1).lower() in ("fell", "declined", "decreased", "shrank", "down"):
            yoy = -abs(yoy) if yoy is not None else None
    return total, yoy


def _share_table(html):
    vendors = []
    total = None
    yoy = None
    for table in re.findall(r"<table[\s\S]*?</table>", html or "", flags=re.I):
        blob = table.lower()
        if "shipment" not in blob and "revenue" not in blob:
            continue
        for tr in re.findall(r"<tr[\s\S]*?</tr>", table, flags=re.I):
            cells = [
                re.sub(r"\s+", " ", common.strip_tags(unescape(c)).replace("\xa0", " ")).strip()
                for c in re.findall(r"<t[dh][^>]*>([\s\S]*?)</t[dh]>", tr, flags=re.I)
            ]
            cells = [c for c in cells if c]
            if len(cells) < 2:
                continue
            name = re.sub(r"^\d+\.\s*", "", cells[0]).strip()
            low = name.lower()
            if low in ("company", "vendor", "source:") or "top 5" in low:
                continue
            # 过滤掉看起来像金额或数字的"厂商名"
            if re.match(r"^[\$\d.,% ]+$", name):
                continue
            if low == "total" or low == "others":
                if len(cells) >= 2:
                    total = common.to_float(cells[1])
                continue
            ship = common.to_float(cells[1]) if len(cells) > 1 else None
            share = common.to_float(cells[2]) if len(cells) > 2 else None
            if name and ship is not None:
                vendors.append({"vendor": name, "shipments_mn": ship, "share_pct": share})
        if vendors:
            break
    return vendors, total, yoy


_SEGMENT_FILTERS = {
    "smartphone": {
        "title_must": ("smartphone", "mobile phone", "handset"),
        "title_excl": ("india", "korea", "latin america", "southeast asia", "china-based"),
        "global_req": True,
    },
    "pc": {
        "title_must": ("pc market", "pc shipment", "personal computing", "personal computer"),
        "title_excl": ("india", "latin america", "southeast asia"),
        "global_req": True,
    },
    "server": {
        "title_must": ("server", "data center", "enterprise infrastructure"),
        "title_excl": ("india", "latin america"),
        "global_req": False,
    },
    "aiserver": {
        "title_must": (
            "server market", "ai server", "accelerated server",
            "gpu-accelerated server",
        ),
        "title_excl": ("india", "latin america", "storage", "asia/pacific", "asia-pacific"),
        "global_req": False,
    },
    "tablet": {
        "title_must": ("tablet",),
        "title_excl": ("india",),
        "global_req": True,
    },
    "wearable": {
        "title_must": ("wearable", "earwear", "smartwatch"),
        "title_excl": (),
        "global_req": False,
    },
}


def _ai_server_fields(text):
    out = {"market_usd_bn": None, "gpu_server_usd_bn": None,
           "gpu_share_pct": None, "yoy_pct": None, "unit_mn": None}
    m = re.search(
        r"(?:vendor revenue|server market|revenue)[^.]*?\$([0-9][0-9.,]*)\s*billion",
        text, flags=re.I,
    )
    if m:
        out["market_usd_bn"] = common.to_float(m.group(1))
    m = re.search(
        r"GPU-accelerated servers[^.]*?\$([0-9][0-9.,]*)\s*billion",
        text, flags=re.I,
    )
    if m:
        out["gpu_server_usd_bn"] = common.to_float(m.group(1))
    m = re.search(
        r"(?:made up|representing|accounted for)\s+(?:nearly\s+)?([0-9.]+)\s*%"
        r"[^.]*?(?:revenue|total)",
        text, flags=re.I,
    )
    if m:
        out["gpu_share_pct"] = common.to_float(m.group(1))
    m = re.search(
        r"(?:year-over-year|YoY)[^.]*?([0-9.]+)\s*%|"
        r"([0-9.]+)\s*%\s+year-over-year",
        text, flags=re.I,
    )
    if m:
        out["yoy_pct"] = common.to_float(m.group(1) or m.group(2))
    m = re.search(r"shipments[^.]*?([0-9.]+)\s*%", text, flags=re.I)
    if m and out["unit_mn"] is None:
        pass
    return out


def _is_match(segment, title, slug):
    blob = f"{title} {slug}".lower().replace("\xa0", " ")
    cfg = _SEGMENT_FILTERS.get(segment, _SEGMENT_FILTERS["smartphone"])
    if any(x in blob for x in cfg["title_excl"]):
        return False
    if not any(k in blob for k in cfg["title_must"]):
        return False
    if cfg["global_req"] and not ("global" in blob or "worldwide" in blob):
        return False
    if segment == "aiserver" and "server" not in blob:
        return False
    return True


_CN_SEARCH = {
    "aiserver": ("中国加速服务器", "AI服务器"),
    "smartphone": ("中国智能手机",),
    "pc": ("中国PC",),
    "server": ("中国服务器",),
}
_CN_MUST = {
    "aiserver": ("加速", "ai服务器", "智算"),
    "smartphone": ("手机",),
    "pc": ("pc", "个人电脑"),
    "server": ("服务器",),
}


def _cn_number(text):
    usd = None
    units = None
    yoy = None
    m = re.search(r"([0-9][0-9,.]*)\s*亿美元", text)
    window = text
    if m:
        usd = common.to_float(m.group(1))
        window = text[m.start():m.start() + 180]
    m = re.search(r"(?:出货量|销量)\s*([0-9][0-9,.]*)\s*万", text)
    if m:
        units = common.to_float(m.group(1))
        if usd is None:
            window = text[m.start():m.start() + 180]
    m = re.search(r"同比(?:增长|下降)\s*([0-9.]+)\s*%|同比[^%，。]{0,16}?(增长|下降)\s*([0-9.]+)\s*%", window)
    if m:
        word = "下降" if (m.group(0).find("下降") >= 0) else "增长"
        yoy = common.to_float(m.group(1) or m.group(3))
        if word == "下降" and yoy is not None:
            yoy = -abs(yoy)
    return usd, units, yoy


def _cn_shipments(segment, limit):
    if segment not in _CN_SEARCH:
        raise SystemExit("[错误] idc --site cn 为 aiserver|smartphone|pc|server")
    posts = []
    seen_id = set()
    for query in _CN_SEARCH[segment]:
        batch = common.http_get_json(
            IDC_WP,
            params={
                "search": query,
                "per_page": 20,
                "orderby": "date",
                "order": "desc",
                "_fields": "id,date,slug,link,title",
            },
        )
        if not isinstance(batch, list):
            raise RuntimeError("IDC WordPress REST 未返回 press-release 列表")
        for p in batch:
            if p.get("id") not in seen_id:
                seen_id.add(p.get("id"))
                posts.append(p)
    picked = []
    for p in posts:
        title = unescape((p.get("title") or {}).get("rendered") or "")
        low = title.lower()
        if not re.search(r"[\u4e00-\u9fff]", title):
            continue
        if any(x in title for x in ("印度", "欧洲", "日本", "韩国")) and "中国" not in title:
            continue
        if segment == "server" and "加速" in title:
            continue
        if not any(k in low for k in _CN_MUST[segment]):
            continue
        picked.append(p)
        if len(picked) >= int(limit):
            break
    if not picked:
        listing = "\n".join(
            unescape((p.get("title") or {}).get("rendered") or "") for p in posts[:30]
        )
        return common.handoff_unparsed(
            text=listing,
            stem=f"idc-cn-{segment}",
            url=IDC_WP,
            reason=f"IDC 免费稿搜索未命中中国 {segment}，请阅读列表标题。",
        )
    rows = []
    for p in picked:
        detail = common.http_get_json(f"{IDC_WP}/{p['id']}")
        title = unescape((detail.get("title") or {}).get("rendered") or "")
        text = _plain((detail.get("content") or {}).get("rendered") or "")
        usd, units, yoy = _cn_number(text)
        rows.append({
            "source": "IDC",
            "site": "cn",
            "segment": segment,
            "quarter": _quarter(title + " " + text),
            "published": (detail.get("date") or "")[:10] or None,
            "market_usd_bn": usd,
            "shipments_10k": units,
            "yoy_pct": yoy,
            "title": re.sub(r"\s+", " ", title).strip(),
            "url": detail.get("link") or p.get("link"),
        })
    return rows, {
        "endpoint": IDC_WP,
        "site": "cn",
        "segment": segment,
        "note": "IDC 免费新闻稿里的中国市场数字，只引用当篇稿件，不拼成序列，不与全球稿拼接。",
        "count": len(rows),
    }


def shipments(segment="smartphone", limit=4, site="global"):
    """拉取 IDC 指定细分市场的季度出货新闻稿。
    segment: smartphone | pc | server | tablet | wearable
    """
    segment = segment.strip().lower()
    site = (site or "global").strip().lower()
    if site == "cn":
        return _cn_shipments(segment, limit)
    if segment not in _SEGMENT_FILTERS:
        raise SystemExit(
            f"[错误] idc 为 {'|'.join(_SEGMENT_FILTERS.keys())}"
        )
    posts = common.http_get_json(
        IDC_WP,
        params={"per_page": 50, "orderby": "date", "order": "desc",
                "_fields": "id,date,slug,link,title"},
    )
    if not isinstance(posts, list):
        raise RuntimeError("IDC WordPress REST 未返回 press-release 列表")

    picked = []
    for p in posts:
        title = unescape((p.get("title") or {}).get("rendered") or "")
        slug = p.get("slug") or ""
        if _is_match(segment, title, slug):
            picked.append(p)
        if len(picked) >= int(limit):
            break
    if not picked:
        listing = "\n".join(
            unescape((p.get("title") or {}).get("rendered") or "") + "\t" + (p.get("link") or "")
            for p in posts[:50]
        )
        return common.handoff_unparsed(
            text=listing,
            stem=f"idc-{segment}-list",
            url=IDC_WP,
            reason=f"IDC 近页无全球 {segment} 出货新闻稿，请阅读列表标题全文判断。",
        )

    rows = []
    for p in picked:
        detail = common.http_get_json(f"{IDC_WP}/{p['id']}")
        title = unescape((detail.get("title") or {}).get("rendered") or "")
        html = (detail.get("content") or {}).get("rendered") or ""
        text = _plain(html)
        total, yoy = _total_and_yoy(text)
        vendors, table_total, table_yoy = _share_table(html)
        if table_total is not None:
            total = table_total
        if table_yoy is not None:
            yoy = table_yoy
        q = _quarter(title + " " + text)
        extra = {}
        if segment == "aiserver":
            extra = _ai_server_fields(text)
            if extra.get("market_usd_bn") is not None:
                total = extra["market_usd_bn"]
        base = {
            "source": "IDC",
            "segment": segment,
            "quarter": q,
            "published": (detail.get("date") or p.get("date") or "")[:10] or None,
            "title": re.sub(r"\s+", " ", title).strip(),
            "url": detail.get("link") or p.get("link"),
            "market_mn": total if segment != "aiserver" else extra.get("unit_mn"),
            "market_usd_bn": extra.get("market_usd_bn") if segment == "aiserver" else None,
            "gpu_server_usd_bn": extra.get("gpu_server_usd_bn") if segment == "aiserver" else None,
            "gpu_share_of_revenue_pct": extra.get("gpu_share_pct") if segment == "aiserver" else None,
            "yoy_pct": extra.get("yoy_pct") if segment == "aiserver" and extra.get("yoy_pct") is not None else yoy,
        }
        if not vendors:
            rows.append({**base, "vendor": None, "shipments_mn": total, "share_pct": None})
        else:
            for v in vendors:
                rows.append({**base, "vendor": v["vendor"],
                             "shipments_mn": v["shipments_mn"], "share_pct": v["share_pct"]})

    meta = {
        "endpoint": IDC_WP,
        "segment": segment,
        "note": (
            "IDC 官方免费 press-release。"
            "smartphone/pc/server 出货单位百万台；aiserver 优先抽 AI 基础设施/加速服务器金额（十亿美元）。"
            "数字为 preliminary，不是 Tracker 终值。"
        ),
        "count": len(rows),
    }
    return rows, meta
