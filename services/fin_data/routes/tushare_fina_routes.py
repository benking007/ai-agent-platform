# -*- coding: utf-8 -*-
"""
Tushare A 股·财务 API 路由：/api/v1/tushare/fina/...

11 个端点 / 3 个 skill 分组（B2）：

| 路由                            | tushare api      | ts_code 必填 | 描述                          |
|---------------------------------|------------------|--------------|-------------------------------|
| GET  /fina/income               | income           | ✓           | 利润表                        |
| GET  /fina/balancesheet         | balancesheet     | ✓           | 资产负债表                    |
| GET  /fina/cashflow             | cashflow         | ✓           | 现金流量表                    |
| GET  /fina/audit                | fina_audit       | ✓           | 审计意见                      |
| GET  /fina/indicator            | fina_indicator   | ✓           | 财务指标（ROE/毛利等）        |
| GET  /fina/mainbz               | fina_mainbz      | ✓           | 主营构成（type=P产品/D地区/I行业）|
| GET  /fina/express              | express          | ✓           | 业绩快报                      |
| GET  /fina/forecast             | forecast         | (二选一)    | 业绩预告（type=预增/预减...）  |
| GET  /fina/dividend             | dividend         | 任选        | 分红送股（5 个时间过滤至少一个）|
| GET  /fina/share-float          | share_float      | 任选        | 限售股解禁                    |
| GET  /fina/repurchase           | repurchase       | 任选        | 股票回购                      |
| GET  /fina/pledge-detail        | pledge_detail    | ✓           | 股权质押明细                  |
| GET  /fina/pledge-stat          | pledge_stat      | 任选        | 股权质押统计                  |
| GET  /fina/holdernumber         | stk_holdernumber | ✓           | 股东户数                      |

三大表共有 ``report_type`` / ``comp_type`` 透传；cashflow 多 ``is_calc``。
"""
from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, Query

import clients.tushare_client_pool as _pool
from routes.tushare.routes_util import call as _wrap, df_to_records as _df_to_records, err as _err

router = APIRouter(prefix="/api/v1/tushare/fina", tags=["tushare-fina"])


# ---------------------------------------------------------------------------
# fina-statement skill: 三大表 + 审计
# ---------------------------------------------------------------------------

def _statement(api_name: str, **kwargs):
    """Three-statement helper. ts_code 必填由 FastAPI Query(...) 强制。"""
    try:
        df = _wrap(api_name, **kwargs)
    except _pool.TushareSkillUnavailable as e:
        return _err(str(e))
    return df


@router.get("/income")
def fina_income(
    ts_code: str = Query(..., description="股票代码（必填）"),
    ann_date: Optional[str] = Query(None, description="公告日 YYYYMMDD"),
    f_ann_date: Optional[str] = Query(None, description="实际公告日"),
    start_date: Optional[str] = Query(None),
    end_date: Optional[str] = Query(None),
    period: Optional[str] = Query(None, description="报告期 e.g. 20251231"),
    report_type: Optional[str] = Query(None, description="参考 Tushare 文档"),
    comp_type: Optional[str] = Query(None, description="1工商业 2银行 3保险 4证券"),
    fields: Optional[str] = Query(None),
    limit: int = Query(500, ge=1, le=5000),
):
    """利润表（income）。"""
    df = _statement(
        "income",
        ts_code=ts_code, ann_date=ann_date, f_ann_date=f_ann_date,
        start_date=start_date, end_date=end_date, period=period,
        report_type=report_type, comp_type=comp_type, fields=fields,
    )
    if hasattr(df, "status_code"):
        return df
    rows = _df_to_records(df)[:limit]
    return {"count": len(rows), "items": rows}


@router.get("/balancesheet")
def fina_balancesheet(
    ts_code: str = Query(..., description="股票代码（必填）"),
    ann_date: Optional[str] = Query(None),
    start_date: Optional[str] = Query(None),
    end_date: Optional[str] = Query(None),
    period: Optional[str] = Query(None),
    report_type: Optional[str] = Query(None),
    comp_type: Optional[str] = Query(None),
    fields: Optional[str] = Query(None),
    limit: int = Query(500, ge=1, le=5000),
):
    """资产负债表（balancesheet）。"""
    df = _statement(
        "balancesheet",
        ts_code=ts_code, ann_date=ann_date,
        start_date=start_date, end_date=end_date, period=period,
        report_type=report_type, comp_type=comp_type, fields=fields,
    )
    if hasattr(df, "status_code"):
        return df
    rows = _df_to_records(df)[:limit]
    return {"count": len(rows), "items": rows}


