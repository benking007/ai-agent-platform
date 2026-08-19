"""M4: deterministic-input AI interpretation for OnePage.

聚合端点仍是解读中所有数字的唯一来源。AI 解读改为直连 OpenAI 兼容 Chat
Completions API（base_url / api_key / model 可在 OnePage 设置中配置），
不再经由 Agim agent 中转。返回文案在落页面前做数字溯源校验。
"""

from __future__ import annotations

import asyncio
import json
import logging
import math
import os
import re
import tempfile
import time
from copy import deepcopy
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Mapping

import httpx
from fastapi import APIRouter
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from . import llm_settings, page_cache, token_cost
from .cards import build_rule_conclusion
from .routes import (
    INTERNAL_BASE_URL,
    _as_float,
    _date_value,
    _items,
    _latest_row,
    onepage as aggregate_onepage,
)

log = logging.getLogger("fin-data.onepage.interpret")

router = APIRouter(prefix="/api/v1/composite", tags=["onepage-interpret"])

REQUIRED_KEYS = ("conclusion", "bull", "bear", "catalysts", "risks", "dispute")
SUMMARY_MAX_TOKENS = 1200
DEEPSEEK_MODEL = llm_settings.DEFAULT_MODEL
DEEPSEEK_DEFAULT_BASE_URL = llm_settings.DEFAULT_BASE_URL
DEEPSEEK_TIMEOUT_SECONDS = 90.0
DEEPSEEK_MAX_TOKENS = 1600
MARKET_ENV_TIMEOUT_SECONDS = 8.0
MAX_SYSTEM_PROMPT_LENGTH = 20_000
MAX_USER_PROMPT_LENGTH = 30_000
PROMPT_OVERRIDE_PATH = Path(__file__).with_name("prompt_override.txt")

_prompt_cache: tuple[str, int, int, str | None] | None = None

# 动作建议级禁令：只拦截明确操作建议句式，不拦截叙事引用或 1.0 评级词。
# 允许：「估值适合买入区间」「机构减持公告」「北向加仓」「评级买入/增持」。
# 拒绝：「建议买入」「可买入」「立即卖出」「应当减仓」「立刻清仓」「强烈推荐」。
_ACTION_VERB = r"(买入|卖出|增持|减持|建仓|清仓|加仓|减仓|止损|止盈)"
_ACTION_ADVICE_RE = re.compile(
    rf"(建议|应当|应该|立刻|立即|可以)\s*{_ACTION_VERB}|"
    rf"可\s*{_ACTION_VERB}|"
    rf"{_ACTION_VERB}\s*建议|"
    rf"推荐\s*{_ACTION_VERB}|"
    r"强烈推荐|"
    r"操作建议"
)


# The model may explain a metric only with the Chinese name below (or, when a
# future summary field is not listed yet, with the full field path).  ``unit``
# is display guidance only: it never authorizes converting or rounding the
# source number.
FIELD_PATH_LABELS: dict[str, dict[str, str]] = {
    "quote.code": {"name": "股票代码", "unit": ""},
    "quote.name": {"name": "股票名称", "unit": ""},
    "quote.price": {"name": "现价", "unit": "元"},
    "quote.change_percent": {"name": "当日涨跌幅", "unit": "%"},
    "quote.pe_ttm": {"name": "市盈率TTM", "unit": "倍"},
    "quote.pb": {"name": "市净率", "unit": "倍"},
    "quote.turnover_rate": {"name": "换手率", "unit": "%"},
    "quote.dividend_yield": {"name": "股息率", "unit": "%"},
    "fundamental.roe": {"name": "ROE净资产收益率", "unit": "%"},
    "fundamental.grossprofit_margin": {"name": "毛利率", "unit": "%"},
    "fundamental.tr_yoy": {"name": "营收同比", "unit": "%"},
    "fundamental.netprofit_yoy": {"name": "净利润同比", "unit": "%"},
    "fundamental.debt_to_assets": {"name": "资产负债率", "unit": "%"},
    "fundamental.cashflow_divergence": {"name": "现金流与利润背离", "unit": "状态"},
    "valuation.pe_ttm": {"name": "市盈率TTM", "unit": "倍"},
    "valuation.pb": {"name": "市净率", "unit": "倍"},
    "valuation.pe_percentile": {"name": "PE历史分位", "unit": "%"},
    "valuation.pb_percentile": {"name": "PB历史分位", "unit": "%"},
    "moneyflow.main_net_5d": {"name": "近5日主力净流入", "unit": "元"},
    "moneyflow.main_net_20d": {"name": "近20日主力净流入", "unit": "元"},
    "moneyflow.main_net_records": {"name": "主力资金记录数", "unit": "条"},
    "moneyflow.northbound_latest_ratio": {"name": "北向最新持股比例", "unit": "%"},
    "moneyflow.northbound_ratio_change": {"name": "北向持股变动", "unit": "百分点"},
    "moneyflow.northbound_records": {"name": "北向记录数", "unit": "条"},
    "technical.close_qfq": {"name": "复权收盘价", "unit": "元"},
    "technical.ma5": {"name": "MA5均线", "unit": "元"},
    "technical.ma10": {"name": "MA10均线", "unit": "元"},
    "technical.ma20": {"name": "MA20均线", "unit": "元"},
    "technical.ma60": {"name": "MA60均线", "unit": "元"},
    "technical.ma120": {"name": "MA120均线", "unit": "元"},
    "technical.ma250": {"name": "MA250均线", "unit": "元"},
    "technical.macd_dif": {"name": "MACD DIF线", "unit": ""},
    "technical.macd_dea": {"name": "MACD DEA线", "unit": ""},
    "technical.macd": {"name": "MACD柱值", "unit": ""},
    "technical.macd_signal": {"name": "MACD金叉/死叉状态", "unit": "状态"},
    "technical.kdj_k": {"name": "KDJ-K值", "unit": "点"},
    "technical.kdj_d": {"name": "KDJ-D值", "unit": "点"},
    "technical.kdj_j": {"name": "KDJ-J值", "unit": "点"},
    "technical.rsi6": {"name": "RSI(6)相对强弱指标", "unit": "点"},
    "technical.rsi12": {"name": "RSI(12)相对强弱指标", "unit": "点"},
    "technical.rsi24": {"name": "RSI(24)相对强弱指标", "unit": "点"},
    "technical.rsi14": {"name": "RSI(14)相对强弱指标", "unit": "点"},
    "technical.boll_upper": {"name": "BOLL上轨", "unit": "元"},
    "technical.boll_mid": {"name": "BOLL中轨", "unit": "元"},
    "technical.boll_lower": {"name": "BOLL下轨", "unit": "元"},
    "technical.alignment": {"name": "均线排列状态", "unit": "状态"},
    "market_env.sentiment_level": {"name": "市场情绪等级", "unit": ""},
    "market_env.sh000001_change_percent": {"name": "上证指数涨跌幅", "unit": "%"},
    "market_env.sz399006_change_percent": {"name": "创业板指涨跌幅", "unit": "%"},
    "industry.status": {"name": "行业可比数据状态", "unit": "状态"},
    "events.dividend_count": {"name": "分红事件数", "unit": "条"},
    "events.share_float_count": {"name": "解禁事件数", "unit": "条"},
    "events.repurchase_count": {"name": "回购事件数", "unit": "条"},
    "events.next_event_label": {"name": "近期事件", "unit": ""},
    "risk.pledge_ratio": {"name": "质押比例", "unit": "%"},
    "risk.goodwill_to_net_assets_percent": {"name": "商誉占净资产比例", "unit": "%"},
    "risk.risk_penalty": {"name": "风险扣分", "unit": "分"},
    "score.total": {"name": "规则综合得分", "unit": "分"},
    "score.rating": {"name": "规则评级", "unit": ""},
    "score.breakdown.business": {"name": "好生意得分", "unit": "分"},
    "score.breakdown.company": {"name": "好公司得分", "unit": "分"},
    "score.breakdown.finance": {"name": "好财务得分", "unit": "分"},
    "score.breakdown.price": {"name": "好价格得分", "unit": "分"},
    "score.breakdown.catalyst": {"name": "催化剂得分", "unit": "分"},
    "score.breakdown.fundamental": {"name": "基本面得分", "unit": "分"},
    "score.breakdown.valuation": {"name": "估值得分", "unit": "分"},
    "score.breakdown.flow": {"name": "资金得分", "unit": "分"},
    "score.breakdown.technical": {"name": "技术得分", "unit": "分"},
    "score.breakdown.sentiment": {"name": "情绪得分", "unit": "分"},
    "score.coverage.business": {"name": "好生意覆盖率", "unit": ""},
    "score.coverage.company": {"name": "好公司覆盖率", "unit": ""},
    "score.coverage.finance": {"name": "好财务覆盖率", "unit": ""},
    "score.coverage.price": {"name": "好价格覆盖率", "unit": ""},
    "score.coverage.catalyst": {"name": "催化剂覆盖率", "unit": ""},
    "score.coverage.fundamental": {"name": "基本面覆盖率", "unit": ""},
    "score.coverage.valuation": {"name": "估值覆盖率", "unit": ""},
    "score.coverage.flow": {"name": "资金覆盖率", "unit": ""},
    "score.coverage.technical": {"name": "技术覆盖率", "unit": ""},
    "score.coverage.sentiment": {"name": "情绪覆盖率", "unit": ""},
    "business.grossprofit_margin": {"name": "毛利率", "unit": "%"},
    "business.netprofit_margin": {"name": "净利率", "unit": "%"},
    "business.ar_to_revenue": {"name": "应收占营收", "unit": "%"},
    "business.cfo_to_ni": {"name": "经营现金流净利润比", "unit": "倍"},
    "business.revenue_mix_label": {"name": "收入结构", "unit": ""},
    "business.period": {"name": "好生意报告期", "unit": ""},
    "company.roe_dt": {"name": "ROE摊薄", "unit": "%"},
    "company.roe_3y": {"name": "ROE三年均值", "unit": "%"},
    "company.rd_exp_ratio": {"name": "研发费用率", "unit": "%"},
    "company.sell_exp_ratio": {"name": "销售费用率", "unit": "%"},
    "company.pledge_ratio": {"name": "质押比例", "unit": "%"},
    "finance.interest_bearing_ratio": {"name": "有息负债率", "unit": "%"},
    "finance.fcf_trend": {"name": "自由现金流趋势", "unit": ""},
    "price.peg": {"name": "PEG", "unit": "倍"},
    "price.eps_growth_2y": {"name": "未来两年EPS预期增速", "unit": "%"},
    "price.n_institutions": {"name": "一致预期机构数", "unit": "家"},
    "catalyst.focus": {"name": "催化剂关注点", "unit": ""},
    "profile.industry_class": {"name": "行业大类", "unit": ""},
    "profile.cycle": {"name": "周期定位", "unit": ""},
    "profile.cycle_source": {"name": "周期来源", "unit": ""},
    "profile.style": {"name": "风格", "unit": ""},
    "profile.style_reason": {"name": "风格匹配理由", "unit": ""},
    "profile.core_metrics": {"name": "风格核心指标", "unit": ""},
    "profile.revision": {"name": "画像规则版本", "unit": ""},
    "business.tr_yoy": {"name": "收入增速", "unit": "%"},
    "business.gross_trend": {"name": "毛利趋势", "unit": "pct"},
    "business.rd_exp_ratio": {"name": "研发费用率", "unit": "%"},
    "business.contract_liab_to_rev": {"name": "合同负债/营收", "unit": "%"},
    "business.sell_exp_ratio": {"name": "销售费用率", "unit": "%"},
    "business.capex_to_depr": {"name": "资本开支/折旧", "unit": "倍"},
    "business.cfo_positive": {"name": "经营现金流是否为正", "unit": ""},
    "finance.cfo_to_rev": {"name": "经营现金流/营收", "unit": "%"},
    "finance.ebitda_interest_coverage": {"name": "EBITDA利息保障", "unit": "倍"},
    "price.forward_pe": {"name": "主指标前瞻PE", "unit": "倍"},
    "price.forward_pe_year": {"name": "主指标前瞻PE对应年份", "unit": ""},
    "price.forward_pe_y1": {"name": "第一年前瞻PE", "unit": "倍"},
    "price.forward_pe_y2": {"name": "第二年前瞻PE", "unit": "倍"},
    "price.forward_pe_y1_year": {"name": "第一年前瞻PE对应年份", "unit": ""},
    "price.forward_pe_y2_year": {"name": "第二年前瞻PE对应年份", "unit": ""},
    "price.ev_ebitda": {"name": "EV/EBITDA", "unit": "倍"},
    "price.ps_ttm": {"name": "PS(TTM)", "unit": "倍"},
    "price.dcf": {"name": "DCF", "unit": ""},
}

