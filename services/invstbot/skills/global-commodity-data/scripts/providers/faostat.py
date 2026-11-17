#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""FAOSTAT Bulk ZIP。域名 bulks-faostat.fao.org，整包下载。"""

from __future__ import annotations

import os

from . import common

NAME = "faostat"
BASE = "https://bulks-faostat.fao.org/production"

DOMAINS = {
    "QCL": "Production_Crops_Livestock_E_All_Data.zip",
    "TCL": "Trade_CropsLivestock_E_All_Data.zip",
    "PP": "Prices_E_All_Data.zip",
    "FBS": "FoodBalanceSheets_E_All_Data.zip",
    "RFN": "Inputs_FertilizersNutrient_E_All_Data.zip",
}


def catalog():
    rows = [
        {"domain": k, "file": v, "url": f"{BASE}/{v}"}
        for k, v in DOMAINS.items()
    ]
    return rows, {"base": BASE}


def download(domain="QCL", out_dir="downloads"):
    code = domain.strip().upper()
    fname = DOMAINS.get(code)
    if not fname:
        raise SystemExit(f"[错误] 未知 --domain {domain}。可用: {', '.join(DOMAINS)}")
    url = f"{BASE}/{fname}"
    raw, _, final = common.http_get_bytes(url, timeout=180)
    path = os.path.join(out_dir, fname)
    common.save_bytes(raw, path)
    return [{"file": path, "bytes": len(raw), "url": final}], {"domain": code, "path": path}
