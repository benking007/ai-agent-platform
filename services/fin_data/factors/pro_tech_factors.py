"""stk_factor_pro 技术因子：因子名 → qfq 字段映射，以及取值/数据集缓存。"""

from __future__ import annotations

import math
import threading
import time
from collections import OrderedDict
from collections.abc import Callable
from concurrent.futures import Future
from datetime import datetime
from typing import Any, NoReturn

from factors.local_factors import is_a_share_ts_code

# (factor_name, source_field, 中文含义, 类别)
# 源字段取 stk_factor_pro 的 qfq 变体（或无复权变体的天数类指标）。
PRO_FACTOR_SPECS: tuple[tuple[str, str, str, str], ...] = (
    ("pro_ma_5", "ma_qfq_5", "5日简单移动平均", "趋势"),
    ("pro_ma_10", "ma_qfq_10", "10日简单移动平均", "趋势"),
    ("pro_ma_20", "ma_qfq_20", "20日简单移动平均", "趋势"),
    ("pro_ma_30", "ma_qfq_30", "30日简单移动平均", "趋势"),
    ("pro_ma_60", "ma_qfq_60", "60日简单移动平均", "趋势"),
    ("pro_ma_90", "ma_qfq_90", "90日简单移动平均", "趋势"),
    ("pro_ma_250", "ma_qfq_250", "250日简单移动平均", "趋势"),
    ("pro_ema_5", "ema_qfq_5", "5日指数移动平均", "趋势"),
    ("pro_ema_10", "ema_qfq_10", "10日指数移动平均", "趋势"),
    ("pro_ema_20", "ema_qfq_20", "20日指数移动平均", "趋势"),
    ("pro_ema_30", "ema_qfq_30", "30日指数移动平均", "趋势"),
    ("pro_ema_60", "ema_qfq_60", "60日指数移动平均", "趋势"),
    ("pro_ema_90", "ema_qfq_90", "90日指数移动平均", "趋势"),
    ("pro_ema_250", "ema_qfq_250", "250日指数移动平均", "趋势"),
    ("pro_expma_12", "expma_12_qfq", "EXPMA指数平均数(12)", "趋势"),
    ("pro_expma_50", "expma_50_qfq", "EXPMA指数平均数(50)", "趋势"),
    ("pro_bbi", "bbi_qfq", "BBI多空指标", "趋势"),
    ("pro_macd_dif", "macd_dif_qfq", "MACD DIF快线", "趋势"),
    ("pro_macd_dea", "macd_dea_qfq", "MACD DEA慢线", "趋势"),
    ("pro_macd", "macd_qfq", "MACD柱", "趋势"),
    ("pro_kdj_k", "kdj_k_qfq", "KDJ的K值", "震荡"),
    ("pro_kdj_d", "kdj_d_qfq", "KDJ的D值", "震荡"),
    ("pro_kdj", "kdj_qfq", "KDJ的J值（stk_factor_pro 字段 kdj_qfq）", "震荡"),
    ("pro_rsi_6", "rsi_qfq_6", "6日相对强弱指标RSI", "震荡"),
    ("pro_rsi_12", "rsi_qfq_12", "12日相对强弱指标RSI", "震荡"),
    ("pro_rsi_24", "rsi_qfq_24", "24日相对强弱指标RSI", "震荡"),
    ("pro_boll_upper", "boll_upper_qfq", "布林上轨", "震荡"),
    ("pro_boll_mid", "boll_mid_qfq", "布林中轨", "震荡"),
    ("pro_boll_lower", "boll_lower_qfq", "布林下轨", "震荡"),
    ("pro_cci", "cci_qfq", "顺势指标CCI", "震荡"),
    ("pro_wr", "wr_qfq", "威廉指标WR", "震荡"),
    ("pro_wr1", "wr1_qfq", "威廉指标WR1", "震荡"),
    ("pro_bias1", "bias1_qfq", "BIAS乖离率1", "震荡"),
    ("pro_bias2", "bias2_qfq", "BIAS乖离率2", "震荡"),
    ("pro_bias3", "bias3_qfq", "BIAS乖离率3", "震荡"),
    ("pro_atr", "atr_qfq", "真实波幅ATR", "波动"),
    ("pro_obv", "obv_qfq", "能量潮OBV", "量能"),
    ("pro_mfi", "mfi_qfq", "资金流量指标MFI", "量能"),
    ("pro_vr", "vr_qfq", "容量比率VR", "量能"),
    ("pro_dmi_adx", "dmi_adx_qfq", "DMI动向指标ADX", "趋势"),
    ("pro_dmi_adxr", "dmi_adxr_qfq", "DMI动向指标ADXR", "趋势"),
    ("pro_dmi_mdi", "dmi_mdi_qfq", "DMI动向指标MDI", "趋势"),
    ("pro_dmi_pdi", "dmi_pdi_qfq", "DMI动向指标PDI", "趋势"),
    ("pro_cr", "cr_qfq", "CR价格动量指标", "趋势"),
    ("pro_brar_ar", "brar_ar_qfq", "BRAR人气指标AR", "量能"),
    ("pro_brar_br", "brar_br_qfq", "BRAR意愿指标BR", "量能"),
    ("pro_psy", "psy_qfq", "心理线PSY", "震荡"),
    ("pro_psyma", "psyma_qfq", "心理线PSYMA", "震荡"),
    ("pro_mtm", "mtm_qfq", "动量指标MTM", "震荡"),
    ("pro_mtmma", "mtmma_qfq", "动量指标MTMMA", "震荡"),
    ("pro_roc", "roc_qfq", "变动率指标ROC", "震荡"),
    ("pro_maroc", "maroc_qfq", "变动率指标MAROC", "震荡"),
    ("pro_trix", "trix_qfq", "三重指数平滑平均线TRIX", "趋势"),
    ("pro_trma", "trma_qfq", "三重指数平滑平均线TRMA", "趋势"),
    ("pro_dpo", "dpo_qfq", "区间震荡线DPO", "趋势"),
    ("pro_madpo", "madpo_qfq", "区间震荡线MADPO", "趋势"),
    ("pro_dfma_dif", "dfma_dif_qfq", "平行线差指标DFMA DIF", "趋势"),
    ("pro_dfma_difma", "dfma_difma_qfq", "平行线差指标DFMA DIFMA", "趋势"),
    ("pro_mass", "mass_qfq", "梅斯线MASS", "波动"),
    ("pro_ma_mass", "ma_mass_qfq", "梅斯线MASS均线", "波动"),
    ("pro_emv", "emv_qfq", "简易波动指标EMV", "波动"),
    ("pro_maemv", "maemv_qfq", "简易波动指标MAEMV", "波动"),
    ("pro_asi", "asi_qfq", "振动升降指标ASI", "量能"),
    ("pro_asit", "asit_qfq", "振动升降指标ASIT", "量能"),
    ("pro_ktn_upper", "ktn_upper_qfq", "肯特纳通道上轨", "趋势"),
    ("pro_ktn_mid", "ktn_mid_qfq", "肯特纳通道中轨", "趋势"),
    ("pro_ktn_down", "ktn_down_qfq", "肯特纳通道下轨", "趋势"),
    ("pro_taq_up", "taq_up_qfq", "唐安奇通道上轨", "趋势"),
    ("pro_taq_mid", "taq_mid_qfq", "唐安奇通道中轨", "趋势"),
    ("pro_taq_down", "taq_down_qfq", "唐安奇通道下轨", "趋势"),
    ("pro_xsii_td1", "xsii_td1_qfq", "薛斯通道II TD1", "趋势"),
    ("pro_xsii_td2", "xsii_td2_qfq", "薛斯通道II TD2", "趋势"),
    ("pro_xsii_td3", "xsii_td3_qfq", "薛斯通道II TD3", "趋势"),
    ("pro_xsii_td4", "xsii_td4_qfq", "薛斯通道II TD4", "趋势"),
    ("pro_updays", "updays", "连涨天数", "其他"),
    ("pro_downdays", "downdays", "连跌天数", "其他"),
    ("pro_topdays", "topdays", "新高持续天数", "其他"),
    ("pro_lowdays", "lowdays", "新低持续天数", "其他"),
)

