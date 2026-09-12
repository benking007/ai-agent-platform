# -*- coding: utf-8 -*-
"""
Tushare 利率 + 国债收益率 API 路由：/api/v1/tushare/rate/...

13 个端点 / 2 个 skill 分组（C3a）：

| 路由                             | tushare api      | 描述                              |
|----------------------------------|------------------|-----------------------------------|
| GET  /rate/shibor                | shibor           | Shibor 利率                       |
| GET  /rate/shibor-quote          | shibor_quote     | Shibor 报价（按银行）            |
| GET  /rate/libor                 | libor            | Libor 利率（curr_type=USD/...)   |
| GET  /rate/hibor                 | hibor            | Hibor 利率                        |
| GET  /rate/lpr                   | **shibor_lpr**   | LPR 贷款基础利率（非 lpr）        |
| GET  /rate/wenzhou               | wz_index         | 温州民间借贷                      |
| GET  /rate/guangzhou             | gz_index         | 广州民间借贷                      |
| GET  /rate/yc-cb                 | yc_cb            | 中国国债收益率曲线                |
| GET  /rate/us-tycr               | us_tycr          | 美国国债收益率曲线                |
| GET  /rate/us-trycr              | us_trycr         | 美国国债实际收益率曲线（TIPS）   |
| GET  /rate/us-tltr               | us_tltr          | 美国国债长期利率                  |
| GET  /rate/us-trltr              | us_trltr         | 美国国债长期利率平均值            |
| GET  /rate/us-tbr                | us_tbr           | 美国短期国债利率                  |

注意：
* ``shibor_lpr`` 是 Tushare 命名（虽然叫 LPR，但接口前缀仍是 shibor）。
* 所有 ``us_*`` 系列是**美国财政部数据**，不是中国国债。
* ``yc_cb`` 默认 ts_code=1001.CB（10Y 国债），curve_type=0 到期收益率 / 1 即期。
"""
from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, Query

from routes.param_desc import (
    DESC_DATE,
    DESC_END_DATE,
    DESC_FIELDS,
    DESC_LIMIT,
    DESC_START_DATE,
    DESC_TRADE_DATE,
)
import clients.tushare_client_pool as _pool
from routes.tushare.routes_util import call as _wrap, df_to_records as _df_to_records, err as _err

router = APIRouter(prefix="/api/v1/tushare/rate", tags=["tushare-rate"])

def _need_one(*vals):
    return any(vals)

def _query_rate_local(
    rate_type: str,
    *,
    date: Optional[str] = None,
    trade_date: Optional[str] = None,
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
    ts_code: Optional[str] = None,
    curve_type: Optional[str] = None,
    curve_term: Optional[float] = None,
    limit: int = 500,
):
    """读取利率本地镜像；镜像不可用时由路由回退 Tushare。"""
    from crawl.crawl_rate import query_rate_local

    return query_rate_local(
        rate_type,
        date=date,
        trade_date=trade_date,
        start_date=start_date,
        end_date=end_date,
        ts_code=ts_code,
        curve_type=curve_type,
        curve_term=curve_term,
        limit=limit,
    )

def _persist_rate_local(rate_type: str, rows: list[dict]) -> int:
    """尽力把回退得到的上游记录补入利率镜像。"""
    from crawl.crawl_rate import persist_rate_items

    return persist_rate_items(rate_type, rows)

# ---------------------------------------------------------------------------
# fin-data-rate-money skill: 货币市场利率 + 民间借贷
# ---------------------------------------------------------------------------

def _date_route(api_name: str, *, date, start_date, end_date, extra=None,
                limit=500, local_type: Optional[str] = None):
    if not _need_one(date, start_date, end_date):
        return _err(
            "date / start_date / end_date 至少提供一个", status=400
        )
    if local_type:
        try:
            local_rows = _query_rate_local(
                local_type,
                date=date,
                start_date=start_date,
                end_date=end_date,
                limit=limit,
            )
        except Exception:
            local_rows = []
        if local_rows:
            return {"count": len(local_rows), "items": local_rows[:limit], "source": "local"}
    kwargs = dict(date=date, start_date=start_date, end_date=end_date)
    if extra:
        kwargs.update(extra)
    try:
        df = _wrap(api_name, **kwargs)
    except _pool.TushareSkillUnavailable as e:
        return _err(str(e))
    all_rows = _df_to_records(df)
    if local_type:
        try:
            _persist_rate_local(local_type, all_rows)
        except Exception:
            pass
    rows = all_rows[:limit]
    return {"count": len(rows), "items": rows}

@router.get("/shibor")
def rate_shibor(
    date: Optional[str] = Query(None, description="日期 YYYYMMDD"),
    start_date: Optional[str] = Query(None, description=DESC_START_DATE),
    end_date: Optional[str] = Query(None, description=DESC_END_DATE),
    limit: int = Query(500, ge=1, le=5000, description=DESC_LIMIT),
):
    """Shibor 利率（shibor）。"""
    return _date_route(
        "shibor", date=date, start_date=start_date, end_date=end_date,
        limit=limit, local_type="shibor",
    )

