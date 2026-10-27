# -*- coding: utf-8 -*-
"""
Tushare 宏观经济 API 路由：/api/v1/tushare/macro/...

4 个端点 / 1 个 skill 分组（C4）：

| 路由               | tushare api  | 时间粒度          | 描述         |
|--------------------|--------------|-------------------|--------------|
| GET  /macro/gdp    | cn_gdp       | 季度（2019Q1）    | 国内生产总值 |
| GET  /macro/sf     | **sf_month** | 月度（YYYYMM）    | 社融增量     |
| GET  /macro/m      | cn_m         | 月度（YYYYMM）    | 货币供应量   |
| GET  /macro/pmi    | cn_pmi       | 月度（YYYYMM）    | 采购经理指数 |

注意：
* 社融接口名 ``sf_month``，不是 ``cn_sf`` 或 ``cn_sf_month``。
* GDP 用季度参数 ``q`` / ``start_q`` / ``end_q``，**与月度参数不同**。
"""
from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, Query

from routes.param_desc import DESC_END_M, DESC_END_Q, DESC_LIMIT, DESC_START_M, DESC_START_Q
import clients.tushare_client_pool as _pool
from core.cn_pmi_fields import (
    CN_PMI_FIELDS_DOC,
    normalize_cn_pmi_fields,
    with_legacy_pmi_keys,
)
from routes.tushare.routes_util import call as _wrap, df_to_records as _df_to_records, err as _err

router = APIRouter(prefix="/api/v1/tushare/macro", tags=["tushare-macro"])

def _need_one(*vals):
    return any(vals)

@router.get("/gdp")
def macro_gdp(
    q: Optional[str] = Query(None, description="季度 e.g. 2019Q1"),
    start_q: Optional[str] = Query(None, description=DESC_START_Q),
    end_q: Optional[str] = Query(None, description=DESC_END_Q),
    fields: Optional[str] = Query(
        None, description="指定字段 e.g. 'quarter,gdp,gdp_yoy'"
    ),
    limit: int = Query(500, ge=1, le=5000, description=DESC_LIMIT),
):
    """国内生产总值（cn_gdp，季度）。"""
    if not _need_one(q, start_q, end_q):
        return _err("q / start_q / end_q 至少提供一个", status=400)
    try:
        df = _wrap(
            "cn_gdp",
            q=q, start_q=start_q, end_q=end_q, fields=fields,
        )
    except _pool.TushareSkillUnavailable as e:
        return _err(str(e))
    rows = _df_to_records(df)[:limit]
    return {"count": len(rows), "items": rows}

@router.get("/sf")
def macro_sf(
    m: Optional[str] = Query(
        None, description="月份 YYYYMM，多个用逗号分隔"
    ),
    start_m: Optional[str] = Query(None, description=DESC_START_M),
    end_m: Optional[str] = Query(None, description=DESC_END_M),
    limit: int = Query(500, ge=1, le=5000, description=DESC_LIMIT),
):
    """社融增量（**sf_month**，月度。注意非 cn_sf）。"""
    if not _need_one(m, start_m, end_m):
        return _err("m / start_m / end_m 至少提供一个", status=400)
    try:
        df = _wrap(
            "sf_month",
            m=m, start_m=start_m, end_m=end_m,
        )
    except _pool.TushareSkillUnavailable as e:
        return _err(str(e))
    rows = _df_to_records(df)[:limit]
    return {"count": len(rows), "items": rows}

@router.get("/m")
def macro_m(
    m: Optional[str] = Query(
        None, description="月度 YYYYMM e.g. 202604（2026 年 4 月）"
    ),
    start_m: Optional[str] = Query(None, description=DESC_START_M),
    end_m: Optional[str] = Query(None, description=DESC_END_M),
    fields: Optional[str] = Query(
        None, description="指定字段 e.g. 'month,m0,m1,m2'"
    ),
    limit: int = Query(500, ge=1, le=5000, description=DESC_LIMIT),
):
    """货币供应量（cn_m，月度）。M0/M1/M2 + 同比环比。"""
    if not _need_one(m, start_m, end_m):
        return _err("m / start_m / end_m 至少提供一个", status=400)
    try:
        df = _wrap(
            "cn_m",
            m=m, start_m=start_m, end_m=end_m, fields=fields,
        )
    except _pool.TushareSkillUnavailable as e:
        return _err(str(e))
    rows = _df_to_records(df)[:limit]
    return {"count": len(rows), "items": rows}

@router.get("/pmi")
def macro_pmi(
    m: Optional[str] = Query(None, description="月度 YYYYMM"),
    start_m: Optional[str] = Query(None, description=DESC_START_M),
    end_m: Optional[str] = Query(None, description=DESC_END_M),
    fields: Optional[str] = Query(
        None,
        description=CN_PMI_FIELDS_DOC,
    ),
    limit: int = Query(500, ge=1, le=5000, description=DESC_LIMIT),
):
    """采购经理指数（cn_pmi，月度）。

    交给上游的 fields 是小写 month,pmi020101,pmi020301,pmi020202。
    旧文档名 pmi010000 / pmi010400 以及大写别名会先改写成这些列。
    """
    if not _need_one(m, start_m, end_m):
        return _err("m / start_m / end_m 至少提供一个", status=400)
    try:
        df = _wrap(
            "cn_pmi",
            m=m,
            start_m=start_m,
            end_m=end_m,
            fields=normalize_cn_pmi_fields(fields),
        )
    except _pool.TushareSkillUnavailable as e:
        return _err(str(e))
    rows = with_legacy_pmi_keys(_df_to_records(df)[:limit])
    return {"count": len(rows), "items": rows}