PRO_FIELD_MAP: dict[str, str] = {name: field for name, field, _, _ in PRO_FACTOR_SPECS}
PRO_SOURCE_FIELDS: tuple[str, ...] = tuple(sorted(set(PRO_FIELD_MAP.values())))
PRO_FETCH_FIELDS = "ts_code,trade_date," + ",".join(PRO_SOURCE_FIELDS)
PRO_DATASET_TTL_S = 30 * 60
PRO_DATASET_CACHE_MAX = 8
QFQ_DESC_SUFFIX = "stk_factor_pro 前复权（qfq）"
NO_ADJ_DESC_SUFFIX = "stk_factor_pro（无复权变体）"

_dataset_lock = threading.RLock()
_dataset_inflight: dict[tuple[Any, ...], Future] = {}
_dataset_cache: OrderedDict[tuple[Any, ...], tuple[float, list[dict[str, Any]]]] = (
    OrderedDict()
)


def catalog_items() -> list[dict[str, Any]]:
    """生成与 pro_factor_catalog.json 对齐的目录条目。"""
    items: list[dict[str, Any]] = []
    for name, field, meaning, category in PRO_FACTOR_SPECS:
        suffix = (
            NO_ADJ_DESC_SUFFIX
            if field == name.removeprefix("pro_")
            else QFQ_DESC_SUFFIX
        )
        items.append(
            {
                "factor_name": name,
                "factor_type": "Technical",
                "factor_desc": (
                    f"{meaning}。类别：{category}；源字段 {field}；{suffix}"
                ),
                "enabled": True,
                "serving": "fin-data",
            }
        )
    return items


