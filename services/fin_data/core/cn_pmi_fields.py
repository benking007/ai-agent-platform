# -*- coding: utf-8 -*-
"""cn_pmi 列名合约。

上游 ``fields`` 只接受小写。入库代码与 ``core.macro_store`` 一致：官方制造业
PMI 是 ``pmi020101``（不是旧文档 ``pmi010000``），生产指数 ``pmi020301``，
新订单 ``pmi020202``，月份 ``month``。没有 mirror_/market_ PMI 宽表。

Tushare 响应列经常是大写（``MONTH`` / ``PMI020101``），读取时大小写不敏感。
``fields=`` 若原样带上这些大写名，线上路径会列名不匹配。请求里的旧名和大写
别名会先改写成小写再交给上游。

响应里补上友好大写名和旧键，只在该键缺失时回填，两边同时存在则保持原值。
"""
from __future__ import annotations

from typing import Any

CN_PMI_MONTH = "month"
CN_PMI_MANUFACTURING = "pmi020101"
CN_PMI_PRODUCTION = "pmi020301"
CN_PMI_NEW_ORDERS = "pmi020202"

CANONICAL_COLUMNS: tuple[str, ...] = (
    CN_PMI_MONTH,
    CN_PMI_MANUFACTURING,
    CN_PMI_PRODUCTION,
    CN_PMI_NEW_ORDERS,
)
DEFAULT_CN_PMI_FIELDS = ",".join(CANONICAL_COLUMNS)
CN_PMI_FIELDS_DOC = (
    "指定字段，默认 month,pmi020101,pmi020301,pmi020202；"
    "旧名 pmi010000→pmi020101，pmi010400→pmi020301"
)

# 文档/示例里还在教的旧名，以及响应列的大写写法。键一律小写，值是上游 fields。
_ALIASES = {
    "month": CN_PMI_MONTH,
    "pmi010000": CN_PMI_MANUFACTURING,
    "pmi010400": CN_PMI_PRODUCTION,
    "pmi020101": CN_PMI_MANUFACTURING,
    "pmi020301": CN_PMI_PRODUCTION,
    "pmi020202": CN_PMI_NEW_ORDERS,
}

# 响应回填：canonical（小写上游名）优先；友好大写名和旧键只在缺失时补上。
_RESPONSE_GROUPS: tuple[tuple[str, tuple[str, ...]], ...] = (
    (
        CN_PMI_MANUFACTURING,
        ("PMI020101", "pmi010000", "PMI010000"),
    ),
    (
        CN_PMI_PRODUCTION,
        ("PMI020301", "pmi010400", "PMI010400"),
    ),
    (CN_PMI_NEW_ORDERS, ("PMI020202",)),
    (CN_PMI_MONTH, ("MONTH",)),
)


def normalize_cn_pmi_fields(fields: str | None) -> str:
    """空 fields 用小写上游列；已知旧名/大写别名改写成规范列，未知列也转小写。"""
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
        column = _ALIASES.get(key) or known.get(key) or key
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
