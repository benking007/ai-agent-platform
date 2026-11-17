#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""WSTS Historical Billings（月度+3MMA）与免费预测稿。"""

from __future__ import annotations

import io
import re

from . import common

NAME = "wsts"
PAGE = "https://www.wsts.org/67/Historical-Billings-Report"
FORECAST_PAGE = "https://www.wsts.org/76/Recent-News-Release"
REGIONS = ("Americas", "Europe", "Japan", "Asia Pacific", "Worldwide")
MONTHS = (
    "January",
    "February",
    "March",
    "April",
    "May",
    "June",
    "July",
    "August",
    "September",
    "October",
    "November",
    "December",
)


def _xlsx_url():
    html = common.http_get_text(PAGE)
    hrefs = re.findall(r'href="([^"]+\.xlsx)"', html, flags=re.I)
    hrefs += re.findall(r'https?://[^"\']+Historical-Billings[^"\']+\.xlsx', html, flags=re.I)
    for h in hrefs:
        h = h.replace("&amp;", "&")
        if h.startswith("/"):
            h = "https://www.wsts.org" + h
        if "Historical-Billings" in h or "Billings-Report" in h:
            return h, html
    return None, html


def _parse_sheet(raw, sheet, series):
    import pandas as pd

    df = pd.read_excel(io.BytesIO(raw), sheet_name=sheet, header=None)
    rows = []
    year = None
    for i in range(len(df)):
        cell0 = df.iloc[i, 0]
        if cell0 is None or (isinstance(cell0, float) and pd.isna(cell0)):
            continue
        text = str(cell0).strip()
        if re.fullmatch(r"\d{4}", text):
            year = int(text)
            continue
        if text not in REGIONS or year is None:
            continue
        for m, name in enumerate(MONTHS, start=1):
            col = m
            if col >= df.shape[1]:
                break
            val = common.to_float(df.iloc[i, col])
            if val is None:
                continue
            rows.append(
                {
                    "period": f"{year}-{m:02d}",
                    "region": text,
                    "usd_mn": round(val / 1000.0, 3),
                    "series": series,
                    "unit": "USD million",
                }
            )
    return rows


def billings(series="monthly", limit=24, region=None):
    url, html = _xlsx_url()
    if not url:
        return common.handoff_unparsed(
            html=html,
            stem="wsts-billings-list",
            url=PAGE,
            reason="WSTS 页面正则未找到 Historical Billings xlsx，请阅读页面全文。",
        )
    raw, _, final = common.http_get_bytes(url, headers={"Referer": PAGE}, timeout=90)
    sheet = "Monthly Data" if series == "monthly" else "3MMA"
    series_name = "monthly" if series == "monthly" else "3mma"
    rows = _parse_sheet(raw, sheet, series_name)
    if not rows:
        return common.handoff_unparsed(
            bytes_data=raw,
            stem="wsts-billings",
            url=final,
            reason=f"WSTS {sheet} 表结构对不上，请阅读 Excel/抽出文本。",
        )
    if region:
        needle = region.strip().lower()
        aliases = {"world": "worldwide", "ap": "asia pacific", "asia": "asia pacific"}
        needle = aliases.get(needle, needle)
        rows = [r for r in rows if r["region"].lower() == needle]
        if not rows:
            raise RuntimeError(f"WSTS 无区域 {region}。可用: {', '.join(REGIONS)}")
    rows.sort(key=lambda r: (r["period"], r["region"]), reverse=True)
    if limit:
        # keep complete latest periods across regions
        periods = []
        for r in rows:
            if r["period"] not in periods:
                periods.append(r["period"])
            if len(periods) >= int(limit):
                break
        keep = set(periods)
        rows = [r for r in rows if r["period"] in keep]
    return rows, {"file": final, "series": series_name, "unit_note": "源表为千美元，已换算百万美元", "count": len(rows)}


def forecast_pdf_url():
    html = common.http_get_text(FORECAST_PAGE)
    pdfs = re.findall(r'href="([^"]+\.pdf)"', html, flags=re.I)
    for h in pdfs:
        h = h.replace("&amp;", "&")
        if h.startswith("/"):
            h = "https://www.wsts.org" + h
        if "FC" in h or "Forecast" in h or "Release" in h:
            return h
    return None


def forecast():
    """WSTS 春季/秋季预测稿 PDF 里的 Forecast Summary 表：四区加 7 个产品类别，三个年度的金额和同比。"""
    html = common.http_get_text(FORECAST_PAGE)
    pdf = forecast_pdf_url()
    if not pdf:
        return common.handoff_unparsed(
            html=html, stem="wsts-forecast", url=FORECAST_PAGE,
            reason="WSTS 预测稿页面未找到 PDF 链接，请阅读页面全文。")
    import fitz

    raw, _, final = common.http_get_bytes(pdf, timeout=90)
    text = "\n".join(p.get_text() for p in fitz.open(stream=raw, filetype="pdf"))
    season = re.search(r"(Spring|Autumn|Fall)\s+(20\d{2})", text)
    years = re.search(r"((?:^20\d{2}\n){6})", text, flags=re.M)
    table = re.findall(r"^([A-Za-z][^\n]*)\n((?:-?[\d,]+(?:\.\d+)?\n){6})", text, flags=re.M)
    if not (season and years and table):
        return common.handoff_unparsed(
            bytes_data=raw, text=text, stem="wsts-forecast", url=final,
            reason="WSTS 预测稿 PDF 表格结构对不上，请阅读全文。")
    ys = [int(y) for y in years.group(1).split()[:3]]
    regions = {"Americas", "Europe", "Japan", "Asia Pacific"}
    rows = []
    for name, nums in table:
        v = [common.to_float(x) for x in nums.split()]
        scope = "region" if name in regions else ("total" if name.startswith("Total") else "product")
        for i, y in enumerate(ys):
            rows.append({
                "season": f"{season.group(1)} {season.group(2)}",
                "scope": scope,
                "name": name,
                "year": y,
                "basis": "forecast" if y >= int(season.group(2)) else "actual",
                "usd_mn": v[i],
                "yoy_pct": v[i + 3],
                "pdf": final,
            })
    return rows, {
        "page": FORECAST_PAGE,
        "pdf": final,
        "note": (
            "WSTS 预测稿 Forecast Summary 表，百万美元，已四舍五入。"
            "产品类别（存储、逻辑、模拟、微处理器、分立、光电、传感器）是区分 AI 与非 AI 周期的唯一免费口径，"
            "但只有年度预测，没有月度实际。区域按销售开票地，不是消费地。"
            "Integrated Circuits 是模拟+微处理器+逻辑+存储的小计，不要和各产品再相加。"
        ),
        "count": len(rows),
    }
