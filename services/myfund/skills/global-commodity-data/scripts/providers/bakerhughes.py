#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Baker Hughes 钻机：官网页取最新 North America Rig Count Report.xlsx，读 NAM Weekly。"""

from __future__ import annotations

import io
import re
from datetime import datetime
from html import unescape

from . import common

NAME = "bakerhughes"
PAGE = "https://rigcount.bakerhughes.com/na-rig-count"
BASE = "https://rigcount.bakerhughes.com"
HEADERS = {
    "User-Agent": "Mozilla/5.0 gcd-global-commodity-data",
    "Accept": "*/*",
    "Referer": PAGE,
}

REGION = {
    "us": "UNITED STATES",
    "usa": "UNITED STATES",
    "united states": "UNITED STATES",
    "canada": "CANADA",
    "ca": "CANADA",
    "na": None,
    "north america": None,
}

FUEL = {
    "oil": "Oil",
    "gas": "Gas",
    "misc": "Miscellaneous",
    "miscellaneous": "Miscellaneous",
    "total": None,
}

_SKIP_TITLE = (
    "through",
    "pivot",
    "workover",
    "annual average",
    "monthly average",
    "jan 2000",
    "1987-2016",
    "through 2016",
    "methodology",
)


def _listing():
    html = common.http_get_text(PAGE, headers=HEADERS)
    found = []
    seen = set()
    for m in re.finditer(r"<a\s+([^>]+)>", html, flags=re.I):
        attrs = m.group(1)
        href_m = re.search(r'href="([^"]+)"', attrs, flags=re.I)
        if not href_m or "/static-files/" not in href_m.group(1):
            continue
        href = href_m.group(1)
        title_m = re.search(r'title="([^"]+)"', attrs, flags=re.I)
        rest = html[m.end() : m.end() + 400]
        end = re.search(r"</a>", rest, flags=re.I)
        text = unescape(re.sub(r"<[^>]+>", " ", rest[: end.start()] if end else ""))
        text = re.sub(r"\s+", " ", text).strip()
        title = unescape(title_m.group(1)).strip() if title_m else text
        key = (href, title)
        if key in seen:
            continue
        seen.add(key)
        found.append({"href": href, "title": title, "text": text})
    return found, html


def _report_date(title):
    m = re.search(r"(\d{1,2})-(\d{1,2})-(\d{4})", title or "")
    if not m:
        return None
    return datetime(int(m.group(3)), int(m.group(1)), int(m.group(2))).date()


def _is_na_weekly(item):
    blob = f"{item['title']} {item['text']}".lower().replace("_", " ")
    if "north america" not in blob or "rig" not in blob:
        return False
    if any(s in blob for s in _SKIP_TITLE):
        return False
    return True


def _item_date(item):
    return _report_date(item["title"]) or _report_date(item["text"])


def _latest_xlsx():
    found, html = _listing()
    weekly = [x for x in found if _is_na_weekly(x)]
    if not weekly:
        return None, None, None, html

    def sort_key(item):
        day = _item_date(item)
        if day is None and "new report" in f"{item['title']} {item['text']}".lower():
            return datetime.max.date()
        return day or datetime.min.date()

    weekly.sort(key=sort_key, reverse=True)
    item = weekly[0]
    href, title = item["href"], item["title"]
    url = href if href.startswith("http") else BASE + href
    return url, title, _item_date(item), html


def _read_weekly(raw):
    import pandas as pd

    df = pd.read_excel(io.BytesIO(raw), sheet_name="NAM Weekly", header=None)
    hdr = None
    for i in range(min(30, len(df))):
        vals = [str(v).strip() for v in df.iloc[i].tolist()]
        if "Country" in vals and "Rig Count Value" in vals:
            hdr = i
            break
    if hdr is None:
        return None
    df.columns = [str(c).strip() for c in df.iloc[hdr].tolist()]
    df = df.iloc[hdr + 1 :].copy()
    df["US_PublishDate"] = pd.to_datetime(df["US_PublishDate"], errors="coerce")
    df["Rig Count Value"] = pd.to_numeric(df["Rig Count Value"], errors="coerce")
    df = df.dropna(subset=["US_PublishDate", "Rig Count Value", "Country"])
    df["Country"] = df["Country"].astype(str).str.strip().str.upper()
    df["DrillFor"] = df["DrillFor"].astype(str).str.strip()
    df["Basin"] = df["Basin"].astype(str).str.strip()
    return df


