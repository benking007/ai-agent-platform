#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""CSET/ETO 先进芯片供应链数据集（GitHub CSV，结构快照不是时间序列）。"""

from __future__ import annotations

import csv
import io
import urllib.request

from . import common

NAME = "eto"
RAW_CANDIDATES = (
    "https://cdn.jsdelivr.net/gh/georgetown-cset/eto-supply-chain@main/data",
    "https://raw.githubusercontent.com/georgetown-cset/eto-supply-chain/main/data",
)


def _csv(name):
    last = None
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    for base in RAW_CANDIDATES:
        url = f"{base}/{name}"
        try:
            req = urllib.request.Request(url, headers={"User-Agent": common.UA, "Accept": "*/*"})
            with opener.open(req, timeout=12) as resp:
                raw = resp.read()
                final = resp.geturl()
            text = raw.decode("utf-8-sig", errors="replace")
            if text.lstrip().startswith("<"):
                recs, meta = common.handoff_unparsed(
                    html=text,
                    stem=f"eto-{name.replace('.', '-')}",
                    url=url,
                    reason="ETO 返回 HTML 而非 CSV，请阅读全文。",
                )
                return recs, meta
            rows = list(csv.DictReader(io.StringIO(text)))
            if not rows:
                raise RuntimeError(f"ETO {name} 为空")
            return rows, final
        except Exception as e:
            last = e
            continue
    raise RuntimeError(f"ETO {name} 拉取失败（jsDelivr / GitHub raw）。{last}")


def chain(input_name=None, country=None, top=20):
    provision, url_p = _csv("provision.csv")
    if isinstance(url_p, dict) and url_p.get("handoff"):
        return provision, url_p
    providers, url_v = _csv("providers.csv")
    if isinstance(url_v, dict) and url_v.get("handoff"):
        return providers, url_v
    pmeta = {r.get("provider_id"): r for r in providers}
    needle = (input_name or "").strip().lower()
    cty = (country or "").strip().upper()
    aliases = {"TW": "TWN", "KR": "KOR", "CN": "CHN", "US": "USA", "JP": "JPN", "NL": "NLD"}
    cty = aliases.get(cty, cty)
    rows = []
    for r in provision:
        meta = pmeta.get(r.get("provider_id")) or {}
        if (meta.get("provider_type") or "") == "country":
            continue
        provided = r.get("provided_name") or ""
        vendor = r.get("provider_name") or meta.get("provider_name") or ""
        ccode = (meta.get("country") or "").upper()
        share = common.to_float(r.get("share_provided"))
        if needle and needle not in provided.lower() and needle not in vendor.lower():
            continue
        if cty and cty not in ccode and cty not in vendor.upper():
            continue
        rows.append(
            {
                "input": provided,
                "provider": vendor,
                "country": ccode or None,
                "share_pct": share,
                "year": r.get("year"),
                "source": r.get("source"),
            }
        )
    rows.sort(key=lambda x: x["share_pct"] if x["share_pct"] is not None else -1, reverse=True)
    rows = rows[: int(top)]
    if not rows:
        raise RuntimeError("ETO provision 无匹配。换 --input（如 lithography / etch）或 --country TW")
    return rows, {
        "file": url_p,
        "note": "约 2025 年人工快照，不是时间序列；份额底层部分来自 TechInsights",
        "count": len(rows),
    }
