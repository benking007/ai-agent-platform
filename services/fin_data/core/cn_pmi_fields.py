# -*- coding: utf-8 -*-
"""PMI identifiers follow Tushare doc325 and a live dual-column check.

Manufacturing, construction and service-sector series are distinct economic
facts. Only letter-case compatibility is allowed; never alias their numbers.
"""
from __future__ import annotations
from typing import Any

CN_PMI_MONTH = "month"
CN_PMI_MANUFACTURING = "pmi010000"
CN_PMI_PRODUCTION = "pmi010400"
CN_PMI_NEW_ORDERS = "pmi010500"
CANONICAL_COLUMNS = (CN_PMI_MONTH,CN_PMI_MANUFACTURING,CN_PMI_PRODUCTION,CN_PMI_NEW_ORDERS)
DEFAULT_CN_PMI_FIELDS = ",".join(CANONICAL_COLUMNS)
CN_PMI_FIELDS_DOC = "制造业默认 month,pmi010000,pmi010400,pmi010500；仅归一大小写，不合并不同经济指标"


def normalize_cn_pmi_fields(fields: str | None) -> str:
    tokens = [part.strip().lower() for part in str(fields or "").split(",") if part.strip()]
    return ",".join(dict.fromkeys(tokens)) if tokens else DEFAULT_CN_PMI_FIELDS


def with_legacy_pmi_keys(rows: list[dict[str,Any]]) -> list[dict[str,Any]]:
    """Keep the historical helper name, with same-identifier case aliases only."""
    out=[]
    for row in rows:
        item=dict(row)
        for key,value in row.items():
            lower=str(key).lower()
            if lower=="month" or (lower.startswith("pmi") and lower[3:].isdigit()):
                if value is not None:
                    item.setdefault(lower,value)
                    item.setdefault(lower.upper(),value)
        out.append(item)
    return out
