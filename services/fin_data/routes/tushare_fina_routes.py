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

import json
import os
from datetime import date, datetime
from typing import Any, Optional

from fastapi import APIRouter, Query

from routes.param_desc import (
    DESC_ANN_DATE,
    DESC_COMP_TYPE,
    DESC_END_DATE,
    DESC_FIELDS,
    DESC_F_ANN_DATE,
    DESC_LIMIT,
    DESC_PERIOD,
    DESC_REPORT_TYPE,
    DESC_START_DATE,
)
import clients.tushare_client_pool as _pool
from core.db import get_connection as _local_get_connection
from routes.tushare.routes_util import call as _wrap
from routes.tushare.routes_util import df_to_records as _df_to_records
from routes.tushare.routes_util import err as _err

router = APIRouter(prefix="/api/v1/tushare/fina", tags=["tushare-fina"])

FINA_LOCAL_ENABLED = os.environ.get("FIN_DATA_FINA_LOCAL_ENABLED", "1") == "1"
_LOCAL_METADATA_COLUMNS = {
    "id",
    "instrument_id",
    "statement_type",
    "items_json",
    "raw_json",
    "cached_at",
    "collected_at",
}
_LOCAL_DATE_COLUMNS = {
    "ann_date",
    "f_ann_date",
    "end_date",
    "record_date",
    "ex_date",
    "imp_ann_date",
    "pay_date",
    "div_listdate",
    "float_date",
    "exp_date",
    "completion_date",
}

def _local_row_dict(row: Any) -> dict[str, Any]:
    if isinstance(row, dict):
        return dict(row)
    keys = getattr(row, "keys", None)
    if callable(keys):
        return {key: row[key] for key in keys()}
    return dict(row)

def _local_compact_date(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, (date, datetime)):
        return value.strftime("%Y%m%d")
    digits = "".join(ch for ch in str(value).strip() if ch.isdigit())
    return digits[:8] if len(digits) >= 8 else None

def _local_iso_date(value: str | None) -> str | None:
    compact = _local_compact_date(value)
    if compact is None:
        return None
    return f"{compact[:4]}-{compact[4:6]}-{compact[6:8]}"

def _local_instrument_id(ts_code: str | None) -> int | None:
    if not ts_code or "," in ts_code:
        return None
    code = ts_code.split(".", 1)[0].strip()
    return int(code) if code.isdigit() else None

def _local_payload(row: Any) -> dict[str, Any]:
    """还原抓取时保存的 Tushare 原始字段，并补充本地核心列。"""
    db_row = _local_row_dict(row)
    payload: dict[str, Any] = {}
    raw = db_row.get("items_json") or db_row.get("raw_json")
    if isinstance(raw, bytes):
        raw = raw.decode("utf-8", errors="replace")
    if isinstance(raw, str):
        try:
            decoded = json.loads(raw)
        except (TypeError, ValueError):
            decoded = None
        if isinstance(decoded, dict):
            payload.update(decoded)
    elif isinstance(raw, dict):
        payload.update(raw)

    for key, value in db_row.items():
        if key not in _LOCAL_METADATA_COLUMNS and key not in payload:
            payload[key] = value
    for key in _LOCAL_DATE_COLUMNS:
        if key in payload and payload[key] is not None:
            payload[key] = _local_compact_date(payload[key])
    return payload

def _local_project_fields(rows: list[dict[str, Any]], fields: str | None) -> list[dict[str, Any]]:
    if not fields:
        return rows
    requested = [field.strip() for field in fields.split(",") if field.strip()]
    if not requested:
        return rows
    return [{field: row.get(field) for field in requested} for row in rows]

