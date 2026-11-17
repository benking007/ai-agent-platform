#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""CFTC COT：Legacy / Disaggregated / TFF / CIT。官网年度 zip。"""

from __future__ import annotations

import csv
import io
import zipfile
from datetime import date

from . import common

NAME = "cftc"
BASE = "https://www.cftc.gov/files/dea/history"

# 精确合约名，避免 MICRO / MINI 混入
MARKETS = {
    "crude": "WTI FINANCIAL CRUDE OIL - NEW YORK MERCANTILE EXCHANGE",
    "cl": "WTI FINANCIAL CRUDE OIL - NEW YORK MERCANTILE EXCHANGE",
    "brent": "BRENT LAST DAY - NEW YORK MERCANTILE EXCHANGE",
    "natgas": "NAT GAS NYME - NEW YORK MERCANTILE EXCHANGE",
    "ng": "NAT GAS NYME - NEW YORK MERCANTILE EXCHANGE",
    "gold": "GOLD - COMMODITY EXCHANGE INC.",
    "silver": "SILVER - COMMODITY EXCHANGE INC.",
    "copper": "COPPER- #1 - COMMODITY EXCHANGE INC.",
    "wheat": "WHEAT-SRW - CHICAGO BOARD OF TRADE",
    "corn": "CORN - CHICAGO BOARD OF TRADE",
    "soybeans": "SOYBEANS - CHICAGO BOARD OF TRADE",
    "soybean": "SOYBEANS - CHICAGO BOARD OF TRADE",
    "cotton": "COTTON NO. 2 - ICE FUTURES U.S.",
    "sugar": "SUGAR NO. 11 - ICE FUTURES U.S.",
}

# (report, combined) -> zip 文件名模板
ZIPS = {
    ("legacy", False): "deacot{year}.zip",
    ("legacy", True): "deahistfo{year}.zip",
    ("disagg", False): "fut_disagg_txt_{year}.zip",
    ("disagg", True): "com_disagg_txt_{year}.zip",
    ("tff", False): "fut_fin_txt_{year}.zip",
    ("tff", True): "com_fin_txt_{year}.zip",
    ("cit", False): "dea_cit_txt_{year}.zip",
    ("cit", True): "dea_cit_txt_{year}.zip",
}

KEEP_LEGACY = (
    ("Market and Exchange Names", "market"),
    ("As of Date in Form YYYY-MM-DD", "date"),
    ("Open Interest (All)", "open_interest"),
    ("Noncommercial Positions-Long (All)", "noncomm_long"),
    ("Noncommercial Positions-Short (All)", "noncomm_short"),
    ("Commercial Positions-Long (All)", "comm_long"),
    ("Commercial Positions-Short (All)", "comm_short"),
    ("Nonreportable Positions-Long (All)", "nonrept_long"),
    ("Nonreportable Positions-Short (All)", "nonrept_short"),
)

KEEP_DISAGG = (
    ("Market_and_Exchange_Names", "market"),
    ("Report_Date_as_YYYY-MM-DD", "date"),
    ("Open_Interest_All", "open_interest"),
    ("Prod_Merc_Positions_Long_All", "prod_merc_long"),
    ("Prod_Merc_Positions_Short_All", "prod_merc_short"),
    ("Swap_Positions_Long_All", "swap_long"),
    ("Swap__Positions_Short_All", "swap_short"),
    ("M_Money_Positions_Long_All", "m_money_long"),
    ("M_Money_Positions_Short_All", "m_money_short"),
    ("Other_Rept_Positions_Long_All", "other_long"),
    ("Other_Rept_Positions_Short_All", "other_short"),
)

KEEP_TFF = (
    ("Market_and_Exchange_Names", "market"),
    ("Report_Date_as_YYYY-MM-DD", "date"),
    ("Open_Interest_All", "open_interest"),
    ("Dealer_Positions_Long_All", "dealer_long"),
    ("Dealer_Positions_Short_All", "dealer_short"),
    ("Asset_Mgr_Positions_Long_All", "asset_mgr_long"),
    ("Asset_Mgr_Positions_Short_All", "asset_mgr_short"),
    ("Lev_Money_Positions_Long_All", "lev_money_long"),
    ("Lev_Money_Positions_Short_All", "lev_money_short"),
    ("Other_Rept_Positions_Long_All", "other_long"),
    ("Other_Rept_Positions_Short_All", "other_short"),
)

