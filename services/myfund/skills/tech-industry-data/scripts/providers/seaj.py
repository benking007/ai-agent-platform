#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""SEAJ 日本制半导体设备销售额（3MMA，日元）历史 Excel。"""

from __future__ import annotations

import io
import re

from . import common

NAME = "seaj"
PAGE = "https://www.seaj.or.jp/statistics/"


def _hist_xls_url(html=None):
    html = html if html is not None else common.http_get_text(PAGE)
    # 历史回号 xls：销售额三ヶ月移动平均，链接文件名是数字 id
    scored = []
    for block in re.findall(r"<tr[^>]*>.*?</tr>", html, flags=re.I | re.S):
        if ".xls" not in block.lower():
            continue
        if re.search(r"FPD", block) and not re.search(r"半導体|Semiconductor", block, re.I):
            continue
        href = re.search(r'href="([^"]+\.xls)"', block, flags=re.I)
        if not href:
            continue
        h = href.group(1)
        if "sample" in h.lower() or "FPD" in h:
            continue
        score = 0
        if re.search(r"バック|Back Number|3mma|3ヶ月", block, re.I):
            score += 5
        if re.search(r"半導体|Semiconductor", block, re.I):
            score += 3
        if "FPD" in block:
            score -= 10
        scored.append((score, h))
    if not scored:
        return None
    scored.sort(key=lambda x: x[0], reverse=True)
    h = scored[0][1]
    if h.startswith("http"):
        return h
    if h.startswith("/"):
        return "https://www.seaj.or.jp" + h
    return "https://www.seaj.or.jp/statistics/" + h


def billings(limit=24):
    html = common.http_get_text(PAGE)
    url = _hist_xls_url(html)
    if not url:
        return common.handoff_unparsed(
            html=html,
            stem="seaj-list",
            url=PAGE,
            reason="SEAJ 统计页正则未找到半导体设备历史 xls，请阅读页面全文。",
        )
    raw, _, final = common.http_get_bytes(url, headers={"Referer": PAGE}, timeout=90)
    import pandas as pd

    bio = io.BytesIO(raw)
    try:
        df = pd.read_excel(bio, header=None, engine="xlrd")
    except ImportError as e:
        raise SystemExit("[错误] SEAJ 历史文件是 .xls，需要 xlrd：pip install xlrd") from e
    except Exception:
        bio.seek(0)
        try:
            df = pd.read_excel(bio, header=None, engine="openpyxl")
        except ImportError as e:
            raise SystemExit("[错误] SEAJ 需要 pandas/openpyxl/xlrd：pip install pandas openpyxl xlrd") from e
    rows = []
    year = None
    for i in range(len(df)):
        c0 = df.iloc[i, 0]
        c1 = df.iloc[i, 1]
        if pd.notna(c0):
            ym = re.search(r"(20\d{2}|19\d{2})", str(c0))
            if ym:
                year = int(ym.group(1))
        try:
            month = int(float(c1))
        except (TypeError, ValueError):
            continue
        if year is None or month < 1 or month > 12:
            continue
        bookings = common.to_float(df.iloc[i, 2])
        bill = common.to_float(df.iloc[i, 4])
        if bookings is None and bill is None:
            continue
        rows.append(
            {
                "period": f"{year}-{month:02d}",
                "bookings_mn_yen": None if bookings is None else round(bookings, 1),
                "billings_mn_yen": None if bill is None else round(bill, 1),
                "bookings_yoy": common.to_float(df.iloc[i, 3]),
                "billings_yoy": common.to_float(df.iloc[i, 5]),
                "bb_ratio": common.to_float(df.iloc[i, 6]) if df.shape[1] > 6 else None,
                "basis": "3mma",
                "unit": "million JPY",
            }
        )
    if not rows:
        try:
            text = df.to_csv(index=False, header=False)
        except Exception:
            text = str(df.head(40))
        return common.handoff_unparsed(
            text=text,
            stem="seaj-billings",
            url=final,
            reason="SEAJ 历史 xls 正则/列位未抽出月度数据，请阅读表格全文。",
        )
    rows.sort(key=lambda r: r["period"], reverse=True)
    rows = rows[: int(limit)]
    return rows, {"file": final, "page": PAGE, "basis": "3mma", "count": len(rows)}


def wwsems_pdf_url():
    html = common.http_get_text(PAGE)
    for block in re.findall(r"<tr[^>]*>.*?</tr>", html, flags=re.I | re.S):
        if "SEMS" not in block and "WorldWide" not in block and "Worldwide" not in block:
            continue
        m = re.search(r'href="([^"]+\.pdf)"', block, flags=re.I)
        if not m:
            continue
        h = m.group(1)
        if "sample" in h.lower():
            continue
        if h.startswith("http"):
            return h
        if h.startswith("/"):
            return "https://www.seaj.or.jp" + h
        return "https://www.seaj.or.jp/statistics/" + h
    return None


def wwsems():
    href = wwsems_pdf_url()
    if not href:
        html = common.http_get_text(PAGE)
        return common.handoff_unparsed(
            html=html,
            stem="seaj-wwsems-list",
            url=PAGE,
            reason="SEAJ 统计页正则未找到 World Wide SEMS PDF，请阅读页面全文。",
        )
    raw, ctype, final = common.http_get_bytes(href, headers={"Referer": PAGE}, timeout=90)
    text = raw.decode("latin-1", errors="replace")
    # PDF 内嵌文本足够抽出最新季度金额时才返回数字；否则返回文件指针
    usd = re.findall(r"\$?\s*([0-9]{1,3}(?:,[0-9]{3})+)\s*(?:million|billion)", text, flags=re.I)
    rows = [{"url": final, "content_type": ctype, "bytes": len(raw)}]
    return rows, {"page": PAGE, "file": final, "note": "季度全球设备销售 PDF，正文数字因 PDF 编码可能需打开文件", "count": 1}