def _local_query_statement(
    api_name: str,
    *,
    ts_code: str,
    ann_date: str | None = None,
    start_date: str | None = None,
    end_date: str | None = None,
    period: str | None = None,
    report_type: str | None = None,
    comp_type: str | None = None,
    limit: int = 500,
) -> list[dict[str, Any]]:
    statement_type = {"income": "income", "balancesheet": "bs", "cashflow": "cf"}[api_name]
    instrument_id = _local_instrument_id(ts_code)
    if instrument_id is None:
        return []
    conditions = ["instrument_id = ?", "statement_type = ?"]
    params: list[Any] = [instrument_id, statement_type]
    if period:
        conditions.append("end_date = ?")
        params.append(_local_iso_date(period))
    if ann_date:
        conditions.append("ann_date = ?")
        params.append(_local_iso_date(ann_date))
    if start_date:
        conditions.append("ann_date >= ?")
        params.append(_local_iso_date(start_date))
    if end_date:
        conditions.append("ann_date <= ?")
        params.append(_local_iso_date(end_date))
    if report_type:
        conditions.append("report_type = ?")
        params.append(report_type)

    connection = _local_get_connection()
    try:
        rows = connection.execute(
            "SELECT * FROM fundamental_financial_statement "
            f"WHERE {' AND '.join(conditions)} "
            "ORDER BY ann_date DESC, end_date DESC LIMIT ?",
            (*params, max(1, int(limit))),
        ).fetchall()
    finally:
        connection.close()

    result = []
    for row in rows or []:
        payload = _local_payload(row)
        if comp_type and payload.get("comp_type") != comp_type:
            continue
        result.append(payload)
    return result[: max(1, int(limit))]

def _local_query_event(
    event_type: str,
    *,
    ts_code: str | None = None,
    ann_date: str | None = None,
    record_date: str | None = None,
    ex_date: str | None = None,
    imp_ann_date: str | None = None,
    float_date: str | None = None,
    start_date: str | None = None,
    end_date: str | None = None,
    limit: int = 500,
) -> list[dict[str, Any]]:
    tables = {
        "dividend": "fina_dividend",
        "repurchase": "fina_repurchase",
        "share_float": "fina_share_float",
    }
    table = tables[event_type]
    conditions: list[str] = []
    params: list[Any] = []
    if ts_code:
        if "," in ts_code:
            return []
        conditions.append("ts_code = ?")
        params.append(ts_code)

    if ann_date:
        conditions.append("ann_date = ?")
        params.append(_local_iso_date(ann_date))
    if event_type == "dividend":
        for column, value in (
            ("record_date", record_date),
            ("ex_date", ex_date),
            ("imp_ann_date", imp_ann_date),
        ):
            if value:
                conditions.append(f"{column} = ?")
                params.append(_local_iso_date(value))
    elif event_type == "share_float":
        if float_date:
            conditions.append("float_date = ?")
            params.append(_local_iso_date(float_date))
        if start_date:
            conditions.append("float_date >= ?")
            params.append(_local_iso_date(start_date))
        if end_date:
            conditions.append("float_date <= ?")
            params.append(_local_iso_date(end_date))
    else:
        if start_date:
            conditions.append("ann_date >= ?")
            params.append(_local_iso_date(start_date))
        if end_date:
            conditions.append("ann_date <= ?")
            params.append(_local_iso_date(end_date))

    where = f" WHERE {' AND '.join(conditions)}" if conditions else ""
    order = "ann_date DESC, end_date DESC" if event_type == "dividend" else "ann_date DESC"
    if event_type == "share_float":
        order = "float_date DESC, ann_date DESC"
    connection = _local_get_connection()
    try:
        rows = connection.execute(
            f"SELECT * FROM {table}{where} ORDER BY {order} LIMIT ?",
            (*params, max(1, int(limit))),
        ).fetchall()
    finally:
        connection.close()
    return [_local_payload(row) for row in rows or []]

def _local_response(rows: list[dict[str, Any]], fields: str | None = None) -> dict[str, Any] | None:
    if not rows:
        return None
    items = _local_project_fields(rows, fields)
    return {"count": len(items), "items": items, "source": "local"}

def _try_local_statement(
    api_name: str,
    *,
    ts_code: str,
    ann_date: str | None = None,
    f_ann_date: str | None = None,
    start_date: str | None = None,
    end_date: str | None = None,
    period: str | None = None,
    report_type: str | None = None,
    comp_type: str | None = None,
    fields: str | None = None,
    limit: int = 500,
) -> dict[str, Any] | None:
    if not FINA_LOCAL_ENABLED or not ts_code or "," in ts_code or f_ann_date:
        return None
    try:
        rows = _local_query_statement(
            api_name,
            ts_code=ts_code,
            ann_date=ann_date,
            start_date=start_date,
            end_date=end_date,
            period=period,
            report_type=report_type,
            comp_type=comp_type,
            limit=limit,
        )
    except Exception:  # noqa: BLE001  # local mirror failures fall back upstream
        return None
    return _local_response(rows, fields)

