#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""JODI-Oil 全库 CSV ZIP（ISO2 + KBBL）。"""

from __future__ import annotations

import csv
import io
import zipfile

from . import common

NAME = "jodi"
OIL_ZIP = "https://www.jodidata.org/_resources/files/downloads/oil-data/world_primary_csv.zip"

NAME_TO_ISO2 = {
    "SAUDI ARABIA": "SA",
    "UNITED STATES": "US",
    "UNITED STATES OF AMERICA": "US",
    "CHINA": "CN",
    "RUSSIA": "RU",
    "INDIA": "IN",
    "BRAZIL": "BR",
    "UNITED ARAB EMIRATES": "AE",
    "IRAN": "IR",
    "IRAQ": "IQ",
    "KUWAIT": "KW",
    "NIGERIA": "NG",
    "NORWAY": "NO",
    "UNITED KINGDOM": "GB",
    "CANADA": "CA",
    "MEXICO": "MX",
    "QATAR": "QA",
    "AUSTRALIA": "AU",
}


def _open_csv(raw):
    zf = zipfile.ZipFile(io.BytesIO(raw))
    names = [n for n in zf.namelist() if n.lower().endswith(".csv")]
    if not names:
        raise RuntimeError(f"ZIP 内无 CSV: {zf.namelist()[:8]}")
    return names[0], zf.read(names[0]).decode("utf-8-sig", errors="replace")


def _oil_iso2(country):
    raw = country.strip().upper()
    if len(raw) == 2:
        return raw
    if raw in NAME_TO_ISO2:
        return NAME_TO_ISO2[raw]
    raise SystemExit(f"[错误] JODI 油国别请用 ISO2（如 SA/US/CN）或常见英文名，收到 {country}")


def fetch(country=None, limit=24):
    want = _oil_iso2(country) if country else None
    raw, _, final = common.http_get_bytes(OIL_ZIP, timeout=120)
    fname, text = _open_csv(raw)
    rows = []
    for rec in csv.DictReader(io.StringIO(text)):
        area = (rec.get("REF_AREA") or "").strip().upper()
        if want and area != want:
            continue
        unit = (rec.get("UNIT_MEASURE") or "").strip().upper()
        if unit != "KBBL":
            continue
        val = common.to_float(rec.get("OBS_VALUE"))
        if val is None:
            continue
        rows.append(
            {
                "country": area,
                "period": rec.get("TIME_PERIOD"),
                "product": rec.get("ENERGY_PRODUCT"),
                "flow": rec.get("FLOW_BREAKDOWN"),
                "unit": unit,
                "value": val,
                "quality": rec.get("ASSESSMENT_CODE"),
            }
        )
    rows.sort(key=lambda r: (r.get("period") or "", r.get("product") or "", r.get("flow") or ""), reverse=True)
    if country and not rows:
        raise RuntimeError(f"JODI 无 {want} 记录")
    return rows[: int(limit)], {"file": fname, "url": final, "country": want, "matched": len(rows)}