@router.get("/cashflow")
def fina_cashflow(
    ts_code: str = Query(..., description="股票代码（必填）"),
    ann_date: Optional[str] = Query(None),
    f_ann_date: Optional[str] = Query(None),
    start_date: Optional[str] = Query(None),
    end_date: Optional[str] = Query(None),
    period: Optional[str] = Query(None),
    report_type: Optional[str] = Query(None),
    comp_type: Optional[str] = Query(None),
    is_calc: Optional[int] = Query(None, description="是否计算报表"),
    fields: Optional[str] = Query(None),
    limit: int = Query(500, ge=1, le=5000),
):
    """现金流量表（cashflow）。"""
    df = _statement(
        "cashflow",
        ts_code=ts_code, ann_date=ann_date, f_ann_date=f_ann_date,
        start_date=start_date, end_date=end_date, period=period,
        report_type=report_type, comp_type=comp_type, is_calc=is_calc,
        fields=fields,
    )
    if hasattr(df, "status_code"):
        return df
    rows = _df_to_records(df)[:limit]
    return {"count": len(rows), "items": rows}


@router.get("/audit")
def fina_audit_route(
    ts_code: str = Query(..., description="股票代码（必填）"),
    ann_date: Optional[str] = Query(None),
    start_date: Optional[str] = Query(None),
    end_date: Optional[str] = Query(None),
    period: Optional[str] = Query(None),
    limit: int = Query(500, ge=1, le=2000),
):
    """财务审计意见（fina_audit）。"""
    df = _statement(
        "fina_audit",
        ts_code=ts_code, ann_date=ann_date,
        start_date=start_date, end_date=end_date, period=period,
    )
    if hasattr(df, "status_code"):
        return df
    rows = _df_to_records(df)[:limit]
    return {"count": len(rows), "items": rows}


# ---------------------------------------------------------------------------
# fina-indicator skill: 财务指标 / 主营构成 / 业绩快报 / 业绩预告
# ---------------------------------------------------------------------------

@router.get("/indicator")
def fina_indicator_route(
    ts_code: str = Query(..., description="股票代码（必填）"),
    ann_date: Optional[str] = Query(None),
    start_date: Optional[str] = Query(None),
    end_date: Optional[str] = Query(None),
    period: Optional[str] = Query(None),
    fields: Optional[str] = Query(None),
    limit: int = Query(500, ge=1, le=5000),
):
    """财务指标数据（fina_indicator）：ROE / 毛利率 / 净利率 / 资产负债率等。

    本端点接入 data_mirror 读穿透：单 ts_code + 无 ann_date/period/fields 时
    优先查 mirror_a_fina_indicator（精简 30 个核心字段，end_date 主键）。
    fields/ann_date/period 任一非空 → 直透上游（精简列覆盖不全或语义不一致）。
    """
    from data_mirror import MIRROR_ENABLED, get_or_fetch
    if (MIRROR_ENABLED and ts_code and "," not in ts_code
            and not ann_date and not period and not fields):
        try:
            rows = get_or_fetch("a_fina_indicator", ts_code,
                                start_date=start_date,
                                end_date=end_date,
                                limit=limit)
            return {"count": len(rows), "items": rows, "_mirror": "a_fina_indicator"}
        except Exception:
            pass

    df = _statement(
        "fina_indicator",
        ts_code=ts_code, ann_date=ann_date,
        start_date=start_date, end_date=end_date, period=period,
        fields=fields,
    )
    if hasattr(df, "status_code"):
        return df
    rows = _df_to_records(df)[:limit]
    return {"count": len(rows), "items": rows}