def _try_local_event(
    event_type: str,
    *,
    ts_code: str | None = None,
    ann_date: str | None = None,
    record_date: str | None = None,
    ex_date: str | None = None,
    imp_ann_date: str | None = None,
    float_date: str | None = None,
    start_date: str | None = None,
    end_date: str | None = None,
    limit: int = 500,
) -> dict[str, Any] | None:
    if not FINA_LOCAL_ENABLED or (ts_code and "," in ts_code):
        return None
    try:
        rows = _local_query_event(
            event_type,
            ts_code=ts_code,
            ann_date=ann_date,
            record_date=record_date,
            ex_date=ex_date,
            imp_ann_date=imp_ann_date,
            float_date=float_date,
            start_date=start_date,
            end_date=end_date,
            limit=limit,
        )
    except Exception:  # noqa: BLE001  # local mirror failures fall back upstream
        return None
    return _local_response(rows)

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

def _mirror_statement(api_name: str, rows: list[dict[str, Any]]) -> None:
    """按需镜像：三大表查询未命中本地时，把上游结果幂等落库（单股）。"""
    try:
        from crawl.crawl_financial_statement import persist_statement_items

        persist_statement_items(api_name, rows)
    except Exception:  # noqa: BLE001 - 落库失败不影响查询返回
        pass

@router.get("/income")
def fina_income(
    ts_code: str = Query(..., description="股票代码（必填）"),
    ann_date: Optional[str] = Query(None, description="公告日 YYYYMMDD"),
    f_ann_date: Optional[str] = Query(None, description="实际公告日"),
    start_date: Optional[str] = Query(None, description=DESC_START_DATE),
    end_date: Optional[str] = Query(None, description=DESC_END_DATE),
    period: Optional[str] = Query(None, description="报告期 e.g. 20251231"),
    report_type: Optional[str] = Query(None, description="参考 Tushare 文档"),
    comp_type: Optional[str] = Query(None, description="1工商业 2银行 3保险 4证券"),
    fields: Optional[str] = Query(None, description=DESC_FIELDS),
    limit: int = Query(500, ge=1, le=5000, description=DESC_LIMIT),
):
    """利润表（income）。"""
    local = _try_local_statement(
        "income",
        ts_code=ts_code,
        ann_date=ann_date,
        f_ann_date=f_ann_date,
        start_date=start_date,
        end_date=end_date,
        period=period,
        report_type=report_type,
        comp_type=comp_type,
        fields=fields,
        limit=limit,
    )
    if local is not None:
        return local
    df = _statement(
        "income",
        ts_code=ts_code, ann_date=ann_date, f_ann_date=f_ann_date,
        start_date=start_date, end_date=end_date, period=period,
        report_type=report_type, comp_type=comp_type, fields=fields,
    )
    if hasattr(df, "status_code"):
        return df
    rows = _df_to_records(df)[:limit]
    _mirror_statement("income", rows)
    return {"count": len(rows), "items": rows}

@router.get("/balancesheet")
def fina_balancesheet(
    ts_code: str = Query(..., description="股票代码（必填）"),
    ann_date: Optional[str] = Query(None, description=DESC_ANN_DATE),
    start_date: Optional[str] = Query(None, description=DESC_START_DATE),
    end_date: Optional[str] = Query(None, description=DESC_END_DATE),
    period: Optional[str] = Query(None, description=DESC_PERIOD),
    report_type: Optional[str] = Query(None, description=DESC_REPORT_TYPE),
    comp_type: Optional[str] = Query(None, description=DESC_COMP_TYPE),
    fields: Optional[str] = Query(None, description=DESC_FIELDS),
    limit: int = Query(500, ge=1, le=5000, description=DESC_LIMIT),
):
    """资产负债表（balancesheet）。"""
    local = _try_local_statement(
        "balancesheet",
        ts_code=ts_code,
        ann_date=ann_date,
        start_date=start_date,
        end_date=end_date,
        period=period,
        report_type=report_type,
        comp_type=comp_type,
        fields=fields,
        limit=limit,
    )
    if local is not None:
        return local
    df = _statement(
        "balancesheet",
        ts_code=ts_code, ann_date=ann_date,
        start_date=start_date, end_date=end_date, period=period,
        report_type=report_type, comp_type=comp_type, fields=fields,
    )
    if hasattr(df, "status_code"):
        return df
    rows = _df_to_records(df)[:limit]
    _mirror_statement("balancesheet", rows)
    return {"count": len(rows), "items": rows}

