#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
国家数据局官网「媒体声音」稿：词元（Token）调用、智算规模（PFLOPS/EFLOPS）。
列表页：https://www.nda.gov.cn/sjj/swdt/mtsy/
只解析 nda.gov.cn 正文，不换新华社/人民日报独立站。
"""

from __future__ import annotations

import re
from html import unescape
from urllib.parse import urljoin

from . import common

NAME = "NDA"
LIST_CANDIDATES = tuple(
    f"https://www.nda.gov.cn/sjj/swdt/{chan}/list/index_pc_{i}.html"
    for chan, n in (("mtsy", 15), ("xwfb", 4), ("sjdt", 4))
    for i in range(1, n + 1)
)

TOKEN_KEYS = ("词元", "Token", "token", "万亿次", "日均词元")
FLOPS_KEYS = ("智算", "智能算力", "EFLOPS", "PFLOPS", "算力规模", "浮点运算", "纳入监测", "算力高地")


def _load_list():
    links = []
    used = []
    last = None
    for url in LIST_CANDIDATES:
        try:
            html = common.http_get_text(url)
        except Exception as e:
            last = e
            continue
        used.append(url)
        for href in re.findall(
            r'href="([^"]*sjj/swdt/(?:mtsy|xwfb|sjdt)/[^"]+_pc\.html)"',
            html, flags=re.I,
        ):
            if "/list/" in href:
                continue
            full = urljoin("https://www.nda.gov.cn", href)
            pos = html.find(href)
            nearby = common.strip_tags(html[max(0, pos - 80): pos + 220])
            links.append((full, nearby))
    seen, out = set(), []
    for u, title in links:
        if u in seen:
            continue
        seen.add(u)
        out.append((u, title))
    if not out:
        return [], used[0] if used else LIST_CANDIDATES[0]
    return out, used[0] if used else LIST_CANDIDATES[0]


def _asof(text):
    m = re.search(
        r"(截至(?:今年)?(\d{1,2})月底|截至(\d{4})年(\d{1,2})月|"
        r"(\d{4})年初|(\d{4})年底|今年(\d{1,2})月)",
        text,
    )
    return m.group(0) if m else None


def _extract_token(text, title, url, published):
    rows = []
    # 日均 140万亿 / 30万亿 / 1000亿
    for m in re.finditer(
        r"日均(?:词元|Token)(?:（Token）)?(?:的)?(?:调用量|消耗量)"
        r"[^。]{0,40}?(突破|超过|升至|达到|为|已达)?"
        r"\s*([0-9.]+)\s*(万亿|千亿|亿)",
        text,
    ):
        n = common.to_float(m.group(2))
        unit = m.group(3)
        if unit == "万亿":
            daily = n
        elif unit == "千亿":
            daily = n / 10.0
        else:
            daily = n / 10000.0
        rows.append({
            "metric": "daily_token_trillion",
            "as_of": _asof(m.group(0) + text[m.start(): m.start() + 40]),
            "value": daily,
            "unit": "万亿次/日",
            "snippet": m.group(0),
        })
    for m in re.finditer(
        r"(?:全年(?:词元|Token)(?:调用量|消耗量)|词元累计调用量|"
        r"(?:20\d{2})年我国词元调用量)"
        r"[^。]{0,36}?(?:约|达到|达)?\s*([0-9][0-9.]*)\s*万亿",
        text,
    ):
        rows.append({
            "metric": "annual_token_trillion",
            "as_of": _asof(text[max(0, m.start() - 30): m.end() + 10]),
            "value": common.to_float(m.group(1)),
            "unit": "万亿次/年",
            "snippet": m.group(0),
        })
    return [_pack(r, title, url, published, "token") for r in rows]


def _extract_flops(text, title, url, published):
    rows = []
    # 245万PFLOPS / 159万PFLOPS / 1882 EFLOPS / 788EFLOPS
    for m in re.finditer(
        r"(?:全国)?(?:智能算力|智算)(?:总)?规模"
        r"[^。]{0,40}?(?:达到|达|为|超过)?\s*([0-9.]+)\s*"
        r"(万\s*PFLOPS|万PFLOPS|EFLOPS|PFLOPS)",
        text, flags=re.I,
    ):
        n = common.to_float(m.group(1))
        unit = re.sub(r"\s+", "", m.group(2))
        if unit.startswith("万"):
            eflops = n * 10.0
        elif unit.upper().startswith("E"):
            eflops = n
        else:
            eflops = n / 1000.0
        rows.append({
            "metric": "china_ai_compute_eflops",
            "as_of": _asof(text[max(0, m.start() - 24): m.end() + 8]),
            "value": round(eflops, 3) if eflops is not None else None,
            "unit": "EFLOPS",
            "raw": f"{n}{unit}",
            "snippet": m.group(0),
        })
    for m in re.finditer(
        r"(?:纳入监测[^。]{0,36}?([0-9.]+)\s*(万\s*PFLOPS|万PFLOPS|EFLOPS)|"
        r"([0-9.]+)\s*(万\s*PFLOPS|万PFLOPS|EFLOPS)[^。]{0,24}?纳入监测)",
        text, flags=re.I,
    ):
        n = common.to_float(m.group(1) or m.group(3))
        unit = re.sub(r"\s+", "", m.group(2) or m.group(4))
        eflops = n * 10.0 if unit.startswith("万") else n
        rows.append({
            "metric": "monitored_ai_compute_eflops",
            "as_of": _asof(text[max(0, m.start() - 24): m.end() + 8]),
            "value": round(eflops, 3),
            "unit": "EFLOPS",
            "raw": f"{n}{unit}",
            "snippet": m.group(0),
        })
    return [_pack(r, title, url, published, "eflops") for r in rows]


def _pack(r, title, url, published, segment):
    return {
        "source": "国家数据局（nda.gov.cn 媒体声音）",
        "segment": segment,
        "published": published,
        "title": title,
        "url": url,
        **r,
    }


def _published(text, url):
    m = re.search(r"(20\d{2})\.(\d{2})\.(\d{2})", text)
    if m:
        return f"{m.group(1)}-{m.group(2)}-{m.group(3)}"
    m = re.search(r"/sjj/swdt/mtsy/\d{4}/(20\d{2})(\d{2})(\d{2})", url)
    if m:
        return f"{m.group(1)}-{m.group(2)}-{m.group(3)}"
    return None


def reports(segment="token", limit=8):
    segment = (segment or "token").lower()
    if segment not in ("token", "eflops", "all"):
        raise SystemExit("[错误] nda 子命令为 token | eflops")

    urls, list_url = _load_list()
    if not urls:
        html = common.http_get_text(list_url)
        return common.handoff_unparsed(
            html=html,
            stem="nda-list",
            url=list_url,
            reason="国家数据局列表正则未抽出文章，请阅读列表全文。",
        )
    keys = TOKEN_KEYS if segment == "token" else FLOPS_KEYS
    if segment == "all":
        keys = TOKEN_KEYS + FLOPS_KEYS

    rows = []
    scanned = 0
    for url, list_title in urls:
        if len(rows) >= int(limit) * 3:
            break
        hint = list_title or ""
        if hint and not any(k.lower() in hint.lower() for k in keys):
            continue
        if not hint:
            continue
        try:
            html = common.http_get_text(url)
        except Exception:
            continue
        scanned += 1
        title_m = re.search(r"<h1[^>]*>(.*?)</h1>", html, flags=re.I | re.S)
        title = common.strip_tags(unescape(title_m.group(1))).strip() if title_m else url
        text = common.strip_tags(html)
        blob = title + text
        if not any(k in blob for k in keys):
            continue
        published = _published(text, url)
        if segment in ("token", "all"):
            rows.extend(_extract_token(text, title, url, published))
        if segment in ("eflops", "all"):
            rows.extend(_extract_flops(text, title, url, published))

    # 同 metric+value 去重，保留最先（列表新→旧）
    seen, uniq = set(), []
    for r in rows:
        k = (r.get("metric"), r.get("value"), r.get("as_of"))
        if k in seen:
            continue
        seen.add(k)
        uniq.append(r)
        if len(uniq) >= int(limit):
            break

    if not uniq:
        html = common.http_get_text(urls[0][0]) if urls else common.http_get_text(list_url)
        return common.handoff_unparsed(
            html=html,
            stem=f"nda-{segment}",
            url=urls[0][0] if urls else list_url,
            reason=f"国家数据局近页无{segment}数字（扫描 {scanned} 篇），请阅读全文。",
        )
    meta = {
        "endpoint": list_url,
        "segment": segment,
        "note": (
            "国家数据局官网转载的发布会/调查报告数字。"
            "日均词元单位统一为万亿次/日；智算统一为 EFLOPS（万PFLOPS×10）。"
            "同一数字可能在多篇媒体稿重复，已按 metric+value+时点去重。"
        ),
        "count": len(uniq),
        "scanned": scanned,
    }
    return uniq, meta