def _match_basin(df, basin):
    names = sorted({str(x) for x in df["Basin"].dropna().unique() if str(x) and str(x).lower() != "nan"})
    needle = basin.strip().lower()
    exact = [n for n in names if n.lower() == needle]
    if exact:
        return exact[0]
    hit = [n for n in names if needle in n.lower()]
    if len(hit) == 1:
        return hit[0]
    if not hit:
        raise RuntimeError(f"Baker Hughes 无盆地 {basin}。可用: {', '.join(names)}")
    raise RuntimeError(f"盆地 {basin} 匹配到多条: {', '.join(hit)}。请写全名")


def _label(country):
    return {"UNITED STATES": "United States", "CANADA": "Canada"}.get(country, country.title())


def basins():
    url, title, asof, html = _latest_xlsx()
    if not url:
        return common.handoff_unparsed(
            html=html,
            stem="bh-rigs-list",
            url=PAGE,
            reason="Baker Hughes 页正则未找到 NAM Weekly xlsx，请阅读页面全文。",
        )
    raw, _, final = common.http_get_bytes(url, headers=HEADERS, timeout=120)
    df = _read_weekly(raw)
    if df is None:
        return common.handoff_unparsed(
            bytes_data=raw,
            stem="bh-rigs",
            url=final,
            reason="Baker Hughes Excel 表头对不上，请阅读表格全文。",
        )
    names = sorted({str(x) for x in df["Basin"].dropna().unique() if str(x) and str(x).lower() != "nan"})
    rows = [{"basin": n} for n in names]
    if asof is None:
        asof = df["US_PublishDate"].max().date()
    return rows, {"file": final, "title": title, "asof": asof.isoformat(), "count": len(rows)}


def weekly(region="na", fuel="total", basin=None, limit=12):
    url, title, asof, html = _latest_xlsx()
    if not url:
        return common.handoff_unparsed(
            html=html,
            stem="bh-rigs-list",
            url=PAGE,
            reason="Baker Hughes 页正则未找到 NAM Weekly xlsx，请阅读页面全文。",
        )
    raw, _, final = common.http_get_bytes(url, headers=HEADERS, timeout=120)
    df = _read_weekly(raw)
    if df is None:
        return common.handoff_unparsed(
            bytes_data=raw,
            stem="bh-rigs",
            url=final,
            reason="Baker Hughes Excel 表头对不上，请阅读表格全文。",
        )
    if basin:
        name = _match_basin(df, basin)
        df = df[df["Basin"].str.lower() == name.lower()]
    else:
        name = None
    rk = (region or "na").strip().lower()
    if rk not in REGION:
        raise RuntimeError("Baker Hughes --region 为 us|canada|na")
    country = REGION[rk]
    if country:
        df = df[df["Country"] == country]
    fk = (fuel or "total").strip().lower()
    if fk not in FUEL:
        raise RuntimeError("Baker Hughes --fuel 为 oil|gas|misc|total")
    drill = FUEL[fk]
    if drill:
        df = df[df["DrillFor"] == drill]
    if df.empty:
        raise RuntimeError(f"Baker Hughes NAM Weekly 无匹配 region={region} fuel={fuel} basin={basin}")
    if asof is None:
        asof = df["US_PublishDate"].max().date()

    grouped = df.groupby(["US_PublishDate", "Country"], as_index=False)["Rig Count Value"].sum()
    periods = sorted(grouped["US_PublishDate"].unique(), reverse=True)[: int(limit)]
    grouped = grouped[grouped["US_PublishDate"].isin(periods)]

    fuel_out = "total" if drill is None else drill.lower()
    rows = []
    for dt in periods:
        chunk = grouped[grouped["US_PublishDate"] == dt]
        by_c = {r["Country"]: float(r["Rig Count Value"]) for _, r in chunk.iterrows()}
        day = pd_timestamp_iso(dt)
        if country:
            rows.append(
                {
                    "period": day,
                    "region": _label(country),
                    "fuel": fuel_out,
                    "basin": name,
                    "rigs": by_c.get(country),
                }
            )
            continue
        us = by_c.get("UNITED STATES")
        ca = by_c.get("CANADA")
        if us is not None:
            rows.append({"period": day, "region": "United States", "fuel": fuel_out, "basin": name, "rigs": us})
        if ca is not None:
            rows.append({"period": day, "region": "Canada", "fuel": fuel_out, "basin": name, "rigs": ca})
        if us is not None or ca is not None:
            rows.append(
                {
                    "period": day,
                    "region": "North America",
                    "fuel": fuel_out,
                    "basin": name,
                    "rigs": (us or 0) + (ca or 0),
                }
            )
    return rows, {
        "file": final,
        "title": title,
        "asof": asof.isoformat(),
        "region": region,
        "fuel": fuel_out,
        "basin": name,
        "count": len(rows),
    }


def pd_timestamp_iso(dt):
    return dt.strftime("%Y-%m-%d")
