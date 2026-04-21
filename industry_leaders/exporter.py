# -*- coding: utf-8 -*-
"""
导出工具：JSON / CSV，便于备份与外部策略复用。
"""

from __future__ import annotations

import csv
import io
import json
from typing import Optional

from .store import list_industries, list_leaders


def export_json(
    active_only: bool = True,
    db_path: Optional[str] = None,
) -> dict:
    """全量导出为可序列化 dict。"""
    industries = list_industries(db_path=db_path)
    leaders = list_leaders(
        active=True if active_only else None,
        limit=10_000, offset=0, db_path=db_path,
    )
    return {
        "industries": industries,
        "leaders": leaders,
        "active_only": active_only,
    }


def export_csv(
    active_only: bool = True,
    db_path: Optional[str] = None,
) -> str:
    """导出龙头表为 CSV 字符串（行业名 + 股票 + 评分 + 来源）。"""
    industries = {x["code"]: x for x in list_industries(db_path=db_path)}
    leaders = list_leaders(
        active=True if active_only else None,
        limit=10_000, offset=0, db_path=db_path,
    )

    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow([
        "industry_code", "industry_name", "stock_code", "stock_name", "listing",
        "tier", "tag", "source", "score", "reason", "start_date", "end_date",
    ])
    for r in leaders:
        ind = industries.get(r["industry_code"]) or {}
        writer.writerow([
            r["industry_code"],
            ind.get("name", ""),
            r["stock_code"],
            r["stock_name"],
            r.get("listing") or "CN",
            r["tier"],
            r["tag"],
            r["source"],
            r.get("score", 0),
            (r.get("reason") or "").replace("\n", " "),
            r["start_date"],
            r.get("end_date") or "",
        ])
    return buf.getvalue()