@router.get("/shibor-quote")
def rate_shibor_quote(
    date: Optional[str] = Query(None, description=DESC_DATE),
    start_date: Optional[str] = Query(None, description=DESC_START_DATE),
    end_date: Optional[str] = Query(None, description=DESC_END_DATE),
    bank: Optional[str] = Query(
        None, description='银行名（中文）e.g. "农业银行"'
    ),
    limit: int = Query(500, ge=1, le=5000, description=DESC_LIMIT),
):
    """Shibor 报价（shibor_quote，按 18 家报价行）。"""
    return _date_route(
        "shibor_quote", date=date, start_date=start_date, end_date=end_date,
        extra={"bank": bank} if bank else None, limit=limit,
    )

@router.get("/libor")
def rate_libor(
    date: Optional[str] = Query(None, description=DESC_DATE),
    start_date: Optional[str] = Query(None, description=DESC_START_DATE),
    end_date: Optional[str] = Query(None, description=DESC_END_DATE),
    curr_type: Optional[str] = Query(
        None, description="USD 美元 / EUR 欧元 / JPY 日元 / GBP 英镑 / CHF 瑞郎（默认 USD）"
    ),
    limit: int = Query(500, ge=1, le=5000, description=DESC_LIMIT),
):
    """Libor 利率（libor）。"""
    return _date_route(
        "libor", date=date, start_date=start_date, end_date=end_date,
        extra={"curr_type": curr_type} if curr_type else None, limit=limit,
    )

@router.get("/hibor")
def rate_hibor(
    date: Optional[str] = Query(None, description=DESC_DATE),
    start_date: Optional[str] = Query(None, description=DESC_START_DATE),
    end_date: Optional[str] = Query(None, description=DESC_END_DATE),
    limit: int = Query(500, ge=1, le=5000, description=DESC_LIMIT),
):
    """Hibor 利率（hibor，香港同业拆借）。"""
    return _date_route(
        "hibor", date=date, start_date=start_date, end_date=end_date,
        limit=limit,
    )

@router.get("/lpr")
def rate_lpr(
    date: Optional[str] = Query(None, description=DESC_DATE),
    start_date: Optional[str] = Query(None, description=DESC_START_DATE),
    end_date: Optional[str] = Query(None, description=DESC_END_DATE),
    limit: int = Query(500, ge=1, le=5000, description=DESC_LIMIT),
):
    """LPR 贷款基础利率（**shibor_lpr** —— 注意非 lpr）。"""
    return _date_route(
        "shibor_lpr", date=date, start_date=start_date, end_date=end_date,
        limit=limit, local_type="lpr",
    )

@router.get("/wenzhou")
def rate_wenzhou(
    date: Optional[str] = Query(None, description=DESC_DATE),
    start_date: Optional[str] = Query(None, description=DESC_START_DATE),
    end_date: Optional[str] = Query(None, description=DESC_END_DATE),
    limit: int = Query(500, ge=1, le=5000, description=DESC_LIMIT),
):
    """温州民间借贷利率（wz_index）。"""
    return _date_route(
        "wz_index", date=date, start_date=start_date, end_date=end_date,
        limit=limit,
    )

@router.get("/guangzhou")
def rate_guangzhou(
    date: Optional[str] = Query(None, description=DESC_DATE),
    start_date: Optional[str] = Query(None, description=DESC_START_DATE),
    end_date: Optional[str] = Query(None, description=DESC_END_DATE),
    limit: int = Query(500, ge=1, le=5000, description=DESC_LIMIT),
):
    """广州民间借贷利率（gz_index）。"""
    return _date_route(
        "gz_index", date=date, start_date=start_date, end_date=end_date,
        limit=limit,
    )

# ---------------------------------------------------------------------------
# fin-data-rate-bond skill: 国债收益率曲线（中国 + 美国）
# ---------------------------------------------------------------------------

@router.get("/yc-cb")
def rate_yc_cb(
    ts_code: Optional[str] = Query(
        None, description="收益率曲线编码，e.g. 1001.CB（10Y 国债，默认）"
    ),
    curve_type: Optional[str] = Query(
        None, description="0 到期收益率 / 1 即期收益率"
    ),
    trade_date: Optional[str] = Query(None, description=DESC_TRADE_DATE),
    start_date: Optional[str] = Query(None, description=DESC_START_DATE),
    end_date: Optional[str] = Query(None, description=DESC_END_DATE),
    curve_term: Optional[float] = Query(
        None, description="期限（年），e.g. 10.0 表示 10Y"
    ),
    limit: int = Query(500, ge=1, le=5000, description=DESC_LIMIT),
):
    """中国国债收益率曲线（yc_cb）。"""
    if not _need_one(ts_code, trade_date, start_date, end_date):
        return _err(
            "ts_code / trade_date / start_date / end_date 至少提供一个",
            status=400,
        )
    try:
        local_rows = _query_rate_local(
            "yc_cb",
            ts_code=ts_code,
            trade_date=trade_date,
            start_date=start_date,
            end_date=end_date,
            curve_type=curve_type,
            curve_term=curve_term,
            limit=limit,
        )
    except Exception:
        local_rows = []
    if local_rows:
        return {"count": len(local_rows), "items": local_rows[:limit], "source": "local"}
    try:
        df = _wrap(
            "yc_cb",
            ts_code=ts_code, curve_type=curve_type,
            trade_date=trade_date,
            start_date=start_date, end_date=end_date,
            curve_term=curve_term,
        )
    except _pool.TushareSkillUnavailable as e:
        return _err(str(e))
    all_rows = _df_to_records(df)
    try:
        _persist_rate_local("yc_cb", all_rows)
    except Exception:
        pass
    rows = all_rows[:limit]
    return {"count": len(rows), "items": rows}