def reset_dataset_cache_for_test() -> None:
    with _dataset_lock:
        _dataset_cache.clear()


def _factor_error(code: str, message: str, *, status_code: int = 400) -> NoReturn:
    from factors.service import FactorError

    raise FactorError(code, message, status_code=status_code)


def _records(value: Any) -> list[dict[str, Any]]:
    if value is None:
        return []
    if isinstance(value, list):
        return [dict(row) for row in value if isinstance(row, dict)]
    if isinstance(value, dict):
        items = value.get("items")
        if isinstance(items, list):
            return [dict(row) for row in items if isinstance(row, dict)]
    if hasattr(value, "to_dict"):
        return [dict(row) for row in value.to_dict(orient="records")]
    return [dict(row) for row in value]


def _finite(value: Any) -> float | None:
    if isinstance(value, bool) or value in (None, ""):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return number if math.isfinite(number) else None


def _compact_date(value: Any) -> str:
    digits = "".join(character for character in str(value or "") if character.isdigit())
    return digits[:8] if len(digits) >= 8 else ""


def _dataset_key(
    ts_codes: list[str],
    trade_date: str | None,
    start_date: str | None,
    end_date: str | None,
    fields: str | None = None,
) -> tuple[Any, ...]:
    base = (tuple(ts_codes), trade_date or "", start_date or "", end_date or "")
    if fields and fields != PRO_FETCH_FIELDS:
        return (*base, fields)
    return base


def _store_dataset(key: tuple[Any, ...], rows: list[dict[str, Any]]) -> None:
    expire_at = time.monotonic() + PRO_DATASET_TTL_S
    with _dataset_lock:
        _dataset_cache[key] = (expire_at, rows)
        _dataset_cache.move_to_end(key)
        while len(_dataset_cache) > PRO_DATASET_CACHE_MAX:
            _dataset_cache.popitem(last=False)


def _load_dataset(key: tuple[Any, ...]) -> list[dict[str, Any]] | None:
    now = time.monotonic()
    with _dataset_lock:
        entry = _dataset_cache.get(key)
        if entry is None:
            return None
        expire_at, rows = entry
        if expire_at <= now:
            del _dataset_cache[key]
            return None
        _dataset_cache.move_to_end(key)
        return rows


def _call_stk_factor_pro(call_fn: Callable[..., Any], **kwargs: Any) -> Any:
    params = {key: value for key, value in kwargs.items() if value not in (None, "")}
    params.setdefault("fields", PRO_FETCH_FIELDS)
    return call_fn("stk_factor_pro", **params)