KEEP_CIT = (
    ("Market_and_Exchange_Names", "market"),
    ("As_of_Date_In_Form_YYYY-MM-DD", "date"),
    ("Open_Interest_All", "open_interest"),
    ("NComm_Positions_Long_All_NoCIT", "noncomm_long_nocit"),
    ("NComm_Positions_Short_All_NoCIT", "noncomm_short_nocit"),
    ("Comm_Positions_Long_All_NoCIT", "comm_long_nocit"),
    ("Comm_Positions_Short_All_NoCIT", "comm_short_nocit"),
    ("CIT_Positions_Long_All", "cit_long"),
    ("CIT_Positions_Short_All", "cit_short"),
)

KEEP = {
    "legacy": KEEP_LEGACY,
    "disagg": KEEP_DISAGG,
    "tff": KEEP_TFF,
    "cit": KEEP_CIT,
}

_TEXT_FIELDS = {"market", "date"}
_LEGACY_MARKETS = {"gold", "silver"}


def default_report(market):
    key = (market or "").strip().lower()
    name = MARKETS.get(key, key).upper()
    if key in _LEGACY_MARKETS or name.startswith("GOLD -") or name.startswith("SILVER -"):
        return "legacy"
    return "disagg"


def _keep(report):
    fields = KEEP.get(report)
    if not fields:
        raise SystemExit("[错误] --report 为 legacy|disagg|tff|cit")
    return fields


def _zip_name(report, combined, year):
    key = (report, bool(combined))
    tmpl = ZIPS.get(key)
    if not tmpl:
        raise SystemExit("[错误] --report 为 legacy|disagg|tff|cit")
    return tmpl.format(year=int(year))


def _market_name(rec, fields):
    src = fields[0][0]
    return (rec.get(src) or "").strip()


def _row(rec, fields):
    item = {}
    for src, dst in fields:
        val = rec.get(src)
        if dst in _TEXT_FIELDS:
            item[dst] = val.strip() if isinstance(val, str) else val
        else:
            item[dst] = common.to_float(val)
    return item


def _match_rows(reader, needle, fields):
    exact, partial = [], []
    needle_u = needle.upper()
    for rec in reader:
        name = _market_name(rec, fields).upper()
        if not name:
            continue
        if name == needle_u:
            exact.append(_row(rec, fields))
        elif needle_u in name:
            partial.append(_row(rec, fields))
    return exact if exact else partial


def cot(market="crude", limit=8, report=None, combined=False, year=None):
    needle = MARKETS.get((market or "").strip().lower(), (market or "").strip())
    if not needle:
        raise SystemExit("[错误] cot 必须 --market")
    report = (report or default_report(market)).strip().lower()
    fields = _keep(report)
    y = int(year) if year else date.today().year
    fname = _zip_name(report, combined, y)
    url = f"{BASE}/{fname}"
    raw, _, final = common.http_get_bytes(url)
    zf = zipfile.ZipFile(io.BytesIO(raw))
    names = [n for n in zf.namelist() if n.lower().endswith(".txt")]
    if not names:
        raise RuntimeError(f"CFTC zip 无 txt: {zf.namelist()}")
    text = zf.read(names[0]).decode("utf-8-sig", errors="replace")
    rows = _match_rows(csv.DictReader(io.StringIO(text)), needle, fields)
    if not rows:
        raise RuntimeError(f"CFTC {report} {y} 无市场 {needle}")
    rows.sort(key=lambda r: r.get("date") or "", reverse=True)
    return rows[: int(limit)], {
        "market": needle,
        "report": report,
        "combined": bool(combined),
        "year": y,
        "file": final,
        "matched": len(rows),
    }