def _us_treasury_route(api_name: str, *, date, start_date, end_date, fields,
                       limit=500):
    if not _need_one(date, start_date, end_date):
        return _err(
            "date / start_date / end_date 至少提供一个", status=400
        )
    try:
        df = _wrap(
            api_name,
            date=date, start_date=start_date, end_date=end_date,
            fields=fields,
        )
    except _pool.TushareSkillUnavailable as e:
        return _err(str(e))
    rows = _df_to_records(df)[:limit]
    return {"count": len(rows), "items": rows}

_US_TYCR_ONE_OF = "date / start_date / end_date 至少传一个"


@router.get("/us-tycr")
def rate_us_tycr(
    date: Optional[str] = Query(
        None, description=f"{DESC_DATE}；{_US_TYCR_ONE_OF}"
    ),
    start_date: Optional[str] = Query(
        None, description=f"{DESC_START_DATE}；{_US_TYCR_ONE_OF}"
    ),
    end_date: Optional[str] = Query(
        None, description=f"{DESC_END_DATE}；{_US_TYCR_ONE_OF}"
    ),
    fields: Optional[str] = Query(
        None, description="指定字段 e.g. 'm1,y1' / 'y2,y10'"
    ),
    limit: int = Query(500, ge=1, le=5000, description=DESC_LIMIT),
):
    """美国国债收益率曲线（us_tycr）。date / start_date / end_date 至少传一个。"""
    return _us_treasury_route(
        "us_tycr", date=date, start_date=start_date, end_date=end_date,
        fields=fields, limit=limit,
    )

@router.get("/us-trycr")
def rate_us_trycr(
    date: Optional[str] = Query(None, description=DESC_DATE),
    start_date: Optional[str] = Query(None, description=DESC_START_DATE),
    end_date: Optional[str] = Query(None, description=DESC_END_DATE),
    fields: Optional[str] = Query(None, description=DESC_FIELDS),
    limit: int = Query(500, ge=1, le=5000, description=DESC_LIMIT),
):
    """美国国债实际收益率曲线（us_trycr，TIPS 通胀保值债券）。"""
    return _us_treasury_route(
        "us_trycr", date=date, start_date=start_date, end_date=end_date,
        fields=fields, limit=limit,
    )

@router.get("/us-tltr")
def rate_us_tltr(
    date: Optional[str] = Query(None, description=DESC_DATE),
    start_date: Optional[str] = Query(None, description=DESC_START_DATE),
    end_date: Optional[str] = Query(None, description=DESC_END_DATE),
    fields: Optional[str] = Query(None, description=DESC_FIELDS),
    limit: int = Query(500, ge=1, le=5000, description=DESC_LIMIT),
):
    """美国国债长期利率（us_tltr）。"""
    return _us_treasury_route(
        "us_tltr", date=date, start_date=start_date, end_date=end_date,
        fields=fields, limit=limit,
    )

@router.get("/us-trltr")
def rate_us_trltr(
    date: Optional[str] = Query(None, description=DESC_DATE),
    start_date: Optional[str] = Query(None, description=DESC_START_DATE),
    end_date: Optional[str] = Query(None, description=DESC_END_DATE),
    fields: Optional[str] = Query(None, description=DESC_FIELDS),
    limit: int = Query(500, ge=1, le=5000, description=DESC_LIMIT),
):
    """美国国债长期利率平均值（us_trltr）。"""
    return _us_treasury_route(
        "us_trltr", date=date, start_date=start_date, end_date=end_date,
        fields=fields, limit=limit,
    )

@router.get("/us-tbr")
def rate_us_tbr(
    date: Optional[str] = Query(None, description=DESC_DATE),
    start_date: Optional[str] = Query(None, description=DESC_START_DATE),
    end_date: Optional[str] = Query(None, description=DESC_END_DATE),
    fields: Optional[str] = Query(
        None, description="e.g. fields='w4_bd,w52_ce'（4 周 / 52 周）"
    ),
    limit: int = Query(500, ge=1, le=5000, description=DESC_LIMIT),
):
    """美国短期国债利率（us_tbr）。"""
    return _us_treasury_route(
        "us_tbr", date=date, start_date=start_date, end_date=end_date,
        fields=fields, limit=limit,
    )