def _fetch_dataset(
    call_fn: Callable[..., Any],
    *,
    ts_codes: list[str],
    trade_date: str | None,
    start_date: str | None,
    end_date: str | None,
    fields: str | None = None,
) -> list[dict[str, Any]]:
    field_list = fields or PRO_FETCH_FIELDS
    key = _dataset_key(ts_codes, trade_date, start_date, end_date, field_list)
    with _dataset_lock:
        cached = _load_dataset(key)
        if cached is not None:
            return cached
        flight = _dataset_inflight.get(key)
        owner = flight is None
        if owner:
            flight = _dataset_inflight[key] = Future()
    assert flight is not None
    if not owner:
        return flight.result()
    try:
        payload = _call_stk_factor_pro(
            call_fn,
            ts_code=",".join(ts_codes) if ts_codes else None,
            trade_date=trade_date,
            start_date=start_date,
            end_date=end_date,
            fields=field_list,
        )
        rows = _records(payload)
        with _dataset_lock:
            _store_dataset(key, rows)
            flight.set_result(rows)
            del _dataset_inflight[key]
        return rows
    except BaseException as exc:
        # 包括取消：唤醒全部等待者，失败不缓存，后续请求可重试。
        with _dataset_lock:
            flight.set_exception(exc)
            del _dataset_inflight[key]
        raise


def fetch_pro_dataset(
    call_fn: Callable[..., Any],
    *,
    ts_codes: list[str],
    trade_date: str | None,
    start_date: str | None,
    end_date: str | None,
    fields: str | None = None,
) -> list[dict[str, Any]]:
    """复用 stk_factor_pro 数据集缓存，供派生/窗口因子按日取数。"""
    return _fetch_dataset(
        call_fn,
        ts_codes=ts_codes,
        trade_date=trade_date,
        start_date=start_date,
        end_date=end_date,
        fields=fields,
    )


def compute_pro_values(
    factor_name: str,
    *,
    call_fn: Callable[..., Any],
    ts_codes: list[str] | None = None,
    trade_date: str | None = None,
    start_date: str | None = None,
    end_date: str | None = None,
    now: datetime | None = None,
) -> list[dict[str, Any]]:
    """取 stk_factor_pro 的 qfq 字段，返回 /factor/value 长表行。"""
    _ = now  # 与 local 签名对齐；pro 不做本地日历推算
    source_field = PRO_FIELD_MAP.get(factor_name)
    if source_field is None:
        _factor_error(
            "unknown_factor",
            f"不是可映射的 pro 技术因子：{factor_name}",
            status_code=404,
        )
    codes = [code.strip().upper() for code in (ts_codes or []) if code and code.strip()]
    if not codes and (start_date or end_date) and not trade_date:
        _factor_error(
            "invalid_parameters",
            "pro 技术因子全市场查询仅支持 trade_date，不支持 start_date/end_date 区间",
        )
    if not codes and not trade_date and not start_date and not end_date:
        _factor_error(
            "invalid_parameters",
            "pro 技术因子全市场查询必须提供 trade_date",
        )
    raw_rows = _fetch_dataset(
        call_fn,
        ts_codes=codes,
        trade_date=trade_date,
        start_date=start_date,
        end_date=end_date,
    )
    wanted = set(codes) if codes else None
    min_date = start_date
    max_date = trade_date or end_date
    items: list[dict[str, Any]] = []
    for row in raw_rows:
        ts_code = str(row.get("ts_code") or "").strip().upper()
        if not is_a_share_ts_code(ts_code):
            continue
        if wanted is not None and ts_code not in wanted:
            continue
        compact = _compact_date(row.get("trade_date"))
        if not compact:
            continue
        if min_date and compact < min_date:
            continue
        if max_date and compact > max_date:
            continue
        items.append(
            {
                "factor_name": factor_name,
                "ts_code": ts_code,
                "trade_date": compact,
                "factor_value": _finite(row.get(source_field)),
            }
        )
    items.sort(
        key=lambda item: (item["trade_date"], item["factor_name"], item["ts_code"])
    )
    return items