RATING_TONE = {
    "优秀": "好",
    "良好": "好",
    "中性": "中性",
    "警惕": "差",
    "买入": "好",
    "增持": "好",
    "回避": "差",
}
# 提示词仍建议 ≤100 字；校验不再硬砍，仅 >500 才拒绝，避免句末切到数字。
CONCLUSION_SOFT_CHARS = 100
CONCLUSION_HARD_MAX_CHARS = 500
CONCLUSION_MAX_CHARS = CONCLUSION_SOFT_CHARS


class InterpretRequest(BaseModel):
    """Public request body for the interpretation endpoint."""

    code: str
    refresh: bool = False


class PromptUpdateRequest(BaseModel):
    """Request body for changing the global OnePage system prompt."""

    system_prompt: str | None = None
    reset: bool = False


class LlmSettingsUpdateRequest(BaseModel):
    """OnePage-only LLM connection settings (直连 API，不经 Agim)."""

    base_url: str | None = None
    api_key: str | None = None
    model: str | None = None
    clear_api_key: bool = False
    reset: bool = False


class InterpretUnavailable(RuntimeError):
    """Raised when the LLM API is not configured for an interactive call."""


def _number(value: Any) -> int | float | None:
    number = _as_float(value)
    if number is None or not math.isfinite(number):
        return None
    if number.is_integer() and abs(number) < 1_000_000_000_000:
        return int(number)
    # Keep the prompt and the validated prose compact.  This is display
    # normalization, not a new data point: the model can only quote this
    # normalized value and the score still comes from the aggregate JSON.
    return round(number, 4)


def _first_number(row: Mapping[str, Any] | None, *keys: str) -> int | float | None:
    if not isinstance(row, Mapping):
        return None
    for key in keys:
        value = _number(row.get(key))
        if value is not None:
            return value
    return None


def _rows(payload: Any) -> list[dict[str, Any]]:
    """Extract rows from the common fin-data response envelopes."""
    rows = _items(payload)
    if rows:
        return rows
    if not isinstance(payload, Mapping):
        return []
    for key in ("result", "quotes", "items", "records", "data"):
        value = payload.get(key)
        if isinstance(value, Mapping):
            nested = _items(value)
            if nested:
                return nested
        elif isinstance(value, list):
            return [item for item in value if isinstance(item, dict)]
    return []


def _latest_row_by_date(rows: list[dict[str, Any]]) -> dict[str, Any]:
    return _latest_row(rows) if rows else {}


def _event_count(events: Mapping[str, Any], key: str) -> int:
    value = events.get(key) if isinstance(events, Mapping) else None
    if isinstance(value, Mapping):
        count = _number(value.get("count"))
        if count is not None:
            return int(count)
        return len(_rows(value))
    return len(_rows(value))


def _event_label(events: Mapping[str, Any]) -> str | None:
    for key in ("share_float", "dividend", "repurchase"):
        value = events.get(key)
        rows = _rows(value)
        if not rows:
            continue
        row = rows[0]
        label = (
            row.get("proc")
            or row.get("div_proc")
            or row.get("share_type")
            or row.get("event_type")
        )
        if label not in (None, ""):
            return str(label)
    return None


def _build_moneyflow_summary(aggregate: Mapping[str, Any]) -> dict[str, Any]:
    flow_rows = _rows(aggregate.get("flow"))
    flow_values = [
        _first_number(row, "main_net", "mainNet", "main_net_amount")
        for row in flow_rows
    ]
    flow_values = [value for value in flow_values if value is not None]
    latest_20 = flow_values[-20:]
    latest_5 = flow_values[-5:]

    north_rows = _rows(aggregate.get("northbound"))
    north_latest = _latest_row_by_date(north_rows)
    north_previous = north_rows[-2] if len(north_rows) > 1 else {}
    north_ratio = _first_number(
        north_latest, "ratio", "hold_ratio", "share_ratio", "持股比例"
    )
    previous_ratio = _first_number(
        north_previous, "ratio", "hold_ratio", "share_ratio", "持股比例"
    )
    north_change = _first_number(
        north_latest, "change_ratio", "change", "hold_change", "share_change"
    )
    if north_change is None and north_ratio is not None and previous_ratio is not None:
        north_change = _number(north_ratio - previous_ratio)

    return {
        "main_net_5d": sum(latest_5) if latest_5 else None,
        "main_net_20d": sum(latest_20) if latest_20 else None,
        "main_net_records": len(flow_values),
        "northbound_latest_ratio": north_ratio,
        "northbound_ratio_change": north_change,
        "northbound_records": len(north_rows),
    }


def _build_technical_summary(aggregate: Mapping[str, Any]) -> dict[str, Any]:
    kline = aggregate.get("kline") if isinstance(aggregate.get("kline"), Mapping) else {}
    factors = aggregate.get("factors") if isinstance(aggregate.get("factors"), Mapping) else {}
    latest = factors.get("latest") if isinstance(factors.get("latest"), Mapping) else {}
    ma = kline.get("ma") if isinstance(kline.get("ma"), Mapping) else {}

    def last_ma(name: str) -> int | float | None:
        values = ma.get(name)
        if isinstance(values, list) and values:
            return _number(values[-1])
        return None

    close = _first_number(latest, "close_qfq", "close")
    if close is None:
        closes = kline.get("close_qfq")
        if isinstance(closes, list) and closes:
            close = _number(closes[-1])

    ma_values = {
        name: last_ma(name)
        for name in ("ma5", "ma10", "ma20", "ma60", "ma120", "ma250")
    }
    alignment_values = {name: ma_values[name] for name in ("ma20", "ma60", "ma250")}
    if all(value is not None for value in alignment_values.values()):
        alignment = (
            "多头排列"
            if alignment_values["ma20"] >= alignment_values["ma60"] >= alignment_values["ma250"]
            else "非多头排列"
        )
    else:
        alignment = "数据不足"

    macd_dif = _first_number(latest, "macd_dif")
    macd_dea = _first_number(latest, "macd_dea")
    if macd_dif is not None and macd_dea is not None:
        macd_signal = "金叉" if macd_dif >= macd_dea else "死叉"
    else:
        macd_signal = "数据不足"

    return {
        "close_qfq": close,
        **ma_values,
        "macd_dif": macd_dif,
        "macd_dea": macd_dea,
        "macd": _first_number(latest, "macd"),
        "macd_signal": macd_signal,
        "kdj_k": _first_number(latest, "kdj_k"),
        "kdj_d": _first_number(latest, "kdj_d"),
        "kdj_j": _first_number(latest, "kdj_j"),
        "rsi6": _first_number(latest, "rsi_6", "rsi6"),
        "rsi12": _first_number(latest, "rsi_12", "rsi12"),
        "rsi24": _first_number(latest, "rsi_24", "rsi24"),
        "rsi14": _first_number(latest, "rsi_14", "rsi14"),
        "boll_upper": _first_number(latest, "boll_upper"),
        "boll_mid": _first_number(latest, "boll_mid"),
        "boll_lower": _first_number(latest, "boll_lower"),
        "alignment": alignment,
    }