@router.get("/cashflow")
def fina_cashflow(
    ts_code: str = Query(..., description="股票代码（必填）"),
    ann_date: Optional[str] = Query(None, description=DESC_ANN_DATE),
    f_ann_date: Optional[str] = Query(None, description=DESC_F_ANN_DATE),
    start_date: Optional[str] = Query(None, description=DESC_START_DATE),
    end_date: Optional[str] = Query(None, description=DESC_END_DATE),
    period: Optional[str] = Query(None, description=DESC_PERIOD),
    report_type: Optional[str] = Query(None, description=DESC_REPORT_TYPE),
    comp_type: Optional[str] = Query(None, description=DESC_COMP_TYPE),
    is_calc: Optional[int] = Query(None, description="是否计算报表"),
    fields: Optional[str] = Query(None, description=DESC_FIELDS),
    limit: int = Query(500, ge=1, le=5000, description=DESC_LIMIT),
):
    """现金流量表（cashflow）。"""
    local = None
    if is_calc is None:
        local = _try_local_statement(
            "cashflow",
            ts_code=ts_code,
            ann_date=ann_date,
            f_ann_date=f_ann_date,
            start_date=start_date,
            end_date=end_date,
            period=period,
            report_type=report_type,
            comp_type=comp_type,
            fields=fields,
            limit=limit,
        )
    if local is not None:
        return local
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
    _mirror_statement("cashflow", rows)
    return {"count": len(rows), "items": rows}

@router.get("/audit")
def fina_audit_route(
    ts_code: str = Query(..., description="股票代码（必填）"),
    ann_date: Optional[str] = Query(None, description=DESC_ANN_DATE),
    start_date: Optional[str] = Query(None, description=DESC_START_DATE),
    end_date: Optional[str] = Query(None, description=DESC_END_DATE),
    period: Optional[str] = Query(None, description=DESC_PERIOD),
    limit: int = Query(500, ge=1, le=2000, description=DESC_LIMIT),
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
    ann_date: Optional[str] = Query(None, description=DESC_ANN_DATE),
    start_date: Optional[str] = Query(None, description=DESC_START_DATE),
    end_date: Optional[str] = Query(None, description=DESC_END_DATE),
    period: Optional[str] = Query(None, description=DESC_PERIOD),
    fields: Optional[str] = Query(None, description=DESC_FIELDS),
    limit: int = Query(500, ge=1, le=5000, description=DESC_LIMIT),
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
                                limit=limit,
                                path="routes.fina.indicator")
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
    period: Optional[str] = Query(None, description=DESC_PERIOD),
    type: Optional[str] = Query(None, description="P按产品 / D按地区 / I按行业"),
    start_date: Optional[str] = Query(None, description=DESC_START_DATE),
    end_date: Optional[str] = Query(None, description=DESC_END_DATE),
    limit: int = Query(500, ge=1, le=5000, description=DESC_LIMIT),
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
    ann_date: Optional[str] = Query(None, description=DESC_ANN_DATE),
    start_date: Optional[str] = Query(None, description=DESC_START_DATE),
    end_date: Optional[str] = Query(None, description=DESC_END_DATE),
    period: Optional[str] = Query(None, description=DESC_PERIOD),
    limit: int = Query(500, ge=1, le=5000, description=DESC_LIMIT),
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
    limit: int = Query(500, ge=1, le=5000, description=DESC_LIMIT),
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
    ts_code: Optional[str] = Query(None, description="A股TS代码（如 000001.SZ）；注意参数名是 ts_code，不是 symbol；ts_code 与 ann_date 至少提供一个"),
    ann_date: Optional[str] = Query(None, description=DESC_ANN_DATE),
    start_date: Optional[str] = Query(None, description=DESC_START_DATE),
    end_date: Optional[str] = Query(None, description=DESC_END_DATE),
    period: Optional[str] = Query(None, description=DESC_PERIOD),
    type: Optional[str] = Query(
        None,
        description="预告类型：预增 / 预减 / 扭亏 / 首亏 / 续亏 / 续盈 / 略增 / 略减",
    ),
    limit: int = Query(500, ge=1, le=5000, description=DESC_LIMIT),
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
    ts_code: Optional[str] = Query(None, description="A股TS代码（如 000001.SZ）；注意参数名是 ts_code，不是 symbol；ts_code / ann_date / record_date / ex_date / imp_ann_date 至少提供一个"),
    ann_date: Optional[str] = Query(None, description="公告日"),
    record_date: Optional[str] = Query(None, description="股权登记日"),
    ex_date: Optional[str] = Query(None, description="除权除息日"),
    imp_ann_date: Optional[str] = Query(None, description="实施公告日"),
    limit: int = Query(500, ge=1, le=5000, description=DESC_LIMIT),
):
    """分红送股（dividend）。5 个过滤项至少给一个。"""
    if not any([ts_code, ann_date, record_date, ex_date, imp_ann_date]):
        return _err(
            "ts_code / ann_date / record_date / ex_date / imp_ann_date "
            "至少提供一个",
            status=400,
        )
    local = _try_local_event(
        "dividend",
        ts_code=ts_code,
        ann_date=ann_date,
        record_date=record_date,
        ex_date=ex_date,
        imp_ann_date=imp_ann_date,
        limit=limit,
    )
    if local is not None:
        return local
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
    ts_code: Optional[str] = Query(None, description="A股TS代码（如 000001.SZ）；注意参数名是 ts_code，不是 symbol；ts_code / ann_date / float_date / start_date / end_date 至少提供一个"),
    ann_date: Optional[str] = Query(None, description=DESC_ANN_DATE),
    float_date: Optional[str] = Query(None, description="解禁日期"),
    start_date: Optional[str] = Query(None, description=DESC_START_DATE),
    end_date: Optional[str] = Query(None, description=DESC_END_DATE),
    limit: int = Query(500, ge=1, le=5000, description=DESC_LIMIT),
):
    """限售股解禁（share_float）。"""
    if not any([ts_code, ann_date, float_date, start_date, end_date]):
        return _err(
            "ts_code / ann_date / float_date / start_date / end_date "
            "至少提供一个",
            status=400,
        )
    local = _try_local_event(
        "share_float",
        ts_code=ts_code,
        ann_date=ann_date,
        float_date=float_date,
        start_date=start_date,
        end_date=end_date,
        limit=limit,
    )
    if local is not None:
        return local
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
    ann_date: Optional[str] = Query(None, description=DESC_ANN_DATE),
    start_date: Optional[str] = Query(None, description=DESC_START_DATE),
    end_date: Optional[str] = Query(None, description=DESC_END_DATE),
    limit: int = Query(500, ge=1, le=2000, description=DESC_LIMIT),
):
    """股票回购（repurchase）。Tushare 默认单次 2000 条；不填会返默认 2000。"""
    local = _try_local_event(
        "repurchase",
        ann_date=ann_date,
        start_date=start_date,
        end_date=end_date,
        limit=limit,
    )
    if local is not None:
        return local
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
    limit: int = Query(500, ge=1, le=5000, description=DESC_LIMIT),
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
    ts_code: Optional[str] = Query(None, description="A股TS代码（如 000001.SZ）；注意参数名是 ts_code，不是 symbol"),
    end_date: Optional[str] = Query(None, description="截止日 YYYYMMDD"),
    limit: int = Query(500, ge=1, le=5000, description=DESC_LIMIT),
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