@router.get("/mainbz")
def fina_mainbz(
    ts_code: str = Query(..., description="股票代码（必填）"),
    period: Optional[str] = Query(None),
    type: Optional[str] = Query(None, description="P按产品 / D按地区 / I按行业"),
    start_date: Optional[str] = Query(None),
    end_date: Optional[str] = Query(None),
    limit: int = Query(500, ge=1, le=5000),
):
    """主营业务构成（fina_mainbz）。"""
    df = _statement(
        "fina_mainbz",
        ts_code=ts_code, period=period, type=type,
        start_date=start_date, end_date=end_date,
    )
    if hasattr(df, "status_code"):
        return df
    rows = _df_to_records(df)[:limit]
    return {"count": len(rows), "items": rows}


@router.get("/express")
def fina_express(
    ts_code: str = Query(..., description="股票代码（必填）"),
    ann_date: Optional[str] = Query(None),
    start_date: Optional[str] = Query(None),
    end_date: Optional[str] = Query(None),
    period: Optional[str] = Query(None),
    limit: int = Query(500, ge=1, le=5000),
):
    """业绩快报（express）。"""
    df = _statement(
        "express",
        ts_code=ts_code, ann_date=ann_date,
        start_date=start_date, end_date=end_date, period=period,
    )
    if hasattr(df, "status_code"):
        return df
    rows = _df_to_records(df)[:limit]
    return {"count": len(rows), "items": rows}


@router.get("/disclosure-date")
def fina_disclosure_date(
    ts_code: Optional[str] = Query(None, description="股票代码"),
    end_date: Optional[str] = Query(None, description="财报截止日（如 20251231）"),
    pre_date: Optional[str] = Query(None, description="预约披露日"),
    actual_date: Optional[str] = Query(None, description="实际披露日"),
    limit: int = Query(500, ge=1, le=5000),
):
    """财报披露计划（disclosure_date）—— 预约披露日 / 修订披露日 / 实际披露日。

    Tushare 字段：ts_code, ann_date, end_date, pre_date, actual_date, modify_date。
    可用于「下周哪些股票要披露财报」的事件日历。
    至少提供 ts_code 或 end_date 之一。
    """
    if not ts_code and not end_date:
        return _err("ts_code 与 end_date 至少提供一个", status=400)
    try:
        df = _wrap(
            "disclosure_date",
            ts_code=ts_code, end_date=end_date,
            pre_date=pre_date, actual_date=actual_date,
        )
    except _pool.TushareSkillUnavailable as e:
        return _err(str(e))
    rows = _df_to_records(df)[:limit]
    return {"count": len(rows), "items": rows}


@router.get("/forecast")
def fina_forecast(
    ts_code: Optional[str] = Query(None),
    ann_date: Optional[str] = Query(None),
    start_date: Optional[str] = Query(None),
    end_date: Optional[str] = Query(None),
    period: Optional[str] = Query(None),
    type: Optional[str] = Query(
        None,
        description="预告类型：预增 / 预减 / 扭亏 / 首亏 / 续亏 / 续盈 / 略增 / 略减",
    ),
    limit: int = Query(500, ge=1, le=5000),
):
    """业绩预告（forecast）。`ts_code` 与 `ann_date` 二选一。"""
    if not ts_code and not ann_date:
        return _err("ts_code 与 ann_date 至少提供一个", status=400)
    try:
        df = _wrap(
            "forecast",
            ts_code=ts_code, ann_date=ann_date,
            start_date=start_date, end_date=end_date, period=period, type=type,
        )
    except _pool.TushareSkillUnavailable as e:
        return _err(str(e))
    rows = _df_to_records(df)[:limit]
    return {"count": len(rows), "items": rows}


# ---------------------------------------------------------------------------
# fina-event skill: 分红送股 / 限售解禁 / 股票回购
# ---------------------------------------------------------------------------