def build_interpret_summary(
    aggregate: Mapping[str, Any],
    market_env: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Reduce aggregate JSON to scalar values and labels only.

    The explicit field paths are part of the contract: the model is asked to
    cite these paths in each material point so a human can trace it back to the
    aggregate response.
    """
    snapshot = aggregate.get("snapshot") if isinstance(aggregate.get("snapshot"), Mapping) else {}
    fundamental = aggregate.get("fundamental") if isinstance(aggregate.get("fundamental"), Mapping) else {}
    fundamental_latest = (
        fundamental.get("latest")
        if isinstance(fundamental.get("latest"), Mapping)
        else fundamental
    )
    valuation = aggregate.get("valuation") if isinstance(aggregate.get("valuation"), Mapping) else {}
    risk = aggregate.get("risk") if isinstance(aggregate.get("risk"), Mapping) else {}
    events = aggregate.get("events") if isinstance(aggregate.get("events"), Mapping) else {}
    comparable = aggregate.get("comparable") if isinstance(aggregate.get("comparable"), Mapping) else {}

    cashflow = risk.get("cashflow_divergence") if isinstance(risk.get("cashflow_divergence"), Mapping) else {}
    pledge = risk.get("pledge") if isinstance(risk.get("pledge"), Mapping) else {}
    goodwill = risk.get("goodwill") if isinstance(risk.get("goodwill"), Mapping) else {}

    summary = {
        "quote": {
            "code": str(aggregate.get("code") or ""),
            "name": str(aggregate.get("name") or "") or None,
            "price": _first_number(snapshot, "price", "last", "close"),
            "change_percent": _first_number(snapshot, "change_percent", "pct_chg"),
            "pe_ttm": _first_number(snapshot, "pe_ttm", "pe"),
            "pb": _first_number(snapshot, "pb"),
            "turnover_rate": _first_number(snapshot, "turnover_rate", "turnover"),
            "dividend_yield": _first_number(snapshot, "dividend_yield"),
        },
        "fundamental": {
            "roe": _first_number(fundamental_latest, "roe"),
            "grossprofit_margin": _first_number(fundamental_latest, "grossprofit_margin"),
            "tr_yoy": _first_number(fundamental_latest, "tr_yoy"),
            "netprofit_yoy": _first_number(fundamental_latest, "netprofit_yoy"),
            "debt_to_assets": _first_number(fundamental_latest, "debt_to_assets"),
            "cashflow_divergence": (
                "flagged" if cashflow.get("flag") else "not_flagged"
            ) if cashflow else None,
        },
        "valuation": {
            "pe_ttm": _first_number(valuation, "pe_ttm", "pe"),
            "pb": _first_number(valuation, "pb"),
            "pe_percentile": _first_number(valuation, "pe_percentile"),
            "pb_percentile": _first_number(valuation, "pb_percentile"),
        },
        "moneyflow": _build_moneyflow_summary(aggregate),
        "technical": _build_technical_summary(aggregate),
        "market_env": dict(market_env or {
            "sentiment_level": None,
            "sh000001_change_percent": None,
            "sz399006_change_percent": None,
        }),
        "industry": {
            "status": str(comparable.get("status") or "unavailable"),
        },
        "events": {
            "dividend_count": _event_count(events, "dividend"),
            "share_float_count": _event_count(events, "share_float"),
            "repurchase_count": _event_count(events, "repurchase"),
            "next_event_label": _event_label(events),
        },
        "risk": {
            "pledge_ratio": _first_number(pledge, "pledge_ratio"),
            "goodwill_to_net_assets_percent": _first_number(goodwill, "to_net_assets_percent"),
            "risk_penalty": _first_number(risk, "risk_penalty"),
        },
        "score": _build_score_summary(aggregate),
    }
    profile = aggregate.get("profile") if isinstance(aggregate.get("profile"), Mapping) else None
    if isinstance(profile, Mapping) and any(
        profile.get(key) not in (None, "", [], {})
        for key in ("industry_class", "cycle", "style", "style_reason", "core_metrics", "revision")
    ):
        metrics = profile.get("core_metrics")
        if isinstance(metrics, list):
            metrics_text = "、".join(str(item) for item in metrics if str(item).strip()) or None
        else:
            metrics_text = str(metrics).strip() if metrics not in (None, "") else None
        summary["profile"] = {
            "industry_class": str(profile.get("industry_class") or "") or None,
            "cycle": str(profile.get("cycle") or "") or None,
            "cycle_source": str(profile.get("cycle_source") or "") or None,
            "style": str(profile.get("style") or "") or None,
            "style_reason": str(profile.get("style_reason") or "") or None,
            "core_metrics": metrics_text,
            "revision": str(profile.get("revision") or "") or None,
        }
    for key, section in (
        ("business", _card_scalars(aggregate, "business", (
            ("grossprofit_margin", "grossprofit_margin"),
            ("netprofit_margin", "netprofit_margin"),
            ("ar_to_revenue", "ar_to_revenue"),
            ("cfo_to_ni", "cfo_to_ni"),
            ("tr_yoy", "tr_yoy"),
            ("contract_liab_to_rev", "contract_liab_to_rev"),
            ("capex_to_depr", "capex_to_depr"),
        ), extras=("revenue_mix_label", "period"))),
        ("company", _card_scalars(aggregate, "company", (
            ("roe_dt", "roe_dt"),
            ("roe_3y", "roe_3y"),
            ("rd_exp_ratio", "rd_exp_ratio"),
            ("sell_exp_ratio", "sell_exp_ratio"),
            ("pledge_ratio", "pledge_ratio"),
        ))),
        ("finance", _card_scalars(aggregate, "finance", (
            ("interest_bearing_ratio", "interest_bearing_ratio"),
        ), extras=("fcf_trend",))),
        ("price", _price_card_scalars(aggregate)),
        ("catalyst", {"focus": _card_focus(aggregate)}),
    ):
        if any(value not in (None, "", [], {}) for value in section.values()):
            summary[key] = section
    return _fit_summary(summary)


def _metric_map(card: Mapping[str, Any] | None) -> dict[str, Mapping[str, Any]]:
    if not isinstance(card, Mapping):
        return {}
    rows = card.get("metrics")
    if not isinstance(rows, list):
        return {}
    return {
        str(item.get("key")): item
        for item in rows
        if isinstance(item, Mapping) and item.get("key")
    }


def _card_scalars(
    aggregate: Mapping[str, Any],
    card_key: str,
    pairs: tuple[tuple[str, str], ...],
    extras: tuple[str, ...] = (),
) -> dict[str, Any]:
    cards = aggregate.get("cards") if isinstance(aggregate.get("cards"), Mapping) else {}
    card = cards.get(card_key) if isinstance(cards.get(card_key), Mapping) else {}
    metrics = _metric_map(card)
    result: dict[str, Any] = {}
    for out_key, metric_key in pairs:
        item = metrics.get(metric_key, {})
        result[out_key] = _number(item.get("value")) if item else None
    if "revenue_mix_label" in extras:
        mix = metrics.get("revenue_mix", {})
        result["revenue_mix_label"] = (
            str(mix.get("display") or mix.get("top_label") or "") or None
        )
    if "period" in extras:
        result["period"] = str(card.get("period") or "") or None
    if "fcf_trend" in extras:
        trend = metrics.get("free_cashflow_trend", {})
        result["fcf_trend"] = str(trend.get("display") or "") or None
    return result


def _price_card_scalars(aggregate: Mapping[str, Any]) -> dict[str, Any]:
    cards = aggregate.get("cards") if isinstance(aggregate.get("cards"), Mapping) else {}
    card = cards.get("price") if isinstance(cards.get("price"), Mapping) else {}
    metrics = _metric_map(card)
    peg = metrics.get("peg", {})
    growth = metrics.get("eps_growth_2y", {})
    extra = growth.get("extra") if isinstance(growth.get("extra"), Mapping) else growth
    forward = metrics.get("forward_pe", {})
    forward_y1 = metrics.get("forward_pe_y1", {})
    forward_y2 = metrics.get("forward_pe_y2", {})
    series = forward.get("forecast_forward_pe")
    series = series if isinstance(series, list) else []
    s0 = series[0] if series and isinstance(series[0], Mapping) else {}
    s1 = series[1] if len(series) > 1 and isinstance(series[1], Mapping) else {}
    ev = metrics.get("ev_ebitda", {})
    ps = metrics.get("ps_ttm", {})
    return {
        "peg": _number(peg.get("value")),
        "eps_growth_2y": _number(growth.get("value") or extra.get("growth_pct")),
        "n_institutions": _number(extra.get("n_institutions")),
        "forward_pe": _number(forward.get("value")),
        "forward_pe_year": _number(forward.get("year")),
        "forward_pe_y1": _number(forward_y1.get("value") or forward.get("forward_pe_y1") or s0.get("forward_pe")),
        "forward_pe_y2": _number(forward_y2.get("value") or forward.get("forward_pe_y2") or s1.get("forward_pe")),
        "forward_pe_y1_year": _number(forward_y1.get("year") or s0.get("year")),
        "forward_pe_y2_year": _number(forward_y2.get("year") or s1.get("year")),
        "ev_ebitda": _number(ev.get("value")),
        "ps_ttm": _number(ps.get("value")),
    }


def _card_focus(aggregate: Mapping[str, Any]) -> str | None:
    cards = aggregate.get("cards") if isinstance(aggregate.get("cards"), Mapping) else {}
    card = cards.get("catalyst") if isinstance(cards.get("catalyst"), Mapping) else {}
    focus = card.get("focus")
    if isinstance(focus, list) and focus:
        return str(focus[0])
    conclusion = card.get("conclusion")
    return str(conclusion) if conclusion not in (None, "") else None


def _build_score_summary(aggregate: Mapping[str, Any]) -> dict[str, Any]:
    score = aggregate.get("score") if isinstance(aggregate.get("score"), Mapping) else {}
    breakdown = score.get("breakdown") if isinstance(score.get("breakdown"), Mapping) else {}
    coverage = score.get("coverage") if isinstance(score.get("coverage"), Mapping) else {}
    rating = score.get("rating")
    v2_keys = ("business", "company", "finance", "price", "catalyst")
    legacy_keys = ("fundamental", "valuation", "flow", "technical", "sentiment")
    has_v2 = any(name in breakdown or name in coverage for name in v2_keys)
    dimension_keys = list(v2_keys if has_v2 else [])
    for name in legacy_keys:
        if name in breakdown or name in coverage:
            dimension_keys.append(name)
    if not dimension_keys:
        dimension_keys = list(v2_keys)
    return {
        "total": _number(score.get("total")),
        "rating": str(rating) if rating not in (None, "") else None,
        "breakdown": {name: _number(breakdown.get(name)) for name in dimension_keys},
        "coverage": {name: _number(coverage.get(name)) for name in dimension_keys},
    }


def _fit_summary(summary: dict[str, Any]) -> dict[str, Any]:
    """Keep the serialized prompt comfortably below the 1200-token budget."""
    serialized = json.dumps(summary, ensure_ascii=False, separators=(",", ":"))
    approximate_tokens = max(len(serialized) / 2.0, len(serialized.encode("utf-8")) / 4.0)
    if approximate_tokens <= SUMMARY_MAX_TOKENS:
        return summary

    # The current scalar schema is normally far below the limit.  These
    # fallbacks make the limit explicit if a future data source supplies very
    # long labels.
    compact = json.loads(serialized)
    compact["quote"]["name"] = None
    compact["industry"]["status"] = "unavailable"
    compact["events"]["next_event_label"] = None
    return compact


def _scalar_from_mapping(value: Any, *keys: str) -> Any:
    if not isinstance(value, Mapping):
        return None
    for key in keys:
        candidate = value.get(key)
        if candidate not in (None, "", [], {}):
            return candidate
    return None


def _extract_sentiment_level(payload: Any) -> Any:
    candidates: list[Mapping[str, Any]] = []
    if isinstance(payload, Mapping):
        candidates.append(payload)
        for key in ("data", "result", "analysis"):
            nested = payload.get(key)
            if isinstance(nested, Mapping):
                candidates.append(nested)
    for candidate in candidates:
        value = _scalar_from_mapping(
            candidate,
            "sentiment_level",
            "level",
            "grade",
            "rating",
            "label",
            "status",
        )
        if value is not None and isinstance(value, (str, int, float)):
            return value
    return None


def _extract_market_changes(payload: Any) -> dict[str, int | float | None]:
    result: dict[str, int | float | None] = {
        "sh000001_change_percent": None,
        "sz399006_change_percent": None,
    }
    for row in _rows(payload):
        identity = str(
            row.get("symbol") or row.get("code") or row.get("ts_code") or row.get("name") or ""
        ).lower()
        value = _first_number(
            row,
            "change_percent",
            "changePercent",
            "pct_chg",
            "percent",
            "pct",
            "change_pct",
        )
        if "sh000001" in identity or identity in {"000001", "上证指数"}:
            result["sh000001_change_percent"] = value
        elif "sz399006" in identity or identity in {"399006", "创业板指"}:
            result["sz399006_change_percent"] = value
    return result


async def _safe_get(client: httpx.AsyncClient, path: str, params: dict[str, Any]) -> Any:
    try:
        response = await client.get(path, params=params)
        response.raise_for_status()
        return response.json()
    except Exception as exc:  # noqa: BLE001 - market context is optional
        log.warning("market environment unavailable path=%s error=%s", path, exc)
        return None


async def fetch_market_environment() -> dict[str, Any]:
    """Fetch only sentiment level and two broad-index changes."""
    timeout = httpx.Timeout(MARKET_ENV_TIMEOUT_SECONDS, connect=3.0)
    async with httpx.AsyncClient(base_url=INTERNAL_BASE_URL, timeout=timeout) as client:
        sentiment_payload, quote_payload = await asyncio.gather(
            _safe_get(client, "/api/v1/sentiment/analysis", {}),
            _safe_get(
                client,
                "/api/v1/realtime/quotes",
                {"symbols": "sh000001,sz399006"},
            ),
        )
    return {
        "sentiment_level": _extract_sentiment_level(sentiment_payload),
        **_extract_market_changes(quote_payload),
    }


SYSTEM_PROMPT = """你是投研报告文字编辑，只根据【数据摘要】写解读，不得引入摘要外的事实或数字。

【数字纪律】
1. 所有数字必须按摘要原样引用：正负号、整数部分、小数部分全部照抄。
2. 禁止改写：-0.3 不得写成 0.3 或 -0.30；10.9109 不得写成 10.9 或 11；不得四舍五入、不得截断小数、不得换算单位。
3. 单位只能按【字段中文映射】附加（如 %、元、倍），不得因此改动数字本身。
4. 字段值为 null / 缺测时，不得用该字段支撑任何结论，也不得臆造替代数字。

【引用格式】
bull / bear / catalysts / risks 每条必须含至少 1 个可溯源数字，格式为：
中文指标名 + 原数字 + 单位 + （字段路径=原数字）
格式示例（只学格式，数字以本次摘要为准，禁止照抄示例数字）：
“净利润同比 -67.8%（fundamental.netprofit_yoy=-67.8）”
“PE历史分位 69.5%（valuation.pe_percentile=69.5）”
中文指标名必须来自字段中文映射表；映射表没有时直接写字段路径=原数字。
conclusion、dispute 中的数字同样必须原样来自摘要，可省略括号溯源。
无法引用数字的条目直接删除，不要输出无数字的条目。
中文指标名（须来自字段中文映射）出现在条目中即视为已标注来源；risks / catalysts 同样不得省略指标名。字段路径请紧跟数字写在条目前半。

【输出契约】
只输出一个 JSON 对象，恰好六个键：conclusion、bull、bear、catalysts、risks、dispute。
- conclusion：先按规则结论模板润色，以「好/中性/差」开头，不超过 100 字，禁止操作指令。
  须与规则评级对齐（优秀/良好→好，中性→中性，警惕→差；旧词买入/增持→好、回避→差）；若判断不同，必须在 conclusion 内写明不一致及原因。
  若摘要含 profile（行业大类/周期定位/风格），结论须对齐该口径，不得另造风格或周期标签。
- bull / bear / catalysts / risks：字符串数组，每组最多 2 条，每条尽量短。
- dispute：一句话分歧，字符串。
全文合计不超过 800 字。不要为了覆盖更多数据而扩写。

【禁止】
禁止买卖指令、仓位指令或操作建议（仅指建议买入、可买入、立即卖出、应当减仓、立刻清仓、强烈推荐、操作建议等明确句式）。
允许叙事性引用（机构减持公告、估值适合买入区间、北向加仓）与 1.0 评级词（买入/增持/回避）；评级词不是买卖指令。
用好/中性/差叙事，不要给操作建议。
禁止补充摘要没有的日期、百分比或数值。禁止臆造行业分位（摘要无此字段）。
禁止输出 JSON 以外的文字。

【输出示例】
{"conclusion":"中性：盈利改善与估值分位偏高并存","bull":["ROE净资产收益率 12.5%（fundamental.roe=12.5），盈利质量仍有支撑"],"bear":["PE历史分位 80%（valuation.pe_percentile=80），估值压力仍在"],"catalysts":[],"risks":["质押比例 55%（risk.pledge_ratio=55），结构性风险需跟踪"],"dispute":"高盈利能否消化偏高估值"}
"""


def _invalidate_prompt_cache() -> None:
    global _prompt_cache
    _prompt_cache = None


def _read_prompt_override() -> str | None:
    """Read the optional prompt override, avoiding repeated file I/O when unchanged."""
    global _prompt_cache
    path = Path(PROMPT_OVERRIDE_PATH)
    path_key = str(path)
    try:
        stat = path.stat()
    except FileNotFoundError:
        marker = (path_key, -1, -1)
        if _prompt_cache is not None and _prompt_cache[:3] == marker:
            return _prompt_cache[3]
        _prompt_cache = (*marker, None)
        return None
    except OSError as exc:
        log.warning("onepage prompt override cannot be stat-ed path=%s error=%s", path, exc)
        _prompt_cache = None
        return None

    marker = (path_key, stat.st_mtime_ns, stat.st_size)
    if _prompt_cache is not None and _prompt_cache[:3] == marker:
        return _prompt_cache[3]

    try:
        value = path.read_text(encoding="utf-8")
    except (OSError, UnicodeError) as exc:
        log.warning("onepage prompt override cannot be read path=%s error=%s", path, exc)
        _prompt_cache = (*marker, None)
        return None

    custom = value if value.strip() else None
    _prompt_cache = (*marker, custom)
    return custom


def get_prompt_state() -> dict[str, Any]:
    """Return the effective prompt plus enough state for the prompt editor."""
    custom = _read_prompt_override()
    return {
        "system_prompt": custom if custom is not None else SYSTEM_PROMPT,
        "is_custom": custom is not None,
        "default": SYSTEM_PROMPT,
    }


def get_effective_system_prompt() -> str:
    return str(get_prompt_state()["system_prompt"])


def _save_prompt_override(value: str) -> None:
    path = Path(PROMPT_OVERRIDE_PATH)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary_name = tempfile.mkstemp(
        prefix=f".{path.name}.",
        dir=str(path.parent),
        text=True,
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(value)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary_name, path)
    finally:
        try:
            os.unlink(temporary_name)
        except FileNotFoundError:
            pass
    _invalidate_prompt_cache()


def _delete_prompt_override() -> None:
    path = Path(PROMPT_OVERRIDE_PATH)
    path.unlink(missing_ok=True)
    _invalidate_prompt_cache()


def _summary_leaf_paths(value: Any, prefix: str = "") -> list[str]:
    if isinstance(value, Mapping):
        paths: list[str] = []
        for key, child in value.items():
            path = f"{prefix}.{key}" if prefix else str(key)
            paths.extend(_summary_leaf_paths(child, path))
        return paths
    return [prefix] if prefix else []


def _field_mapping_for_summary(summary: Mapping[str, Any]) -> dict[str, dict[str, str]]:
    mapping: dict[str, dict[str, str]] = {}
    for path in _summary_leaf_paths(summary):
        mapping[path] = dict(
            FIELD_PATH_LABELS.get(path, {"name": path, "unit": ""})
        )
    return mapping


_SUMMARY_ARRAY_LIMITS: tuple[tuple[tuple[str, ...], int], ...] = (
    (("factors", "history"), 60),
    (("research", "records"), 10),
    (("valuation", "history"), 120),
    (("fundamental", "cashflow_history"), 4),
    (("kline", "ohlc_qfq"), 120),
    (("kline", "ohlc"), 120),
    (("northbound", "items"), 60),
    (("events", "dividend", "items"), 20),
)
_RESEARCH_PATH = ("research", "records")
_RESEARCH_DATE_KEYS = (
    "date",
    "publishDate",
    "publish_date",
    "pub_date",
    "publishTime",
    "publish_time",
)


def _research_date_value(item: Any) -> tuple[int, str]:
    if not isinstance(item, Mapping):
        return (0, "")
    for key in _RESEARCH_DATE_KEYS:
        value = item.get(key)
        if value not in (None, ""):
            text = str(value).strip()
            digits = "".join(character for character in text if character.isdigit())
            return (1, digits or text)
    return (0, "")


def _get_path_value(summary: Mapping[str, Any], path: tuple[str, ...]) -> Any:
    value: Any = summary
    for key in path:
        if not isinstance(value, Mapping):
            return None
        value = value.get(key)
    return value


def _set_path_value(summary: dict[str, Any], path: tuple[str, ...], value: Any) -> bool:
    parent: Any = summary
    for key in path[:-1]:
        if not isinstance(parent, dict):
            return False
        parent = parent.get(key)
    if not isinstance(parent, dict):
        return False
    parent[path[-1]] = value
    return True


def _iter_list_paths(
    value: Any,
    path: tuple[str, ...] = (),
) -> list[tuple[tuple[str, ...], list[Any]]]:
    if isinstance(value, list):
        return [(path, value)]
    if not isinstance(value, Mapping):
        return []
    paths: list[tuple[tuple[str, ...], list[Any]]] = []
    for key, child in value.items():
        paths.extend(_iter_list_paths(child, (*path, str(key))))
    return paths


def _recent_items(items: list[Any], count: int, path: tuple[str, ...]) -> list[Any]:
    if count <= 0:
        return []
    if path == _RESEARCH_PATH:
        return items[:count]
    return items[-count:]


def _prompt_text(summary: Mapping[str, Any]) -> str:
    market_env = summary.get("market_env") if isinstance(summary, Mapping) else {}
    events = summary.get("events") if isinstance(summary, Mapping) else {}
    serialized = json.dumps(summary, ensure_ascii=False, separators=(",", ":"))
    field_mapping = json.dumps(
        _field_mapping_for_summary(summary),
        ensure_ascii=False,
        separators=(",", ":"),
    )
    return (
        "【数据摘要】\n"
        f"{serialized}\n"
        "【字段中文映射】\n"
        f"{field_mapping}\n"
        "【市场环境】\n"
        f"{json.dumps(market_env, ensure_ascii=False, separators=(',', ':'))}\n"
        "【事件】\n"
        f"{json.dumps(events, ensure_ascii=False, separators=(',', ':'))}\n"
        "【输出要求】只输出六键 JSON。数字必须与摘要完全一致（含正负号与全部小数位），"
        "引用格式为「中文指标名 原数字（字段路径=原数字）」。conclusion≤100字，"
        "以好/中性/差开头，须与 score.rating 对齐或写明不一致原因。"
        "禁止明确操作建议（建议买入/可买入/立即卖出），允许叙事性引用与 1.0 评级词。"
    )


def _truncate_summary_for_llm(
    summary: Mapping[str, Any],
    max_length: int = MAX_USER_PROMPT_LENGTH,
) -> dict[str, Any]:
    """Copy a summary and reduce history arrays before sending it to the LLM.

    The aggregate response is also used by the page, so this function never
    mutates its input.  Known high-volume fields get explicit recent-item
    limits first; a second pass reduces the largest remaining arrays until
    the complete prompt, including mappings and duplicated event context, fits
    the model input budget.
    """
    if not isinstance(summary, Mapping):
        return {}

    truncated = deepcopy(dict(summary))
    for path, limit in _SUMMARY_ARRAY_LIMITS:
        items = _get_path_value(truncated, path)
        if not isinstance(items, list):
            continue
        if path == _RESEARCH_PATH:
            items = sorted(
                items,
                key=_research_date_value,
                reverse=True,
            )
        _set_path_value(truncated, path, _recent_items(items, limit, path))

    target_length = max(int(max_length), 0)
    while len(_prompt_text(truncated)) > target_length:
        candidates: list[tuple[int, int, tuple[str, ...], list[Any]]] = []
        for path, items in _iter_list_paths(truncated):
            if items:
                serialized_length = len(
                    json.dumps(items, ensure_ascii=False, separators=(",", ":"))
                )
                candidates.append((serialized_length, len(items), path, items))
        if not candidates:
            break

        _, item_count, path, items = max(candidates, key=lambda item: item[:2])
        reduced_count = item_count // 2
        if reduced_count == item_count:
            reduced_count -= 1
        _set_path_value(truncated, path, _recent_items(items, reduced_count, path))

    return truncated


def build_user_prompt(summary: Mapping[str, Any]) -> str:
    return _prompt_text(_truncate_summary_for_llm(summary))


def _normalise_numeric(value: str) -> str | None:
    cleaned = value.replace(",", "").rstrip("%").strip()
    try:
        number = Decimal(cleaned)
    except InvalidOperation:
        return None
    if not number.is_finite():
        return None
    return format(number.normalize(), "f")


NUMBER_RE = re.compile(r"(?<![A-Za-z_])[-+]?\d+(?:,\d{3})*(?:\.\d+)?")
DATE_CONTEXT_RE = re.compile(r"\d{4}\s*[-/.年]\s*\d{1,2}\s*[-/.月]\s*\d{1,2}")
INDICATOR_PERIOD_RE = re.compile(r"(?:RSI|MA|均线)\s*[（(]\s*\d+(?:\.\d+)?\s*[）)]", re.IGNORECASE)
COUNT_SUFFIXES = "条项个点家只次期日天月年方面"


def _is_exception_number(text: str, start: int, end: int, token: str) -> bool:
    raw = token.replace(",", "").rstrip("%")
    try:
        integer = int(raw)
    except ValueError:
        integer = None
    if integer is not None and len(raw) == 4 and 1900 <= integer <= 2100:
        return True
    context = text[max(0, start - 8) : min(len(text), end + 12)]
    if DATE_CONTEXT_RE.search(context):
        return True
    if INDICATOR_PERIOD_RE.search(context):
        return True
    if start > 0 and text[start - 1] == "第":
        return True
    if end < len(text) and text[end] in COUNT_SUFFIXES:
        return True
    # JSON-array prose occasionally uses an ordinal marker such as "1.".
    if end < len(text) and text[end] in ".、)）" and text[:start].rstrip().endswith(("[", "\n")):
        return True
    # A 股解读里 1-100 的整数几乎总是涨跌幅/百分比语境（如 -5、80、3 成），
    # 未命中源数时宽容放行；>100 的整数（如编造的 440）仍严格拒绝防编造。
    if integer is not None and 0 < abs(integer) <= 100:
        return True
    # 百分比语境：模型常写「若股息率跌破 3.5%」这类证伪阈值。
    # 紧邻 % 且绝对值 ≤100 的小数与整数一并放行；>100% 仍拒绝。
    if end < len(text) and text[end] == "%":
        try:
            magnitude = abs(Decimal(token.replace(",", "").rstrip("%")))
        except InvalidOperation:
            magnitude = None
        if magnitude is not None and 0 < magnitude <= 100:
            return True
    return False


def _source_number_set(summary: Mapping[str, Any]) -> set[str]:
    serialized = json.dumps(summary, ensure_ascii=False, separators=(",", ":"))
    return {
        normalised
        for match in NUMBER_RE.finditer(serialized)
        if (normalised := _normalise_numeric(match.group(0))) is not None
    }


def _number_is_traceable(normalised: str, source_numbers: set[str]) -> bool:
    """Allow exact matches, sign-flipped quotes, and truncated decimals."""
    if normalised in source_numbers:
        return True
    abs_n = normalised.lstrip("-")
    for src in source_numbers:
        abs_s = src.lstrip("-")
        if abs_n == abs_s:
            return True
        # 10.9109 → 10.9 / 7.3073 → 7.3 这类截断展示
        if "." in abs_n and len(abs_n) >= 3 and abs_s.startswith(abs_n):
            return True
    return False


def _is_field_name_token(name: str) -> bool:
    """English keys need 3+ chars to avoid matching ``pb``/``ma``; 2-char CJK labels are specific."""
    if len(name) >= 3:
        return True
    return len(name) >= 2 and any("\u4e00" <= character <= "\u9fff" for character in name)


def _source_field_names(summary: Mapping[str, Any]) -> set[str]:
    names: set[str] = set()

    def visit(value: Any, path: str) -> None:
        if isinstance(value, Mapping):
            for key, child in value.items():
                child_path = f"{path}.{key}" if path else str(key)
                names.add(child_path.lower())
                names.add(str(key).lower())
                visit(child, child_path)

    visit(summary, "")
    # 当前提示词要求写「中文指标名」，模型常省略括号内英文字段路径。
    # 映射表中文名必须视为可溯源字段，否则 risks/catalysts 会被整页误杀。
    for path, meta in FIELD_PATH_LABELS.items():
        names.add(path.lower())
        label = str(meta.get("name") or "").strip()
        if label:
            names.add(label.lower())
    return names


def _contains_traceable_number(text: str, source_numbers: set[str]) -> bool:
    for match in NUMBER_RE.finditer(text):
        normalised = _normalise_numeric(match.group(0))
        if normalised is not None and _number_is_traceable(normalised, source_numbers):
            return True
    return False


def _validate_numeric_traceability(output: Mapping[str, Any], summary: Mapping[str, Any]) -> None:
    serialized = json.dumps(output, ensure_ascii=False, separators=(",", ":"))
    source_numbers = _source_number_set(summary)
    for match in NUMBER_RE.finditer(serialized):
        normalised = _normalise_numeric(match.group(0))
        if normalised is None:
            continue
        if _number_is_traceable(normalised, source_numbers) or _is_exception_number(
            serialized, match.start(), match.end(), match.group(0)
        ):
            continue
        context = serialized[max(0, match.start() - 24) : match.end() + 12]
        raise ValueError(f"untraceable number: {match.group(0)} in …{context}…")

    field_names = _source_field_names(summary)
    # Bull/bear/risks are evidence bullets and must always carry a number.
    # Catalysts may be a qualitative event label; when a catalyst does contain
    # a number, it is held to the same source-field rule.
    for key in ("bull", "bear", "risks"):
        values = output.get(key)
        if not isinstance(values, list):
            continue
        for item in values:
            text = str(item)
            if not text.strip():
                continue
            if not _contains_traceable_number(text, source_numbers):
                raise ValueError(f"{key} item lacks a traceable number in …{text[:80]}…")
            lowered = text.lower()
            if not any(name in lowered for name in field_names if _is_field_name_token(name)):
                raise ValueError(f"{key} item lacks a source field name in …{text[:80]}…")

    catalysts = output.get("catalysts")
    if isinstance(catalysts, list):
        for item in catalysts:
            text = str(item)
            if not any(NUMBER_RE.finditer(text)):
                continue
            if not _contains_traceable_number(text, source_numbers):
                raise ValueError(f"catalysts item lacks a traceable number in …{text[:80]}…")
            lowered = text.lower()
            if not any(name in lowered for name in field_names if _is_field_name_token(name)):
                raise ValueError(f"catalysts item lacks a source field name in …{text[:80]}…")


def _parse_json_object(content: str) -> dict[str, Any]:
    text = content.strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text, flags=re.IGNORECASE | re.DOTALL).strip()
    try:
        parsed = json.loads(text)
        if isinstance(parsed, dict):
            return parsed
    except json.JSONDecodeError:
        pass

    decoder = json.JSONDecoder()
    for index, char in enumerate(text):
        if char != "{":
            continue
        try:
            parsed, _ = decoder.raw_decode(text[index:])
        except json.JSONDecodeError:
            continue
        if isinstance(parsed, dict):
            return parsed
    raise ValueError("DeepSeek response is not a JSON object")


def _total_chars(parsed: Mapping[str, Any]) -> int:
    return sum(
        len(value) if isinstance(value, str) else sum(len(item) for item in value)
        for value in parsed.values()
    )


def _truncate_overlong(parsed: dict[str, Any], limit: int = 800) -> None:
    """超 800 字不降级：先固定各键上限，再从最长项逐步削减到 limit 内。

    conclusion 不在此处按软上限截断，避免句末切到数字。
    """
    parsed["dispute"] = parsed["dispute"][:120]
    for key in ("bull", "bear", "catalysts", "risks"):
        parsed[key] = [item[:120] for item in parsed[key]]
    guard = 0
    while _total_chars(parsed) > limit and guard < 30:
        best_key: str | None = None
        best_idx = -1
        best_len = 0
        for key in ("bull", "bear", "catalysts", "risks", "dispute"):
            items = [parsed["dispute"]] if key == "dispute" else parsed[key]
            for idx, item in enumerate(items):
                if len(item) > best_len:
                    best_len, best_key, best_idx = len(item), key, idx
        if best_key is None:
            break
        new_len = max(20, best_len - 20)
        if best_key == "dispute":
            parsed["dispute"] = parsed["dispute"][:new_len]
        else:
            parsed[best_key][best_idx] = parsed[best_key][best_idx][:new_len]
        guard += 1


def contains_action_advice(text: str) -> bool:
    """True only for explicit action-suggestion phrasing.

    Narrative citations (机构减持公告、适合买入区间、北向加仓) and 1.0 rating
    words (买入/增持/回避) must not trip this check.
    """
    return bool(_ACTION_ADVICE_RE.search(text or ""))


def validate_interpretation(content: str, summary: Mapping[str, Any]) -> dict[str, Any]:
    """Parse and enforce the six-key, length, instruction, and number rules."""
    parsed = _parse_json_object(content)
    if set(parsed) != set(REQUIRED_KEYS):
        raise ValueError("output must contain exactly the six interpretation keys")
    if not isinstance(parsed["conclusion"], str):
        raise ValueError("conclusion must be a string")
    # 提示词建议 ≤100 字，但不再硬截断；仅超硬上限才拒绝。
    if len(parsed["conclusion"]) > CONCLUSION_HARD_MAX_CHARS:
        raise ValueError("conclusion exceeds 500 characters")
    for key in ("bull", "bear", "catalysts", "risks"):
        if not isinstance(parsed[key], list) or not all(isinstance(item, str) for item in parsed[key]):
            raise ValueError(f"{key} must be a string array")
    if not isinstance(parsed["dispute"], str):
        raise ValueError("dispute must be a string")
    if contains_action_advice(json.dumps(parsed, ensure_ascii=False)):
        raise ValueError("buy/sell instruction is not allowed")
    # 先溯源再截断：当前分析师提示词条目前半常是判断句、字段路径在后半，
    # 若先按 120 字截断会误杀「lacks a source field name」。
    _validate_numeric_traceability(parsed, summary)
    if _total_chars(parsed) > 800:
        # 模型偶发超 800 字：截断保留可用结果，避免整页降级（与 conclusion 截断同理）
        _truncate_overlong(parsed, limit=800)
    return parsed


def _llm_api_key() -> str | None:
    key = str(llm_settings.get_effective_settings().get("api_key") or "").strip()
    return key or None


def _deepseek_api_key() -> str | None:
    """Backward-compatible alias used by older tests."""
    return _llm_api_key()


def _chat_completions_url(base_url: str) -> str:
    cleaned = (base_url or DEEPSEEK_DEFAULT_BASE_URL).strip().rstrip("/")
    return cleaned if cleaned.endswith("/chat/completions") else f"{cleaned}/chat/completions"


def _reason_message(reason: str | None, detail: str | None = None) -> str:
    labels = {
        "no_api_key": "未配置 API Key，请在 OnePage「设置」中填写 base_url / api_key / model",
        "llm_http_error": "直连 LLM API 返回错误",
        "llm_timeout": "直连 LLM API 超时",
        "llm_invalid_response": "LLM 返回内容无法通过校验",
        "llm_unavailable": "AI 解读服务暂不可用",
        "aggregate_unavailable": "个股聚合数据不可用，无法生成解读",
        "cache_hit": "命中持久化缓存",
    }
    base = labels.get(reason or "", "AI 解读失败")
    if detail:
        return f"{base}：{detail[:240]}"
    return base


def _unpack_llm_result(result: Any) -> tuple[str, str, dict[str, Any] | None]:
    """Accept ``(content, model)`` or ``(content, model, usage)`` from callers/tests."""
    if isinstance(result, tuple) and len(result) >= 3:
        content, model_name, usage = result[0], result[1], result[2]
        return str(content), str(model_name), usage if isinstance(usage, Mapping) else None
    if isinstance(result, tuple) and len(result) == 2:
        return str(result[0]), str(result[1]), None
    raise TypeError("LLM result must be a 2-tuple or 3-tuple")


async def _call_llm(system_prompt: str | None, user_prompt: str) -> tuple[str, str, dict[str, Any]]:
    """Call the configured OpenAI-compatible chat completions API directly.

    Returns ``(content, model_name, usage_payload)``.
    """
    system_prompt = system_prompt if system_prompt is not None else get_effective_system_prompt()
    settings = llm_settings.get_effective_settings()
    api_key = str(settings.get("api_key") or "").strip()
    if not api_key:
        raise InterpretUnavailable("API Key is not configured")
    model = str(settings.get("model") or DEEPSEEK_MODEL)
    base_url = str(settings.get("base_url") or DEEPSEEK_DEFAULT_BASE_URL)
    timeout = httpx.Timeout(
        float(os.getenv("DEEPSEEK_TIMEOUT_SECONDS", str(DEEPSEEK_TIMEOUT_SECONDS))),
        connect=5.0,
    )
    max_tokens = int(os.getenv("DEEPSEEK_MAX_TOKENS", str(DEEPSEEK_MAX_TOKENS)))
    # OnePage 解读输出很短；环境里过大的 max_tokens 会拖慢并易超时
    max_tokens = max(256, min(max_tokens, 2048))
    payload: dict[str, Any] = {
        "model": model,
        "temperature": 0.1,
        "max_tokens": max_tokens,
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ],
    }
    # deepseek-v4 默认会开启 thinking，且 reasoning 会占满 max_tokens，导致 content 为空。
    # 默认显式关闭；需要时设 DEEPSEEK_THINKING=enabled。
    if "deepseek" in model.lower() or "deepseek" in base_url.lower():
        thinking_mode = os.getenv("DEEPSEEK_THINKING", "").strip().lower()
        if thinking_mode in {"1", "true", "enabled", "on"}:
            payload["thinking"] = {
                "type": "enabled",
                "effort": os.getenv("DEEPSEEK_THINKING_EFFORT", "high"),
            }
        else:
            payload["thinking"] = {"type": "disabled"}
    try:
        async with httpx.AsyncClient(timeout=timeout) as client:
            response = await client.post(
                _chat_completions_url(base_url),
                headers={
                    "Authorization": f"Bearer {api_key}",
                    "Content-Type": "application/json",
                },
                json=payload,
            )
            response.raise_for_status()
            body = response.json()
    except httpx.TimeoutException as exc:
        raise TimeoutError(f"LLM API timeout: {exc}") from exc
    except httpx.HTTPStatusError as exc:
        detail = exc.response.text[:300] if exc.response is not None else ""
        raise RuntimeError(
            f"LLM API HTTP {exc.response.status_code}: {detail}"
        ) from exc
    except httpx.HTTPError as exc:
        raise RuntimeError(f"LLM API unavailable: {exc}") from exc

    choices = body.get("choices") if isinstance(body, Mapping) else None
    if not isinstance(choices, list) or not choices:
        raise ValueError("LLM response has no choices")
    message = choices[0].get("message") if isinstance(choices[0], Mapping) else None
    content = message.get("content") if isinstance(message, Mapping) else None
    if isinstance(content, list):
        content = "".join(
            str(item.get("text", "")) if isinstance(item, Mapping) else str(item)
            for item in content
        )
    if not isinstance(content, str) or not content.strip():
        raise ValueError("LLM response has empty content")
    usage_payload = token_cost.build_usage_payload(
        body.get("usage") if isinstance(body, Mapping) else None,
        model=model,
        base_url=base_url,
        settings=settings,
    )
    return content, model, usage_payload


async def _call_deepseek(system_prompt: str | None, user_prompt: str) -> str:
    """Backward-compatible wrapper used by existing unit tests."""
    content, _model, _usage = _unpack_llm_result(await _call_llm(system_prompt, user_prompt))
    return content


def _trade_date(aggregate: Mapping[str, Any]) -> str:
    value = aggregate.get("as_of")
    if value not in (None, ""):
        return str(value)[:10]
    snapshot = aggregate.get("snapshot")
    if isinstance(snapshot, Mapping) and snapshot.get("trade_date"):
        return str(snapshot["trade_date"])[:10]
    return time.strftime("%Y-%m-%d")


def conclusion_tone(conclusion: Any) -> str | None:
    """Map an AI conclusion to 好 / 中性 / 差, or None when unlabelled."""
    text = str(conclusion or "").strip()
    if not text or text.startswith("解读已失效"):
        return None
    head = text[:16]
    if head.startswith("中性") or "中性" in head[:8]:
        return "中性"
    if head.startswith("好") or any(token in head for token in ("看好", "偏多")):
        return "好"
    if head.startswith("差") or any(token in head for token in ("偏差", "偏空", "看空")):
        return "差"
    return None


def viewpoints_disagree(rating: Any, conclusion: Any) -> bool:
    """True when rule rating tone and AI conclusion tone are both known and differ."""
    expected = RATING_TONE.get(str(rating or ""))
    actual = conclusion_tone(conclusion)
    return bool(expected and actual and expected != actual)


def annotate_rating_disagreement(conclusion: Any, rating: Any) -> str:
    """Append an explicit mismatch note when rule rating and AI tone differ."""
    text = str(conclusion or "")
    if not viewpoints_disagree(rating, text) or "不一致" in text:
        return text
    suffix = f"（与规则{rating}不一致）"
    return text + suffix


def _score_metadata(aggregate: Mapping[str, Any]) -> dict[str, Any]:
    score = aggregate.get("score") if isinstance(aggregate.get("score"), Mapping) else {}
    return {"score": score.get("total"), "rating": score.get("rating")}


def _fallback(
    aggregate: Mapping[str, Any],
    *,
    reason: str | None = None,
    detail: str | None = None,
) -> dict[str, Any]:
    message = _reason_message(reason, detail)
    cards = aggregate.get("cards") if isinstance(aggregate.get("cards"), Mapping) else {}
    industry = aggregate.get("industry") if isinstance(aggregate.get("industry"), Mapping) else {}
    valuation = aggregate.get("valuation") if isinstance(aggregate.get("valuation"), Mapping) else {}
    rule_text = str(aggregate.get("rule_conclusion") or "").strip()
    if not rule_text and (cards or aggregate.get("name")):
        rule_text = build_rule_conclusion(
            name=str(aggregate.get("name") or "") or None,
            industry_label=industry.get("label") if isinstance(industry, Mapping) else None,
            cards=cards if isinstance(cards, Mapping) else {},
            rating=(aggregate.get("score") or {}).get("rating") if isinstance(aggregate.get("score"), Mapping) else None,
            pe_percentile=valuation.get("pe_percentile") if isinstance(valuation, Mapping) else None,
            profile=aggregate.get("profile") if isinstance(aggregate.get("profile"), Mapping) else None,
        )
    result = {
        "conclusion": rule_text or message,
        "bull": [],
        "bear": [],
        "catalysts": [],
        "risks": [],
        "dispute": message,
        "is_fallback": True,
        "source": "rule-fallback",
        "message": message,
    }
    if reason:
        result["reason"] = reason
    if detail:
        result["error_detail"] = str(detail)[:300]
    result.update(_score_metadata(aggregate))
    result.update({"code": aggregate.get("code"), "trade_date": _trade_date(aggregate)})
    result["view_disagree"] = False
    token_cost.apply_usage(result, None, is_fallback=True, model=str(result.get("source") or ""))
    return result


def _with_metadata(
    core: Mapping[str, Any],
    aggregate: Mapping[str, Any],
    *,
    source: str | None = None,
    from_cache: bool = False,
    usage: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    settings = llm_settings.get_effective_settings()
    result = {key: core.get(key) for key in REQUIRED_KEYS}
    result.update({
        "is_fallback": False,
        "source": source or str(settings.get("model") or DEEPSEEK_MODEL),
        "from_cache": from_cache,
    })
    result.update(_score_metadata(aggregate))
    result.update({"code": aggregate.get("code"), "trade_date": _trade_date(aggregate)})
    result["conclusion"] = annotate_rating_disagreement(result.get("conclusion"), result.get("rating"))
    result["view_disagree"] = viewpoints_disagree(result.get("rating"), result.get("conclusion"))
    token_cost.apply_usage(
        result,
        usage or {key: core.get(key) for key in ("tokens", "cost_cny", "model", "price_note") if key in core},
        from_cache=from_cache,
        model=source or str(settings.get("model") or DEEPSEEK_MODEL),
    )
    return result


def _cached_interpret(code: str, aggregate: Mapping[str, Any]) -> dict[str, Any] | None:
    """Return a cached interpretation when trade_date still matches.

    成功与降级结果都可命中：避免每次打开页面都对不可用的 LLM 反复重试；
    用户可通过「重新评估」(refresh=true) 强制重建。
    """
    entry = page_cache.load(code)
    if entry is None:
        return None
    interpret = entry.get("interpret")
    if not isinstance(interpret, Mapping):
        return None
    cached_as_of = str(entry.get("as_of") or "")[:10]
    current_as_of = _trade_date(aggregate)
    if cached_as_of and current_as_of and cached_as_of != current_as_of:
        return None
    if page_cache.is_interpret_expired(entry):
        return None
    return dict(interpret)


async def interpret_for_aggregate(
    code: str,
    aggregate: Mapping[str, Any],
    *,
    refresh: bool = False,
    allow_unavailable: bool = False,
) -> dict[str, Any]:
    """Return a validated interpretation for an already-fetched aggregate."""
    system_prompt = get_effective_system_prompt()
    api_key = _llm_api_key()
    if not api_key:
        fallback = _fallback(aggregate, reason="no_api_key")
        if allow_unavailable:
            return fallback
        raise InterpretUnavailable(fallback["message"])

    if not refresh:
        cached = _cached_interpret(code, aggregate)
        if cached is not None:
            cached_source = str(cached.get("source") or "").strip() or None
            if cached.get("is_fallback"):
                result = dict(cached)
                result["from_cache"] = True
                result.update(_score_metadata(aggregate))
                result["code"] = aggregate.get("code")
                result["trade_date"] = _trade_date(aggregate)
                result["view_disagree"] = False
                token_cost.apply_usage(result, result, from_cache=True, model=cached_source)
                return result
            return _with_metadata(cached, aggregate, source=cached_source, from_cache=True)

    last_error: Exception | None = None
    collected_usage: dict[str, Any] | None = None
    try:
        market_env = await fetch_market_environment()
        validation_summary = build_interpret_summary(aggregate, market_env)
        user_prompt = build_user_prompt(validation_summary)
        for attempt in range(2):
            try:
                content, model_name, usage_payload = _unpack_llm_result(
                    await _call_llm(system_prompt, user_prompt)
                )
                collected_usage = token_cost.add_usage(collected_usage, usage_payload)
                core = validate_interpretation(content, validation_summary)
                result = _with_metadata(
                    core,
                    aggregate,
                    source=model_name,
                    from_cache=False,
                    usage=collected_usage,
                )
                page_cache.save(code, aggregate=dict(aggregate), interpret=result)
                return result
            except Exception as exc:  # noqa: BLE001 - one corrective retry is required
                last_error = exc
                if attempt == 0:
                    user_prompt += (
                        "\n【纠错】上次输出未通过校验："
                        f"{str(exc)[:180]}。请重新输出严格六键 JSON；"
                        "数字必须按摘要原样引用（不改符号、不截断小数）；"
                        "并在 bull、bear、catalysts、risks 每一条非空字符串中写出‘中文指标名 原数字（字段路径=原数字）’；"
                        "conclusion≤100字且禁止明确操作建议句式（允许叙事性引用与1.0评级词）；"
                        "无法引用数字的条目直接删除或把该数组置空。"
                    )
        if last_error is not None:
            log.warning("LLM interpretation failed code=%s error=%s", code, last_error)
    except Exception as exc:  # noqa: BLE001 - an AI failure must not break OnePage
        last_error = exc
        log.warning("OnePage interpretation unavailable code=%s error=%s", code, exc)

    detail = str(last_error)[:300] if last_error else None
    if isinstance(last_error, TimeoutError):
        reason = "llm_timeout"
    elif isinstance(last_error, InterpretUnavailable):
        reason = "no_api_key"
    elif isinstance(last_error, ValueError):
        reason = "llm_invalid_response"
    elif isinstance(last_error, RuntimeError) and detail and "HTTP" in detail:
        reason = "llm_http_error"
    else:
        reason = "llm_unavailable"
    fallback = _fallback(aggregate, reason=reason, detail=detail)
    token_cost.apply_usage(fallback, collected_usage, is_fallback=True)
    # 失败结果不覆盖已有成功缓存；仅在无成功解读时写入，便于页面展示明确原因
    existing = page_cache.load(code)
    if existing is None or not isinstance(existing.get("interpret"), Mapping) or existing["interpret"].get("is_fallback"):
        page_cache.save(code, aggregate=dict(aggregate), interpret=fallback)
    return fallback


async def _get_aggregate(code: str, *, refresh: bool = False) -> dict[str, Any]:
    result = await aggregate_onepage(code=code, refresh=refresh)
    if isinstance(result, dict):
        return result
    body = getattr(result, "body", b"")
    try:
        detail = json.loads(body.decode("utf-8")) if body else {}
    except (UnicodeDecodeError, json.JSONDecodeError):
        detail = {}
    raise ValueError(str(detail.get("detail") or detail.get("error") or "aggregate unavailable"))


@router.get("/onepage/prompt")
async def get_onepage_prompt() -> dict[str, Any]:
    """Return the current global OnePage system prompt and its default."""
    return get_prompt_state()


@router.put("/onepage/prompt")
async def update_onepage_prompt(request: PromptUpdateRequest) -> Any:
    """Persist a global prompt override, or reset it with an empty value."""
    if request.reset:
        try:
            _delete_prompt_override()
        except OSError as exc:
            log.exception("failed to reset onepage prompt: %s", exc)
            return JSONResponse(
                status_code=500,
                content={"error": "prompt_reset_failed", "detail": "无法恢复内置提示词"},
            )
        return {"ok": True, "is_custom": False}

    if request.system_prompt is None:
        return JSONResponse(
            status_code=400,
            content={"error": "bad_prompt", "detail": "system_prompt 必须是字符串"},
        )
    if len(request.system_prompt) > MAX_SYSTEM_PROMPT_LENGTH:
        return JSONResponse(
            status_code=400,
            content={
                "error": "prompt_too_long",
                "detail": f"system_prompt 长度不能超过 {MAX_SYSTEM_PROMPT_LENGTH} 个字符",
            },
        )

    if not request.system_prompt.strip():
        try:
            _delete_prompt_override()
        except OSError as exc:
            log.exception("failed to clear empty onepage prompt: %s", exc)
            return JSONResponse(
                status_code=500,
                content={"error": "prompt_reset_failed", "detail": "无法恢复内置提示词"},
            )
        return {"ok": True, "is_custom": False}

    try:
        _save_prompt_override(request.system_prompt)
    except OSError as exc:
        log.exception("failed to save onepage prompt: %s", exc)
        return JSONResponse(
            status_code=500,
            content={"error": "prompt_save_failed", "detail": "无法保存提示词"},
        )
    return {"ok": True, "is_custom": True}


@router.delete("/onepage/prompt")
async def delete_onepage_prompt() -> Any:
    """Remove the global override and return to the built-in prompt."""
    try:
        _delete_prompt_override()
    except OSError as exc:
        log.exception("failed to delete onepage prompt: %s", exc)
        return JSONResponse(
            status_code=500,
            content={"error": "prompt_reset_failed", "detail": "无法恢复内置提示词"},
        )
    return {"ok": True, "is_custom": False}


@router.get("/onepage/llm-settings")
async def get_onepage_llm_settings() -> dict[str, Any]:
    """Return OnePage-only LLM connection settings (api_key masked)."""
    return llm_settings.get_public_settings()


@router.put("/onepage/llm-settings")
async def update_onepage_llm_settings(request: LlmSettingsUpdateRequest) -> Any:
    """Persist OnePage LLM base_url / api_key / model, or reset to env defaults."""
    if request.reset:
        try:
            return {"ok": True, **llm_settings.reset_settings()}
        except OSError as exc:
            log.exception("failed to reset onepage llm settings: %s", exc)
            return JSONResponse(
                status_code=500,
                content={"error": "settings_reset_failed", "detail": "无法重置 LLM 设置"},
            )
    try:
        public = llm_settings.save_settings(
            base_url=request.base_url,
            api_key=request.api_key,
            model=request.model,
            clear_api_key=request.clear_api_key,
        )
    except ValueError as exc:
        return JSONResponse(status_code=400, content={"error": "bad_settings", "detail": str(exc)})
    except OSError as exc:
        log.exception("failed to save onepage llm settings: %s", exc)
        return JSONResponse(
            status_code=500,
            content={"error": "settings_save_failed", "detail": "无法保存 LLM 设置"},
        )
    return {"ok": True, **public}


@router.delete("/onepage/llm-settings")
async def delete_onepage_llm_settings() -> Any:
    """Clear stored OnePage LLM settings and fall back to DEEPSEEK_* env."""
    try:
        return {"ok": True, **llm_settings.reset_settings()}
    except OSError as exc:
        log.exception("failed to delete onepage llm settings: %s", exc)
        return JSONResponse(
            status_code=500,
            content={"error": "settings_reset_failed", "detail": "无法重置 LLM 设置"},
        )


@router.post("/onepage/interpret")
async def interpret(request: InterpretRequest) -> Any:
    """Generate a validated interpretation, or return a rule fallback."""
    code = (request.code or "").strip()
    if not (code.isdigit() and len(code) == 6):
        return JSONResponse(status_code=400, content={"error": "bad_code", "detail": "code 必须是 6 位数字"})
    try:
        # 聚合数据优先走同源缓存；「重新评估」由前端先 GET ?refresh=true 重建聚合，
        # 本接口的 refresh 只强制重算 AI，避免双重全量拉取导致超时。
        aggregate = await _get_aggregate(code, refresh=False)
        return await interpret_for_aggregate(
            code,
            aggregate,
            refresh=request.refresh,
            allow_unavailable=True,
        )
    except Exception as exc:  # noqa: BLE001 - keep the public contract stable
        log.warning("aggregate unavailable for interpretation code=%s error=%s", code, exc)
        return {
            "code": code,
            "trade_date": time.strftime("%Y-%m-%d"),
            **_fallback(
                {"code": code},
                reason="no_api_key" if not _llm_api_key() else "aggregate_unavailable",
                detail=str(exc)[:300],
            ),
        }


__all__ = [
    "FIELD_PATH_LABELS",
    "InterpretRequest",
    "LlmSettingsUpdateRequest",
    "PromptUpdateRequest",
    "SYSTEM_PROMPT",
    "annotate_rating_disagreement",
    "contains_action_advice",
    "build_interpret_summary",
    "build_user_prompt",
    "conclusion_tone",
    "fetch_market_environment",
    "viewpoints_disagree",
    "get_effective_system_prompt",
    "get_prompt_state",
    "interpret",
    "interpret_for_aggregate",
    "router",
    "validate_interpretation",
]