@router.get("/bank-indicator")
def fina_bank_indicator(
    ts_code: str = Query(..., description="A股代码，如 600036 或 600036.SH"),
    limit: int = Query(8, ge=1, le=40, description=DESC_LIMIT),
):
    """银行专项：净息差 / 不良率 / 拨备覆盖率 / 核心一级资本充足率。

    来源是东方财富 F10 主要指标（ZYZBAjaxNew），不是 Tushare。
    非银行或源未披露时 ``items`` 为空，不补估算值。
    """
    from clients.eastmoney_bank_indicator import fetch_bank_indicator

    try:
        rows = fetch_bank_indicator(ts_code)
    except Exception as exc:  # noqa: BLE001 - surface a sanitized upstream failure
        return _err(f"bank indicator unavailable: {type(exc).__name__}", status=503)
    rows = rows[:limit]
    return {
        "count": len(rows),
        "items": rows,
        "_source": "eastmoney/ZYZBAjaxNew",
    }


@router.get("/holdernumber")
def fina_holdernumber(
    ts_code: str = Query(..., description="股票代码（必填）"),
    enddate: Optional[str] = Query(None, description="截止日期 YYYYMMDD"),
    start_date: Optional[str] = Query(None, description=DESC_START_DATE),
    end_date: Optional[str] = Query(None, description=DESC_END_DATE),
    fields: Optional[str] = Query(None, description=DESC_FIELDS),
    limit: int = Query(500, ge=1, le=5000, description=DESC_LIMIT),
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