@router.get("/dividend")
def fina_dividend(
    ts_code: Optional[str] = Query(None),
    ann_date: Optional[str] = Query(None, description="公告日"),
    record_date: Optional[str] = Query(None, description="股权登记日"),
    ex_date: Optional[str] = Query(None, description="除权除息日"),
    imp_ann_date: Optional[str] = Query(None, description="实施公告日"),
    limit: int = Query(500, ge=1, le=5000),
):
    """分红送股（dividend）。5 个过滤项至少给一个。"""
    if not any([ts_code, ann_date, record_date, ex_date, imp_ann_date]):
        return _err(
            "ts_code / ann_date / record_date / ex_date / imp_ann_date "
            "至少提供一个",
            status=400,
        )
    try:
        df = _wrap(
            "dividend",
            ts_code=ts_code, ann_date=ann_date,
            record_date=record_date, ex_date=ex_date,
            imp_ann_date=imp_ann_date,
        )
    except _pool.TushareSkillUnavailable as e:
        return _err(str(e))
    rows = _df_to_records(df)[:limit]
    return {"count": len(rows), "items": rows}


@router.get("/share-float")
def fina_share_float(
    ts_code: Optional[str] = Query(None),
    ann_date: Optional[str] = Query(None),
    float_date: Optional[str] = Query(None, description="解禁日期"),
    start_date: Optional[str] = Query(None),
    end_date: Optional[str] = Query(None),
    limit: int = Query(500, ge=1, le=5000),
):
    """限售股解禁（share_float）。"""
    if not any([ts_code, ann_date, float_date, start_date, end_date]):
        return _err(
            "ts_code / ann_date / float_date / start_date / end_date "
            "至少提供一个",
            status=400,
        )
    try:
        df = _wrap(
            "share_float",
            ts_code=ts_code, ann_date=ann_date, float_date=float_date,
            start_date=start_date, end_date=end_date,
        )
    except _pool.TushareSkillUnavailable as e:
        return _err(str(e))
    rows = _df_to_records(df)[:limit]
    return {"count": len(rows), "items": rows}


@router.get("/repurchase")
def fina_repurchase(
    ann_date: Optional[str] = Query(None),
    start_date: Optional[str] = Query(None),
    end_date: Optional[str] = Query(None),
    limit: int = Query(500, ge=1, le=2000),
):
    """股票回购（repurchase）。Tushare 默认单次 2000 条；不填会返默认 2000。"""
    try:
        df = _wrap(
            "repurchase",
            ann_date=ann_date, start_date=start_date, end_date=end_date,
        )
    except _pool.TushareSkillUnavailable as e:
        return _err(str(e))
    rows = _df_to_records(df)[:limit]
    return {"count": len(rows), "items": rows}


@router.get("/pledge-detail")
def fina_pledge_detail(
    ts_code: str = Query(..., description="股票代码（必填）"),
    limit: int = Query(500, ge=1, le=5000),
):
    """股权质押明细（pledge_detail）。"""
    try:
        df = _wrap("pledge_detail", ts_code=ts_code)
    except _pool.TushareSkillUnavailable as e:
        return _err(str(e))
    rows = _df_to_records(df)[:limit]
    return {"count": len(rows), "items": rows}


@router.get("/pledge-stat")
def fina_pledge_stat(
    ts_code: Optional[str] = Query(None),
    end_date: Optional[str] = Query(None, description="截止日 YYYYMMDD"),
    limit: int = Query(500, ge=1, le=5000),
):
    """股权质押统计（pledge_stat）。任选过滤。"""
    try:
        df = _wrap(
            "pledge_stat",
            ts_code=ts_code, end_date=end_date,
        )
    except _pool.TushareSkillUnavailable as e:
        return _err(str(e))
    rows = _df_to_records(df)[:limit]
    return {"count": len(rows), "items": rows}


@router.get("/holdernumber")
def fina_holdernumber(
    ts_code: str = Query(..., description="股票代码（必填）"),
    enddate: Optional[str] = Query(None, description="截止日期 YYYYMMDD"),
    start_date: Optional[str] = Query(None),
    end_date: Optional[str] = Query(None),
    fields: Optional[str] = Query(None),
    limit: int = Query(500, ge=1, le=5000),
):
    """股东户数（stk_holdernumber）。"""
    try:
        df = _wrap(
            "stk_holdernumber",
            ts_code=ts_code,
            enddate=enddate,
            start_date=start_date,
            end_date=end_date,
            fields=fields,
        )
    except _pool.TushareSkillUnavailable as e:
        return _err(str(e))
    rows = _df_to_records(df)[:limit]
    return {"count": len(rows), "items": rows}
