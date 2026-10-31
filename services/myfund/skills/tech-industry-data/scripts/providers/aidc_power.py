#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
AIDC 用电：IEA《Energy and AI》官方 PDF（全球 TWh）+ LBNL 美国数据中心用电 + EIA 州级商业用电实测。
IEA 报告网页有 Cloudflare，Excel 要登录，都不走。
LBNL 解析 eScholarship 摘要页；完整 PDF 用 pdf --url。
IEA 和 LBNL 是年度估算和情景预测；EIA 是每月实测的售电量，可看数据中心集中州的增速。
"""

from __future__ import annotations

import re

from . import common

NAME = "AIDC-Power"
EIA_URL = "https://api.eia.gov/v2/electricity/retail-sales/data/"

IEA_PDF = (
    "https://iea.blob.core.windows.net/assets/"
    "ed0483fd-aab4-4cf9-b25a-5aa362b56a2f/EnergyandAI.pdf"
)

LBNL_PDF = "https://escholarship.org/content/qt32d6m0d1/qt32d6m0d1.pdf"


def _iea_facts(text, url, page):
    rows = []
    for m in re.finditer(
        r"([0-9][0-9,\s]*)\s*terawatt[- ]hours?\s*\(TWh\)"
        r"|([0-9][0-9,\s]*)\s*TWh",
        text, flags=re.I,
    ):
        raw = (m.group(1) or m.group(2) or "").replace(" ", "").replace(",", "")
        val = common.to_float(raw)
        win = text[max(0, m.start() - 80): m.end() + 80]
        year = None
        ym = re.search(r"\b(20\d{2})\b", win)
        if ym:
            year = ym.group(1)
        kind = "other"
        if re.search(r"2024|today|currently|accounted", win, re.I) and val and val > 100:
            kind = "global_dc_twh"
        if re.search(r"2030|projected|base case", win, re.I) and val and val > 400:
            kind = "global_dc_twh_outlook"
        if kind == "other":
            continue
        if not re.search(r"electricity consumption", win, re.I):
            continue
        if re.search(r"in the United States", win, re.I):
            continue
        share = None
        sm = re.search(r"([0-9.]+)\s*%\s+of (?:the )?world['’]?s electricity", win, re.I)
        if sm:
            share = common.to_float(sm.group(1))
        rows.append({
            "source": "IEA Energy and AI PDF",
            "page": page,
            "url": url,
            "metric": kind,
            "year": year,
            "value": val,
            "unit": "TWh",
            "share_of_global_elec_pct": share,
            "snippet": re.sub(r"\s+", " ", win).strip()[:220],
        })
    # 去重：同一 value+year+metric 留一条
    seen, uniq = set(), []
    for r in rows:
        k = (r["metric"], r["value"], r["year"])
        if k in seen or r["value"] is None:
            continue
        seen.add(k)
        uniq.append(r)
    return uniq


def _pdf_text(raw):
    import fitz
    doc = fitz.open(stream=raw, filetype="pdf")
    return "\n".join((page.get_text("text") or "") for page in doc)


def iea(file_path=None):
    if file_path:
        with open(file_path, "rb") as f:
            raw = f.read()
        if not raw.startswith(b"%PDF"):
            raise RuntimeError(f"本地文件不是 PDF：{file_path}")
        text = _pdf_text(raw)
        rows = _iea_facts(text, file_path, "Energy and AI PDF")
        if not rows:
            return common.handoff_unparsed(
                bytes_data=raw,
                text=text,
                stem="iea-energy-ai",
                url=file_path,
                reason="本地 IEA PDF 正则未抽出 TWh，请阅读全文。",
            )
        return rows, {"endpoint": file_path, "note": "本地 IEA Energy and AI PDF", "count": len(rows)}

    raw, _, final = common.http_get_bytes(IEA_PDF)
    if not raw.startswith(b"%PDF"):
        raise RuntimeError(f"IEA Energy and AI PDF 下载失败：{final}")
    text = _pdf_text(raw)
    rows = _iea_facts(text, final, "Energy and AI PDF")
    if not rows:
        return common.handoff_unparsed(
            bytes_data=raw,
            text=text,
            stem="iea-energy-ai",
            url=final,
            reason="IEA Energy and AI PDF 正则未抽出 TWh，请阅读全文。",
        )
    return rows, {
        "endpoint": final,
        "note": (
            "IEA Energy and AI 官方 PDF，pymupdf 抽正文 TWh。"
            "报告网页有 Cloudflare；数据 Excel 要登录，都不走。"
        ),
        "count": len(rows),
    }


def _lbnl_facts(text, url):
    rows = []
    for m in re.finditer(
        r"\b(17[0-9]|[2-5][0-9]{2})\s*TWh\b|"
        r"\b([0-9]{3})\s+and\s+([0-9]{3})\s*TWh\b",
        text,
    ):
        vals = [common.to_float(g) for g in m.groups() if g]
        win = text[max(0, m.start() - 90): m.end() + 90]
        year = None
        ym = re.search(r"\b(20\d{2})\b", win)
        if ym:
            year = ym.group(1)
        for val in vals:
            if val is None:
                continue
            rows.append({
                "source": "LBNL Data Center Energy Usage Report",
                "url": url,
                "metric": "us_dc_twh",
                "year": year,
                "value": val,
                "unit": "TWh",
                "snippet": re.sub(r"\s+", " ", win).strip()[:220],
            })
    for m in re.finditer(
        r"(4\.4|6\.7|12\.0)\s*%\s+of total U\.S\.",
        text, flags=re.I,
    ):
        rows.append({
            "source": "LBNL Data Center Energy Usage Report",
            "url": url,
            "metric": "us_dc_share_of_electricity_pct",
            "year": None,
            "value": common.to_float(m.group(1)),
            "unit": "%",
            "snippet": m.group(0),
        })
    seen, uniq = set(), []
    for r in rows:
        k = (r["metric"], r["value"], r["year"])
        if k in seen:
            continue
        seen.add(k)
        uniq.append(r)
    return uniq


def lbnl():
    raw, _, final = common.http_get_bytes(LBNL_PDF)
    if not raw.startswith(b"%PDF"):
        raise RuntimeError(f"LBNL PDF 下载失败：{final}")
    text = _pdf_text(raw)
    rows = _lbnl_facts(text, final)
    if not rows:
        return common.handoff_unparsed(
            bytes_data=raw,
            text=text,
            stem="lbnl-dc-energy",
            url=final,
            reason="LBNL PDF 正则未抽出 TWh，请阅读全文。",
        )
    return rows, {
        "endpoint": final,
        "note": (
            "LBNL-2001637《2024 United States Data Center Energy Usage Report》官方 PDF。"
            "美国数据中心用电，不是全球，不可与 IEA 全球 TWh 相加。"
        ),
        "count": len(rows),
    }


def eia(states="VA,TX,US", limit=12):
    key = common.require_key("EIA_API_KEY")
    codes = [s.strip().upper() for s in states.split(",") if s.strip()]
    payload = common.http_get_json(EIA_URL, params={
        "api_key": key,
        "frequency": "monthly",
        "data[0]": "sales",
        "facets[sectorid][]": ["COM"],
        "facets[stateid][]": codes,
        "sort[0][column]": "period",
        "sort[0][direction]": "desc",
        "length": (int(limit) + 12) * len(codes),
    })
    sales = {}
    for r in payload["response"]["data"]:
        v = common.to_float(r.get("sales"))
        if v is not None:
            sales[(r["stateid"], r["period"])] = v
    rows = []
    for (state, period), v in sales.items():
        prev = sales.get((state, f"{int(period[:4]) - 1}{period[4:]}"))
        rows.append({
            "source": "EIA electricity retail sales",
            "state": state,
            "sector": "commercial",
            "period": period,
            "sales_million_kwh": v,
            "yoy_pct": None if not prev else round((v / prev - 1) * 100, 1),
            "url": EIA_URL,
        })
    rows.sort(key=lambda r: (r["period"], r["state"]), reverse=True)
    periods = sorted({r["period"] for r in rows}, reverse=True)[: int(limit)]
    rows = [r for r in rows if r["period"] in periods]
    return rows, {
        "note": (
            "EIA 售电量实测，商业部门。商业部门含办公、零售和数据中心，不是数据中心专用电量。"
            "弗吉尼亚和得克萨斯是数据中心集中州，US 为全国商业部门合计。"
            "与 IEA、LBNL 的 TWh 估算不同口径，不相加。"
        ),
        "count": len(rows),
    }
