#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""World Bank Pink Sheet：官网页取 Historical Monthly xlsx，读 Monthly Prices。"""

from __future__ import annotations

import io
import re

from . import common

NAME = "pinksheet"
PAGE = "https://www.worldbank.org/en/research/commodity-markets"

ALIASES = {
    "crude": "crude oil, average",
    "oil": "crude oil, average",
    "brent": "crude oil, brent",
    "wti": "crude oil, wti",
    "gas": "natural gas, us",
    "coal": "coal, australian",
    "coal_au": "coal, australian",
    "australian_coal": "coal, australian",
    "coal_sa": "coal, south african",
    "south_african_coal": "coal, south african",
    "copper": "copper",
    "aluminum": "aluminum",
    "aluminium": "aluminum",
    "gold": "gold",
    "silver": "silver",
    "wheat": "wheat, us hrw",
    "corn": "maize",
    "maize": "maize",
    "soybean": "soybeans",
    "soybeans": "soybeans",
    "sugar": "sugar, world",
    "coffee": "coffee, arabica",
    "rice": "rice, thai 5%",
}


def _latest_xlsx_url():
    html = common.http_get_text(PAGE)
    hrefs = re.findall(r'https?://[^"\']+\.xlsx', html, flags=re.I)
    hrefs += [h.replace("&amp;", "&") for h in re.findall(r'href="([^"]+\.xlsx)"', html, flags=re.I)]
    resolved = []
    for h in hrefs:
        if h.startswith("http"):
            resolved.append(h.replace("&amp;", "&"))
        elif h.startswith("/"):
            resolved.append("https://www.worldbank.org" + h.replace("&amp;", "&"))
    monthly = [u for u in resolved if re.search(r"CMO-Historical-Data-Monthly", u, re.I)]
    if not monthly:
        return None, html
    return monthly[0], html


def _period(v):
    s = str(v).strip()
    m = re.match(r"^(\d{4})M(\d{2})$", s)
    if m:
        return f"{m.group(1)}-{m.group(2)}"
    return None


def _parse_monthly_prices(raw):
    import pandas as pd

    df = pd.read_excel(io.BytesIO(raw), sheet_name="Monthly Prices", header=None)
    names = [str(v).strip() for v in df.iloc[4].tolist()]
    units = [str(v).strip() if pd.notna(v) else "" for v in df.iloc[5].tolist()]
    rows = []
    for i in range(6, len(df)):
        period = _period(df.iloc[i, 0])
        if not period:
            continue
        for j in range(1, len(names)):
            name = names[j]
            if not name or name.lower() in {"nan", "none"}:
                continue
            val = common.to_float(df.iloc[i, j])
            if val is None:
                continue
            rows.append({"commodity": name, "period": period, "price": val, "unit": units[j] if j < len(units) else ""})
    return rows


def prices(commodity=None, limit=24):
    url, html = _latest_xlsx_url()
    if not url:
        return common.handoff_unparsed(
            html=html,
            stem="pinksheet-list",
            url=PAGE,
            reason="Pink Sheet 官网页正则未找到 CMO-Historical-Data-Monthly.xlsx，请阅读页面全文。",
        )
    import time

    time.sleep(2)
    raw, _, final = common.http_get_bytes(
        url,
        headers={"Referer": PAGE, "Accept": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet,*/*"},
        timeout=90,
    )
    rows = _parse_monthly_prices(raw)
    if not rows:
        return common.handoff_unparsed(
            bytes_data=raw,
            stem="pinksheet",
            url=final,
            reason="Pink Sheet Excel 表结构对不上，请阅读表格全文。",
        )
    if commodity:
        needle = ALIASES.get(commodity.strip().lower(), commodity.strip().lower())
        hit = [r for r in rows if r["commodity"].lower() == needle]
        if not hit:
            hit = [r for r in rows if needle in r["commodity"].lower()]
        if not hit:
            names = sorted({r["commodity"] for r in rows})
            raise RuntimeError(f"Pink Sheet 无匹配 {commodity}。表内名称例: {', '.join(names[:16])}")
        rows = hit
        rows.sort(key=lambda r: r["period"], reverse=True)
        rows = rows[: int(limit)]
    else:
        latest = {}
        for r in rows:
            latest[r["commodity"]] = r
        rows = list(latest.values())
    return rows, {"file": final, "commodity": commodity, "count": len(rows)}
