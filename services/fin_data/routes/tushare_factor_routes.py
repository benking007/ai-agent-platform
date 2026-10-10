"""Tushare 量化因子库专用端点。"""

from __future__ import annotations

from fastapi import APIRouter, Query
from fastapi.responses import JSONResponse

from app.error_contract import value_error_body
from factors.service import FactorError, TushareFactorService

router = APIRouter(prefix="/api/v1/tushare/factor", tags=["tushare-factor"])
_service = TushareFactorService()


def _error(exc: FactorError) -> JSONResponse:
    extras = getattr(exc, "extras", None) or {}
    if extras:
        body = value_error_body(
            exc.code,
            exc.message,
            supported=extras.get("supported"),
            did_you_mean=extras.get("did_you_mean"),
            hint=extras.get("hint"),
            extra={"code": exc.code},
        )
    else:
        body = {"error": exc.code, "code": exc.code, "message": exc.message}
    return JSONResponse(status_code=exc.status_code, content=body)


@router.get("/list")
def factor_list(
    factor_type: str | None = Query(
        None,
        description=(
            "按目录内部类型名精确过滤（大小写不敏感）。"
            "合法值来自本接口返回的 factor_type，例如 Alpha101 / Momentum / Value；"
            "口语别名如 moneyflow 不会匹配。可与 q 叠加。"
        ),
    ),
    q: str | None = Query(
        None,
        description=(
            "大小写不敏感模糊匹配 factor_name / factor_type / factor_desc，"
            "支持中文关键词（如「动量」「波动」）。可与 factor_type 叠加。"
        ),
    ),
    brief: int = Query(
        0,
        ge=0,
        le=1,
        description=(
            "1 时 items 仅返回 {factor_name, factor_type, enabled}，去掉长 factor_desc，"
            "便于拉取全量合法名；默认 0 保持完整目录。"
        ),
    ),
):
    """读取七天本地目录缓存；缺失/陈旧时全量刷新 factor_list。目录含本地计算因子（factor_type=Local，如 moneyflow_net 资金流，以及可横截面分位的派生技术因子 ma_bull_align/ma_bear_align/ma_tightness/bb_width），由 fin-data 直接计算提供（同 /factor/value）。含 Technical 技术指标（pro_*）。含 Event/Holder/Flow/Heat 事件因子（evt_*/act_*/flow_*/heat_*），由 fin-data 直接计算提供（同 /factor/value）。"""
    try:
        return _service.list_catalog(factor_type=factor_type, q=q, brief=bool(brief))
    except FactorError as exc:
        return _error(exc)


@router.get("/value")
def factor_value(
    ts_code: str | None = Query(
        None,
        description=(
            "股票代码，可逗号分隔多只。"
            "与 factor_name 至少提供一个，否则 400 invalid_parameters。"
        ),
    ),
    factor_name: str | None = Query(
        None,
        description=(
            "因子名，必须来自 GET /api/v1/tushare/factor/list 目录（大小写不敏感）。"
            "未收录返回 404 unknown_factor（不要猜测 ma_250 等未收录名）。"
            "已收录且 factor_type=Local 的本地计算因子（如 moneyflow_net）"
            "由 fin-data 直接计算提供（同 /factor/value）；"
            "with_pct 仅对已确认可全市场计算的派生因子"
            "（ma_bull_align/ma_bear_align/ma_tightness/bb_width）"
            "以及当日已预热的窗口因子"
            "（dist_to_252d_high/dist_to_252d_low/vol_compress_21_252/"
            "price_mom_div/price_vol_div/macd_golden_cross_days）开放，"
            "其余本地因子仍不支持。"
            "已收录且 factor_type=Technical 的 pro_* 技术指标来自 stk_factor_pro 前复权；"
            "已收录且 factor_type 为 Event/Holder/Flow/Heat 的 evt_*/act_*/flow_*/heat_* "
            "由 fin-data 直接计算提供（同 /factor/value）；"
            "全市场快照支持 with_pct。"
            "建议先调 /list?q=关键词&brief=1 查询合法名。"
            "与 ts_code 至少提供一个，否则 400 invalid_parameters。"
        ),
    ),
    trade_date: str | None = Query(
        None,
        description=(
            "单日 YYYYMMDD。"
            "与 start_date/end_date 互斥，同时传返回 400 invalid_parameters。"
        ),
    ),
    start_date: str | None = Query(
        None,
        description=(
            "区间起始 YYYYMMDD。与 trade_date 互斥，同时传返回 400 invalid_parameters。"
        ),
    ),
    end_date: str | None = Query(
        None,
        description=(
            "区间结束 YYYYMMDD。与 trade_date 互斥，同时传返回 400 invalid_parameters。"
        ),
    ),
    with_pct: bool = Query(
        False,
        description=(
            "是否附加横截面分位 pct_rank。"
            "分位始终按全市场快照横截面计算（pct_scope=market），"
            "横截面日取 end_date，无则 trade_date，再无则 start_date；"
            "可同时传 ts_code：先算全市场分位再过滤到指定代码。"
            "完全未提供任何日期时返回 400 pct_requires_market_snapshot；"
            "未列入横截面白名单的本地计算因子不支持 with_pct"
            "（400 local_factor_pct_unsupported）。"
        ),
    ),
):
    """查询长表因子值，含目录白名单、持久缓存、分页、退避与日更回退。

    约束：① ts_code 与 factor_name 至少一个，否则 400；
    ② trade_date 与 start_date/end_date 互斥，同时传 400；
    ③ with_pct=true 时分位按全市场横截面计算，允许带 ts_code（先算再过滤）
    或日期区间（横截面日取 end_date，无则 trade_date）；完全无日期才 400
    pct_requires_market_snapshot；未列入白名单的本地因子 400 local_factor_pct_unsupported；
    ④ factor_name 不在 /list 目录 → 404 unknown_factor。
    窗口因子只读预热 gzip，不读写 factor_cache；响应含 algo_version、
    price_basis、generated_at（与结果文件一致）。文件缺失返回 503
    window_factor_unavailable，不回退空数组。
    """
    try:
        return _service.query_values(
            ts_code=ts_code,
            factor_name=factor_name,
            trade_date=trade_date,
            start_date=start_date,
            end_date=end_date,
            with_pct=with_pct,
        )
    except FactorError as exc:
        return _error(exc)
