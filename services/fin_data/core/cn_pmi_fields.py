# -*- coding: utf-8 -*-
"""cn_pmi 列名合约。

入库读的是 tushare 实际返回列，不是文档里的旧小写名。
``core.macro_store`` 把官方制造业 PMI 记在 ``PMI020101``（不是 ``PMI010000``），
生产指数 ``PMI020301``，新订单 ``PMI020202``。没有 mirror_/market_ PMI 宽表。

请求里的旧名会改写成这些列再交给上游，避免 ``fields=pmi010000`` 打出空结果或 502。
响应里补上旧键，只在该键缺失时回填，两边同时存在则保持原值。
"""
from __future__ import annotations

from typing import Any

CN_PMI_MONTH = "MONTH"
CN_PMI_MANUFACTURING = "PMI020101"
CN_PMI_PRODUCTION = "PMI020301"
CN_PMI_NEW_ORDERS = "PMI020202"

CANONICAL_COLUMNS: tuple[str, ...] = (
    CN_PMI_MONTH,
    CN_PMI_MANUFACTURING,
    CN_PMI_PRODUCTION,
    CN_PMI_NEW_ORDERS,
)
DEFAULT_CN_PMI_FIELDS = ",".join(CANONICAL_COLUMNS)
CN_PMI_FIELDS_DOC = (
    "指定字段，默认 MONTH,PMI020101,PMI020301,PMI020202；"
    "旧名 pmi010000→PMI020101，pmi010400→PMI020301"
)

# 文档/示例里还在教的旧名。键一律小写。
_ALIASES = {
    "month": CN_PMI_MONTH,
    "pmi010000": CN_PMI_MANUFACTURING,
    "pmi010400": CN_PMI_PRODUCTION,
    "pmi020101": CN_PMI_MANUFACTURING,
    "pmi020301": CN_PMI_PRODUCTION,
    "pmi020202": CN_PMI_NEW_ORDERS,
}

# 响应回填：canonical 优先；旧键只在缺失时补上。
_RESPONSE_GROUPS: tuple[tuple[str, tuple[str, ...]], ...] = (
    (
        CN_PMI_MANUFACTURING,
        ("pmi010000", "PMI010000", "pmi020101"),
    ),
    (
        CN_PMI_PRODUCTION,
        ("pmi010400", "PMI010400", "pmi020301"),
    ),
    (CN_PMI_NEW_ORDERS, ("pmi020202",)),
    (CN_PMI_MONTH, ("month",)),
)


def normalize_cn_pmi_fields(fields: str | None) -> str:
    """空 fields 用入库列；已知旧名改写成规范列，其余原样保留。"""
    raw = str(fields or "").strip()
    if not raw:
        return DEFAULT_CN_PMI_FIELDS
    known = {name.lower(): name for name in CANONICAL_COLUMNS}
    resolved: list[str] = []
    for part in raw.split(","):
        token = part.strip()
        if not token:
            continue
        key = token.lower()
        column = _ALIASES.get(key) or known.get(key) or token
        if column not in resolved:
            resolved.append(column)
    return ",".join(resolved) if resolved else DEFAULT_CN_PMI_FIELDS


def _ci_lookup(lower: dict[str, Any], *names: str) -> Any:
    for name in names:
        if name.lower() in lower:
            return lower[name.lower()]
    return None


def with_legacy_pmi_keys(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """规范列与旧名互为别名。已有键不覆盖（MONTH 与 month 算两个键）。"""
    out: list[dict[str, Any]] = []
    for row in rows:
        item = dict(row)
        lower = {str(key).lower(): value for key, value in item.items()}
        for canonical, aliases in _RESPONSE_GROUPS:
            value = _ci_lookup(lower, canonical, *aliases)
            if value is None:
                continue
            if canonical not in item:
                item[canonical] = value
            for alias in aliases:
                if alias not in item:
                    item[alias] = value
        out.append(item)
    return out
