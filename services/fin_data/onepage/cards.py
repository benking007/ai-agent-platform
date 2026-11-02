"""OnePage 2.0 五维卡片聚合。

只做确定性计算，不访问网络。缺测项保持 ``None`` 并标注「数据缺失」，
不得把缺失写成 0；应收等科目未披露时才按 0 并标「未披露」。
空的分红/回购/解禁/拐点/公告关键词用「无记录」类文案，不写成缺失。
金融及部分行业（地产/建筑/钢铁等）科目与亏损股估值标「不适用」。
行业分位预热失败标 reason=peers_* 并展示「稍后自动回填」，不与「数据缺失」混用。
"""

from __future__ import annotations

import os
from collections.abc import Iterable, Mapping
from typing import Any

from .calculator import (
    DIMENSION_KEYS,
    SCORE_LABELS,
    ar_to_revenue_score,
    average_available_scores,
    calculate_score,
    capex_to_depr_score,
    cfo_positive_score,
    cfo_to_ni_score,
    cfo_to_revenue_score,
    contract_liab_to_rev_score,
    dividend_yield_score,
    ebitda_interest_coverage_score,
    ev_ebitda_score,
    forward_pe_score,
    goodwill_to_equity_score,
    gross_margin_trend_score,
    growth_score,
    historical_percentile,
    interest_bearing_score,
    is_v2_score,
    margin_absolute_score,
    peg_score,
    percentile_score,
    pledge_ratio_score,
    quality_percentile_score,
    rd_exp_ratio_score,
    roe_three_year_score,
    sell_exp_ratio_score,
    yoy_versus_revenue_score,
)

INTEREST_BEARING_KEYS = (
    "st_borr",
    "lt_borr",
    "bond_payable",
    "st_bonds_payable",
    "cb_borr",
    "pledge_borr",
)
ANNOUNCEMENT_KEYWORDS = ("减持", "合同", "回购", "中标")
PERIOD_NOTE_SUFFIX = "报告期，非 TTM"
PERCENTILE_PHASE2_NOTE = "行业分位仅展示，不进主评分"
PEG_BASIS_NOTE = "PEG = PE(TTM) ÷ 未来两年 EPS 一致预期增速（百分点）；非净利润增速"
PEERS_UNAVAILABLE_DISPLAY = "行业分位暂不可用，稍后自动回填"
PEERS_UNAVAILABLE_REASONS = frozenset(
    {"peers_unavailable", "peers_not_loaded", "sample_empty"}
)
# 申万 L1 默认：金融 + 无研发披露/科目不适用的行业。ONEPAGE_NA_INDUSTRIES 可覆盖。
DEFAULT_NA_INDUSTRIES = (
    "银行",
    "非银金融",
    "房地产",
    "建筑装饰",
    "钢铁",
    "交通运输",
    "商贸零售",
    "公用事业",
)
FINANCE_NA_INDUSTRIES = ("银行", "非银金融")
FINANCE_L2_TOKENS = ("银行", "保险", "证券", "多元金融")
NA_L2_TOKENS = FINANCE_L2_TOKENS + (
    "房地产",
    "房屋建设",
    "装修装饰",
    "基础建设",
    "普钢",
    "特钢",
    "铁路公路",
    "物流",
    "航空机场",
    "航运港口",
    "一般零售",
    "专业连锁",
    "互联网电商",
    "电力",
    "燃气",
    "水务",
)
FINANCE_NA_METRIC_KEYS = frozenset(
    {
        "grossprofit_margin",
        "gross_industry_percentile",
        "sell_exp_ratio",
        "ar_to_revenue",
        "ar_yoy_vs_rev",
        "inv_yoy_vs_rev",
    }
)
RD_FCF_NA_METRIC_KEYS = frozenset({"rd_exp_ratio", "free_cashflow_trend"})
NA_INDUSTRY_METRIC_KEYS = FINANCE_NA_METRIC_KEYS | RD_FCF_NA_METRIC_KEYS


def _as_float(value: Any) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if number == number and abs(number) != float("inf") else None


def _first_value(row: Mapping[str, Any] | None, *keys: str) -> Any:
    if not isinstance(row, Mapping):
        return None
    for key in keys:
        value = row.get(key)
        if value not in (None, ""):
            return value
    return None


def _date_value(row: Mapping[str, Any]) -> str:
    for key in ("end_date", "ann_date", "float_date", "ex_date", "date", "trade_date"):
        value = row.get(key)
        if value not in (None, ""):
            return str(value)
    return ""


def _normalise_date(value: Any) -> str | None:
    if value in (None, ""):
        return None
    text = str(value)
    if len(text) == 8 and text.isdigit():
        return f"{text[:4]}-{text[4:6]}-{text[6:]}"
    if "T" in text:
        return text[:10]
    if len(text) >= 10 and text[4] == "-":
        return text[:10]
    return text


def _period_note(period: str | None) -> str | None:
    if not period:
        return None
    return f"{period} {PERIOD_NOTE_SUFFIX}"


def _sorted_rows(rows: Iterable[Mapping[str, Any]]) -> list[dict[str, Any]]:
    return sorted(
        (dict(row) for row in rows if isinstance(row, Mapping)),
        key=_date_value,
    )


def _latest_row(rows: Iterable[Mapping[str, Any]]) -> dict[str, Any]:
    ordered = _sorted_rows(rows)
    return ordered[-1] if ordered else {}


def _latest_disclosed_row(rows: Iterable[Mapping[str, Any]], *keys: str) -> dict[str, Any]:
    """Latest row where every named field is numeric. Sparse Tushare columns
    (ebitda / depr) often exist only on annual or semi reports — do not invent
    values, but do not ignore an earlier disclosed period either.
    """
    if not keys:
        return _latest_row(rows)
    for row in reversed(_sorted_rows(rows)):
        if all(_as_float(_first_value(row, key)) is not None for key in keys):
            return row
    return {}


def _items(payload: Any) -> list[dict[str, Any]]:
    if isinstance(payload, list):
        return [item for item in payload if isinstance(item, dict)]
    if not isinstance(payload, Mapping):
        return []
    for key in ("items", "records", "data"):
        value = payload.get(key)
        if isinstance(value, list):
            return [item for item in value if isinstance(item, dict)]
    return []


def _is_annual(row: Mapping[str, Any]) -> bool:
    text = str(_first_value(row, "end_date", "period") or "")
    digits = "".join(ch for ch in text if ch.isdigit())
    return len(digits) >= 8 and digits.endswith("1231")


def _yoy(current: Any, previous: Any) -> float | None:
    cur = _as_float(current)
    prev = _as_float(previous)
    if cur is None or prev is None or prev == 0:
        return None
    return (cur - prev) / abs(prev) * 100.0


def na_industry_names() -> tuple[str, ...]:
    raw = os.getenv("ONEPAGE_NA_INDUSTRIES")
    if not raw:
        return DEFAULT_NA_INDUSTRIES
    parts = tuple(part.strip() for part in raw.split(",") if part.strip())
    return parts or DEFAULT_NA_INDUSTRIES


def _label_matches(label: str, names: tuple[str, ...]) -> bool:
    text = (label or "").strip()
    if not text:
        return False
    return any(text == name or name in text for name in names)


def is_bank_industry(industry: Mapping[str, Any] | None) -> bool:
    """申万银行，不含非银金融。"""
    if not isinstance(industry, Mapping):
        return False
    text = " ".join(
        str(industry.get(key) or "") for key in ("l1", "l2", "l3", "label")
    )
    return "银行" in text


def is_finance_na_industry(industry: Mapping[str, Any] | None) -> bool:
    """申万 L1 ∈ 银行/非银金融，或 L2 含银行/保险/证券/多元金融。"""
    if not isinstance(industry, Mapping):
        return False
    l1 = str(industry.get("l1") or "")
    l2 = str(industry.get("l2") or "")
    if _label_matches(l1, FINANCE_NA_INDUSTRIES):
        return True
    return any(token in l2 for token in FINANCE_L2_TOKENS)


def is_na_industry(industry: Mapping[str, Any] | None) -> bool:
    """申万 L1/L2 命中 ONEPAGE_NA_INDUSTRIES（默认含金融+地产等），或 L2 token。"""
    if not isinstance(industry, Mapping):
        return False
    names = na_industry_names()
    l1 = str(industry.get("l1") or "")
    l2 = str(industry.get("l2") or "")
    if _label_matches(l1, names) or _label_matches(l2, names):
        return True
    return any(token in l2 for token in NA_L2_TOKENS)


def metric(
    key: str,
    label: str,
    value: Any,
    *,
    unit: str = "",
    period: str | None = None,
    tooltip: str = "",
    missing: bool | None = None,
    undisclosed: bool = False,
    not_applicable: bool = False,
    na_reason: str | None = None,
    display: str | None = None,
    in_score: bool = False,
    extra: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Build one card metric with an explicit missing/undisclosed/NA contract."""
    numeric = _as_float(value)
    is_missing = bool(missing) if missing is not None else (
        numeric is None and not undisclosed and not not_applicable
    )
    if not_applicable:
        is_missing = False
    if display is not None:
        shown = display
    elif not_applicable:
        shown = na_reason or "不适用"
    elif undisclosed:
        shown = "未披露"
    elif is_missing:
        shown = "数据缺失"
    elif numeric is None:
        shown = "数据缺失"
    elif unit == "%":
        shown = f"{numeric:.2f}%"
    elif unit == "倍":
        shown = f"{numeric:.2f}倍"
    else:
        shown = f"{numeric:.2f}{unit}"
    item = {
        "key": key,
        "label": label,
        "value": None if (is_missing and not undisclosed) or not_applicable else (
            0.0 if undisclosed and numeric is None else numeric
        ),
        "unit": unit,
        "display": shown,
        "missing": is_missing,
        "undisclosed": undisclosed,
        "not_applicable": not_applicable,
        "na_reason": na_reason,
        "period": period,
        "period_note": _period_note(period),
        "tooltip": tooltip,
        "in_score": bool(in_score),
    }
    if extra:
        # extra 常带业务字段（available/series/tags），不得覆盖指标契约键。
        # 否则业绩拐点 extra.label=转负 会把前端「业绩拐点」盖成状态词或 fallback 到英文 key。
        reserved = set(item)
        item.update((k, v) for k, v in dict(extra).items() if k not in reserved)
    return item


def _conclusion_for(score: float, templates: tuple[str, str, str]) -> str:
    if score >= 80:
        return templates[0]
    if score >= 60:
        return templates[1]
    return templates[2]


def _coverage(values: Iterable[Any]) -> float:
    items = list(values)
    if not items:
        return 0.0
    present = sum(1 for value in items if _as_float(value) is not None)
    return present / len(items)


def _annual_rows(rows: Iterable[Mapping[str, Any]], limit: int = 3) -> list[dict[str, Any]]:
    annual = [row for row in _sorted_rows(rows) if _is_annual(row)]
    return annual[-limit:]


def _same_season_previous(rows: list[dict[str, Any]], current: Mapping[str, Any]) -> dict[str, Any]:
    current_date = str(_first_value(current, "end_date") or "")
    digits = "".join(ch for ch in current_date if ch.isdigit())
    if len(digits) < 8:
        return {}
    target_year = str(int(digits[:4]) - 1)
    suffix = digits[4:8]
    for row in reversed(_sorted_rows(rows)):
        other = "".join(ch for ch in str(_first_value(row, "end_date") or "") if ch.isdigit())
        if len(other) >= 8 and other[:4] == target_year and other[4:8] == suffix:
            return row
    return {}


def build_industry(sw_payload: Any, comparable: Mapping[str, Any] | None = None) -> dict[str, Any]:
    rows = _items(sw_payload)
    latest = rows[0] if rows else {}
    comparable = comparable if isinstance(comparable, Mapping) else {}
    industry = comparable.get("industry") if isinstance(comparable.get("industry"), Mapping) else {}
    l1 = str(_first_value(latest, "l1_name") or industry.get("name") or "") or None
    l2 = str(_first_value(latest, "l2_name") or "") or None
    l3 = str(_first_value(latest, "l3_name") or "") or None
    label = " - ".join(part for part in (l1, l2) if part) or None
    return {
        "l1": l1,
        "l2": l2,
        "l3": l3,
        "label": label,
        "source": "tushare/index/member/sw" if rows else "comparable",
        "available": bool(label),
    }


def _na_metric(
    key: str,
    label: str,
    *,
    unit: str = "",
    period: str | None = None,
    tooltip: str = "",
    extra: Mapping[str, Any] | None = None,
    reason: str = "不适用",
) -> dict[str, Any]:
    note = "该行业不适用该科目口径"
    return metric(
        key,
        label,
        None,
        unit=unit,
        period=period,
        tooltip=f"{tooltip}；{note}" if tooltip else note,
        not_applicable=True,
        na_reason=reason,
        display="不适用",
        extra=extra,
    )


def _unavailable_metric(
    key: str,
    label: str,
    *,
    reason: str = "暂不可用",
    tooltip: str = "",
    extra: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    note = tooltip or "无真实数据源，不展示模拟值"
    return metric(
        key,
        label,
        None,
        tooltip=note,
        not_applicable=True,
        na_reason=reason,
        display=reason,
        extra=extra,
    )


def _profile_from(profile: Mapping[str, Any] | None, industry: Mapping[str, Any] | None):
    from .profile import build_profile

    if isinstance(profile, Mapping) and profile:
        return profile
    return build_profile(industry if isinstance(industry, Mapping) else {})


def _mapped_class(profile: Mapping[str, Any] | None) -> str | None:
    from .profile import UNMAPPED_CLASS, industry_class_of, is_mapped_class

    if not is_mapped_class(profile):
        return None
    klass = industry_class_of(profile)
    return None if klass == UNMAPPED_CLASS else klass


def _class_rules(profile: Mapping[str, Any] | None) -> dict[str, Any]:
    from .profile import class_metric_rules

    klass = _mapped_class(profile)
    return class_metric_rules(klass) if klass else {}


def _interest_bearing_sum(balance: Mapping[str, Any] | None) -> float:
    if not isinstance(balance, Mapping):
        return 0.0
    total = 0.0
    for key in INTEREST_BEARING_KEYS:
        total += _as_float(balance.get(key)) or 0.0
    return total


def _enterprise_value(snapshot: Mapping[str, Any], balance: Mapping[str, Any] | None) -> float | None:
    """EV in 元: daily_basic.total_mv(万元)×10000 + 有息负债 − 货币资金."""
    total_mv = _as_float(snapshot.get("total_mv"))
    if total_mv is None:
        return None
    cash = _as_float(_first_value(balance, "money_cap", "cash_reser_cb")) if balance else None
    return total_mv * 10000.0 + _interest_bearing_sum(balance) - (cash or 0.0)


_BANK_METRIC_SPECS = (
    ("nim", "净息差"),
    ("npl_ratio", "不良率"),
    ("provision_coverage", "拨备覆盖率"),
    ("cet1", "核心一级资本充足率"),
)


def _latest_bank_row(rows: Any) -> dict[str, Any]:
    parsed = [row for row in _sorted_rows(rows) if isinstance(row, Mapping)]
    if not parsed:
        return {}
    # Eastmoney pages are newest-first; _sorted_rows is ascending by end_date.
    return parsed[-1]


def _build_business_card(
    indicator_rows: list[dict[str, Any]],
    income_rows: list[dict[str, Any]],
    balance_rows: list[dict[str, Any]],
    cashflow_rows: list[dict[str, Any]],
    mainbz_rows: list[dict[str, Any]],
    industry: Mapping[str, Any] | None = None,
    profile: Mapping[str, Any] | None = None,
    bank_rows: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    latest_ind = _latest_row(indicator_rows)
    latest_income = _latest_row(income_rows)
    latest_balance = _latest_row(balance_rows)
    latest_cash = _latest_row(cashflow_rows)
    period = _normalise_date(_first_value(latest_ind, "end_date") or _first_value(latest_income, "end_date"))

    gross = _as_float(_first_value(latest_ind, "grossprofit_margin"))
    net = _as_float(_first_value(latest_ind, "netprofit_margin"))
    revenue = _as_float(_first_value(latest_income, "revenue", "total_revenue"))
    n_income = _as_float(_first_value(latest_income, "n_income", "n_income_attr_p"))
    if n_income is None:
        n_income = _as_float(_first_value(latest_ind, "n_income", "netprofit"))
    cfo = _as_float(_first_value(latest_cash, "n_cashflow_act", "im_net_cashflow_oper_act"))
    ar_raw = _first_value(latest_balance, "accounts_receiv")
    ar_undisclosed = latest_balance and ar_raw is None
    ar = 0.0 if ar_undisclosed else _as_float(ar_raw)
    ar_ratio = (ar / revenue * 100.0) if ar is not None and revenue not in (None, 0) else None
    cfo_ratio = (cfo / n_income) if cfo is not None and n_income not in (None, 0) else None

    mix_rows = _sorted_rows(mainbz_rows)
    mix_latest_date = _date_value(_latest_row(mix_rows)) if mix_rows else ""
    mix_same = [row for row in mix_rows if _date_value(row) == mix_latest_date] if mix_latest_date else []
    mix_same = sorted(
        mix_same,
        key=lambda row: _as_float(row.get("bz_sales")) or 0.0,
        reverse=True,
    )
    mix_total = sum(_as_float(row.get("bz_sales")) or 0.0 for row in mix_same)
    mix_items = []
    for row in mix_same[:5]:
        sales = _as_float(row.get("bz_sales"))
        share = (sales / mix_total * 100.0) if sales is not None and mix_total > 0 else None
        mix_items.append({
            "name": str(row.get("bz_item") or "未命名"),
            "sales": sales,
            "share": share,
        })
    mix_label = None
    if mix_items and mix_items[0].get("share") is not None:
        mix_label = f"{mix_items[0]['name']} {mix_items[0]['share']:.1f}%"

    industry_na = is_finance_na_industry(industry)
    klass = _mapped_class(profile)
    rules = _class_rules(profile)
    extra_keys = {
        str(item) for item in (rules.get("business_extra_score") or [])
        if str(item).strip()
    }
    tr_yoy = _as_float(_first_value(latest_ind, "tr_yoy"))
    if tr_yoy is None and income_rows:
        prev_income = _same_season_previous(income_rows, latest_income)
        tr_yoy = _yoy(
            _first_value(latest_income, "revenue", "total_revenue"),
            _first_value(prev_income, "revenue", "total_revenue"),
        )
    rd_exp = _as_float(_first_value(latest_income, "rd_exp"))
    if rd_exp is None:
        rd_exp = _as_float(_first_value(latest_ind, "rd_exp"))
    rd_ratio = (rd_exp / revenue * 100.0) if rd_exp is not None and revenue not in (None, 0) else None
    sell_exp = _as_float(_first_value(latest_income, "sell_exp"))
    sell_ratio = (sell_exp / revenue * 100.0) if sell_exp is not None and revenue not in (None, 0) else None
    contract_liab = _as_float(_first_value(latest_balance, "contract_liab"))
    contract_ratio = (
        (contract_liab / revenue * 100.0)
        if contract_liab is not None and revenue not in (None, 0)
        else None
    )
    gross_series = [
        value for value in (
            _as_float(_first_value(row, "grossprofit_margin")) for row in _sorted_rows(indicator_rows)
        )
        if value is not None
    ]
    gross_hist_pct = historical_percentile(gross_series) if len(gross_series) >= 2 else None
    gross_trend_points = gross_margin_trend_score(gross_series)
    capex_row = _latest_disclosed_row(
        cashflow_rows, "c_pay_acq_const_fiolta", "depr_fa_coga_dpba",
    )
    capex = _as_float(_first_value(capex_row or latest_cash, "c_pay_acq_const_fiolta"))
    depr = _as_float(_first_value(capex_row or latest_cash, "depr_fa_coga_dpba"))
    capex_ratio = (capex / depr) if capex is not None and depr not in (None, 0) else None
    capex_period = _normalise_date(_first_value(capex_row, "end_date")) or period

    use_gross_pct = rules.get("business_gross") == "percentile" and not industry_na
    scores = [
        (
            quality_percentile_score(gross_hist_pct)
            if use_gross_pct
            else (None if industry_na else margin_absolute_score(gross))
        ),
        margin_absolute_score(net),
        cfo_to_ni_score(cfo_ratio),
        None if industry_na or ar_ratio is None else ar_to_revenue_score(ar_ratio),
    ]
    def _add_score(value: Any) -> None:
        if value is not None:
            scores.append(value)

    if "tr_yoy" in extra_keys:
        _add_score(growth_score(tr_yoy))
    if "gross_trend" in extra_keys:
        _add_score(gross_trend_points)
    if "rd_exp_ratio" in extra_keys:
        _add_score(rd_exp_ratio_score(rd_ratio))
    if "contract_liab_to_rev" in extra_keys:
        _add_score(contract_liab_to_rev_score(contract_ratio))
    if "sell_exp_ratio" in extra_keys:
        _add_score(sell_exp_ratio_score(sell_ratio))
    if "cfo_positive" in extra_keys:
        _add_score(cfo_positive_score(cfo))
    if "capex_to_depr" in extra_keys:
        _add_score(capex_to_depr_score(capex_ratio))
    score = average_available_scores(scores)
    risks: list[str] = []
    if cfo_ratio is not None and cfo_ratio < 0.5 and klass != "周期型":
        risks.append("经营现金流/净利润偏低")
    if ar_ratio is not None and ar_ratio > 30 and not industry_na:
        risks.append("应收账款占营收偏高")
    if gross is not None and gross < 20 and not industry_na and not use_gross_pct:
        risks.append("毛利率偏低")
    if "cfo_positive" in extra_keys and cfo is not None and cfo <= 0:
        risks.append("周期底部经营现金流中断")

    metrics = [
        _na_metric(
            "grossprofit_margin", "毛利率", unit="%", period=period,
            tooltip=f"fina/indicator.grossprofit_margin；{_period_note(period) or PERIOD_NOTE_SUFFIX}。点击可看同业对比。",
            extra={"peer_metric": "grossprofit_margin"},
        ) if industry_na else metric(
            "grossprofit_margin", "毛利率", gross, unit="%", period=period,
            tooltip=f"fina/indicator.grossprofit_margin；{_period_note(period) or PERIOD_NOTE_SUFFIX}。点击可看同业对比。",
            extra={"peer_metric": "grossprofit_margin"},
        ),
        _na_metric(
            "gross_industry_percentile", "毛利率行业分位", unit="%",
            tooltip=PERCENTILE_PHASE2_NOTE + "；同源 index/member/sw + fina/indicator",
            extra={"peer_metric": "grossprofit_margin", "industry_percentile": True},
        ) if industry_na else metric(
            "gross_industry_percentile", "毛利率行业分位", None, unit="%",
            tooltip=PERCENTILE_PHASE2_NOTE + "；同源 index/member/sw + fina/indicator",
            extra={"peer_metric": "grossprofit_margin", "industry_percentile": True},
        ),
        metric(
            "netprofit_margin", "净利率", net, unit="%", period=period,
            tooltip=f"fina/indicator.netprofit_margin；{_period_note(period) or PERIOD_NOTE_SUFFIX}。{PERCENTILE_PHASE2_NOTE}",
        ),
        metric(
            "revenue_mix", "收入结构", mix_items[0]["share"] if mix_items else None,
            unit="%", period=_normalise_date(mix_latest_date) or period,
            display=mix_label, missing=not mix_items,
            tooltip="fina/mainbz type=P 分产品占比，取最新报告期第一大产品",
            extra={"items": mix_items, "top_label": mix_label},
        ),
        _na_metric(
            "ar_to_revenue", "应收/营收", unit="%", period=period,
            tooltip="balancesheet.accounts_receiv ÷ income.revenue；未披露科目按 0 并标注",
        ) if industry_na else metric(
            "ar_to_revenue", "应收/营收", ar_ratio, unit="%", period=period,
            undisclosed=bool(ar_undisclosed and revenue not in (None, 0)),
            tooltip="balancesheet.accounts_receiv ÷ income.revenue；未披露科目按 0 并标注",
        ),
        metric(
            "cfo_to_ni", "经营现金流/净利润", cfo_ratio, unit="倍", period=period,
            tooltip="cashflow.n_cashflow_act ÷ income.n_income；比率无量纲",
            in_score=klass is None,
        ),
    ]
    if "tr_yoy" in extra_keys:
        metrics.append(metric(
            "tr_yoy", "收入增速", tr_yoy, unit="%", period=period,
            tooltip="fina/indicator.tr_yoy，缺测回退利润表同比；成长型进好生意主分",
            in_score=True,
        ))
    if "gross_trend" in extra_keys:
        trend_label = None
        if len(gross_series) >= 2:
            delta = gross_series[-1] - gross_series[0]
            trend_label = "上升" if delta > 0 else ("下降" if delta < 0 else "持平")
        metrics.append(metric(
            "gross_trend", "毛利趋势",
            None if len(gross_series) < 2 else gross_series[-1] - gross_series[0],
            unit="pct", period=period,
            display=(
                f"{trend_label}（{gross_series[-1] - gross_series[0]:+.2f}pct）"
                if trend_label is not None else None
            ),
            tooltip="多期 fina/indicator.grossprofit_margin 末减首；成长型进主分",
            extra={"points": gross_series[-4:], "trend": trend_label},
            in_score=True,
        ))
    if "rd_exp_ratio" in extra_keys:
        metrics.append(
            _na_metric(
                "rd_exp_ratio", "研发费用率", unit="%", period=period,
                tooltip="income.rd_exp ÷ income.revenue；成长型进好生意主分",
            ) if is_na_industry(industry) else metric(
                "rd_exp_ratio", "研发费用率", rd_ratio, unit="%", period=period,
                tooltip="income.rd_exp ÷ income.revenue；成长型进好生意主分",
                in_score=True,
            )
        )
    if "contract_liab_to_rev" in extra_keys:
        metrics.append(metric(
            "contract_liab_to_rev", "合同负债/营收", contract_ratio, unit="%", period=period,
            tooltip="balancesheet.contract_liab ÷ income.revenue；消费型进好生意主分",
            in_score=True,
        ))
    if "sell_exp_ratio" in extra_keys:
        metrics.append(
            _na_metric(
                "sell_exp_ratio", "销售费用率", unit="%", period=period,
                tooltip="income.sell_exp ÷ income.revenue；消费型进好生意主分",
            ) if industry_na else metric(
                "sell_exp_ratio", "销售费用率", sell_ratio, unit="%", period=period,
                tooltip="income.sell_exp ÷ income.revenue；消费型进好生意主分",
                in_score=True,
            )
        )
    if "cfo_positive" in extra_keys:
        metrics.append(metric(
            "cfo_positive", "经营现金流是否为正", cfo, period=period,
            display=("持续为正" if cfo is not None and cfo > 0 else (
                "已中断" if cfo is not None else None
            )),
            tooltip="周期底部允许亏损，但 cashflow.n_cashflow_act 必须为正",
            in_score=True,
        ))
    if "capex_to_depr" in extra_keys:
        metrics.append(metric(
            "capex_to_depr", "资本开支/折旧", capex_ratio, unit="倍", period=capex_period,
            tooltip="cashflow.c_pay_acq_const_fiolta ÷ depr_fa_coga_dpba；取最近两字段均有披露的报告期，缺则缺失",
            in_score=True,
        ))
    if klass == "金融型":
        from .profile import unavailable_copy
        bank_reason = unavailable_copy("bank", "暂不可用")
        is_bank = is_bank_industry(industry)
        # 净息差/不良/拨备/CET1 只采信银行披露行。非银金融即使误传入 bank_rows
        # 也不借用，避免保险/券商卡片被银行样本填上假的可用值。
        disclosed = _latest_bank_row(bank_rows) if is_bank else {}
        specs = _BANK_METRIC_SPECS if is_bank else _BANK_METRIC_SPECS[:3]
        for key, label in specs:
            value = _as_float(disclosed.get(key)) if disclosed else None
            if value is None:
                metrics.append(_unavailable_metric(
                    key, label, reason=bank_reason,
                    tooltip="东方财富主要指标未披露该科目，禁止模拟",
                ))
                continue
            metrics.append(metric(
                key, label, value, unit="%",
                period=_normalise_date(disclosed.get("end_date")),
                tooltip=(
                    "eastmoney F10 ZYZBAjaxNew 披露值，非推算；"
                    f"字段来源 {disclosed.get('source') or 'eastmoney/ZYZBAjaxNew'}"
                ),
                extra={"source": disclosed.get("source") or "eastmoney/ZYZBAjaxNew"},
            ))
    return {
        "key": "business",
        "name": SCORE_LABELS["business"],
        "score": round(score, 2),
        "coverage": _coverage(scores),
        "conclusion": _conclusion_for(score, (
            "盈利模式清晰，现金流质量较高，具备较优的生意属性。",
            "生意属性中等，需关注收入结构与回款能力。",
            "生意属性偏弱，存在毛利低、现金流差或回款能力偏弱等风险。",
        )),
        "risks": risks,
        "period": period,
        "period_note": _period_note(period),
        "percentile_note": PERCENTILE_PHASE2_NOTE,
        "metrics": metrics,
    }


def _build_company_card(
    indicator_rows: list[dict[str, Any]],
    income_rows: list[dict[str, Any]],
    risk: Mapping[str, Any],
    fund: Mapping[str, Any] | None = None,
    industry: Mapping[str, Any] | None = None,
    profile: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    latest_ind = _latest_row(indicator_rows)
    latest_income = _latest_row(income_rows)
    period = _normalise_date(_first_value(latest_ind, "end_date") or _first_value(latest_income, "end_date"))
    roe_dt = _as_float(_first_value(latest_ind, "roe_dt", "roe"))
    annual = _annual_rows(indicator_rows, limit=3)
    annual_roes = [_as_float(_first_value(row, "roe_dt", "roe")) for row in annual]
    annual_roes = [value for value in annual_roes if value is not None]
    roe_3y = sum(annual_roes) / len(annual_roes) if annual_roes else None

    revenue = _as_float(_first_value(latest_income, "revenue", "total_revenue"))
    rd_exp = _as_float(_first_value(latest_income, "rd_exp"))
    if rd_exp is None:
        rd_exp = _as_float(_first_value(latest_ind, "rd_exp"))
    sell_exp = _as_float(_first_value(latest_income, "sell_exp"))
    rd_ratio = (rd_exp / revenue * 100.0) if rd_exp is not None and revenue not in (None, 0) else None
    sell_ratio = (sell_exp / revenue * 100.0) if sell_exp is not None and revenue not in (None, 0) else None

    goodwill = risk.get("goodwill") if isinstance(risk.get("goodwill"), Mapping) else {}
    pledge = risk.get("pledge") if isinstance(risk.get("pledge"), Mapping) else {}
    goodwill_ratio = _as_float(goodwill.get("to_net_assets_percent"))
    pledge_ratio = _as_float(pledge.get("pledge_ratio"))
    fund = fund if isinstance(fund, Mapping) else {}

    rules = _class_rules(profile)
    klass = _mapped_class(profile)
    roe_input = roe_3y if roe_3y is not None else roe_dt
    roe_points = roe_three_year_score(roe_input)
    relax = rules.get("roe_relax") if isinstance(rules.get("roe_relax"), Mapping) else {}
    redline = rules.get("roe_redline") if isinstance(rules.get("roe_redline"), Mapping) else {}
    tr_yoy = _as_float(_first_value(latest_ind, "tr_yoy"))
    if (
        relax
        and roe_dt is not None
        and tr_yoy is not None
        and rd_ratio is not None
        and roe_dt >= float(relax.get("roe_min", 8))
        and tr_yoy >= float(relax.get("tr_yoy_min", 20))
        and rd_ratio >= float(relax.get("rd_exp_ratio_min", 5))
    ):
        floor = _as_float(relax.get("floor")) or 70.0
        if roe_points is None or roe_points < floor:
            roe_points = floor
    if redline and roe_3y is not None and roe_3y < float(redline.get("min", 15)):
        cap = _as_float(redline.get("cap"))
        if cap is not None and (roe_points is None or roe_points > cap):
            roe_points = cap
    scores = [
        roe_points,
        pledge_ratio_score(pledge_ratio) if pledge_ratio is not None else None,
        goodwill_to_equity_score(goodwill_ratio) if goodwill_ratio is not None else None,
    ]
    score = average_available_scores(scores)
    risks: list[str] = []
    if pledge_ratio is not None and pledge_ratio > 50:
        risks.append("股权质押比例偏高")
    if goodwill_ratio is not None and goodwill_ratio > 30:
        risks.append("商誉占净资产偏高")
    if roe_3y is not None and roe_3y < 5 and klass != "成长型":
        risks.append("ROE 三年均值偏低")
    if redline and roe_3y is not None and roe_3y < float(redline.get("min", 15)):
        risks.append(f"ROE 三年均值未达消费红线 {float(redline.get('min', 15)):.0f}%")

    metrics = [
        metric(
            "roe_dt", "ROE（摊薄）", roe_dt, unit="%", period=period,
            tooltip="fina/indicator.roe_dt；缺测时回退 roe。" + (_period_note(period) or "") + "。点击可看同业对比。",
            extra={"peer_metric": "roe"},
        ),
        metric(
            "roe_industry_percentile", "ROE 行业分位", None, unit="%",
            tooltip=PERCENTILE_PHASE2_NOTE + "；同源 index/member/sw + fina/indicator",
            extra={"peer_metric": "roe", "industry_percentile": True},
        ),
        metric(
            "roe_3y", "ROE 三年年报均值", roe_3y, unit="%",
            period=_normalise_date(annual[-1].get("end_date")) if annual else period,
            tooltip="近三年年报（end_date 以 1231 结尾）roe_dt 算术平均",
            extra={"sample_count": len(annual_roes), "periods": [
                _normalise_date(row.get("end_date")) for row in annual
            ]},
        ),
        _na_metric(
            "rd_exp_ratio", "研发费用率", unit="%", period=period,
            tooltip="income.rd_exp ÷ income.revenue；indicator.rd_exp 为空必须走利润表",
        ) if is_na_industry(industry) else metric(
            "rd_exp_ratio", "研发费用率", rd_ratio, unit="%", period=period,
            tooltip="income.rd_exp ÷ income.revenue；indicator.rd_exp 为空必须走利润表",
        ),
        _na_metric(
            "sell_exp_ratio", "销售费用率", unit="%", period=period,
            tooltip="income.sell_exp ÷ income.revenue",
        ) if is_finance_na_industry(industry) else metric(
            "sell_exp_ratio", "销售费用率", sell_ratio, unit="%", period=period,
            tooltip="income.sell_exp ÷ income.revenue",
        ),
        metric(
            "goodwill_to_equity", "商誉/净资产", goodwill_ratio, unit="%", period=period,
            undisclosed=goodwill_ratio is None,
            tooltip="复用 1.0 risk.goodwill.to_net_assets_percent；未披露商誉标「未披露」",
        ),
        metric(
            "pledge_ratio", "质押比例", pledge_ratio, unit="%",
            tooltip="复用 1.0 risk.pledge.pledge_ratio",
        ),
        _fund_holdings_metric(fund),
        _holder_number_metric(risk),
    ]
    return {
        "key": "company",
        "name": SCORE_LABELS["company"],
        "score": round(score, 2),
        "coverage": _coverage(scores),
        "conclusion": _conclusion_for(score, (
            "公司在行业内具备一定竞争优势，管理层利益绑定较好。",
            "竞争地位中等，需观察市场份额变化与管理层行为。",
            "竞争壁垒不清晰，存在治理或行业地位风险。",
        )),
        "risks": risks,
        "period": period,
        "period_note": _period_note(period),
        "metrics": metrics,
    }


def _build_finance_card(
    income_rows: list[dict[str, Any]],
    balance_rows: list[dict[str, Any]],
    cashflow_rows: list[dict[str, Any]],
    indicator_rows: list[dict[str, Any]],
    risk: Mapping[str, Any],
    industry: Mapping[str, Any] | None = None,
    profile: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    latest_income = _latest_row(income_rows)
    latest_balance = _latest_row(balance_rows)
    latest_cash = _latest_row(cashflow_rows)
    latest_ind = _latest_row(indicator_rows)
    period = _normalise_date(
        _first_value(latest_balance, "end_date")
        or _first_value(latest_cash, "end_date")
        or _first_value(latest_income, "end_date")
    )

    annual_fcf_rows = _annual_rows(cashflow_rows, limit=3)
    fcf_points = []
    for row in annual_fcf_rows:
        fcf_points.append({
            "period": _normalise_date(row.get("end_date")),
            "value": _as_float(row.get("free_cashflow")),
        })
    fcf_values = [point["value"] for point in fcf_points if point["value"] is not None]
    fcf_trend = "数据缺失"
    if len(fcf_values) >= 2:
        if fcf_values[-1] > fcf_values[0]:
            fcf_trend = "上升"
        elif fcf_values[-1] < fcf_values[0]:
            fcf_trend = "下降"
        else:
            fcf_trend = "持平"

    debt_disclosed = any(_as_float(latest_balance.get(key)) is not None for key in INTEREST_BEARING_KEYS)
    debt_sum = 0.0
    for key in INTEREST_BEARING_KEYS:
        debt_sum += _as_float(latest_balance.get(key)) or 0.0
    total_assets = _as_float(_first_value(latest_balance, "total_assets"))
    interest_ratio = (debt_sum / total_assets * 100.0) if total_assets not in (None, 0) else None
    interest_undisclosed = bool(latest_balance) and not debt_disclosed and interest_ratio is not None

    prev_income = _same_season_previous(income_rows, latest_income)
    prev_balance = _same_season_previous(balance_rows, latest_balance)
    revenue_yoy = _yoy(
        _first_value(latest_income, "revenue", "total_revenue"),
        _first_value(prev_income, "revenue", "total_revenue"),
    )
    if revenue_yoy is None:
        revenue_yoy = _as_float(_first_value(latest_ind, "tr_yoy"))
    ar_yoy = _yoy(
        _first_value(latest_balance, "accounts_receiv"),
        _first_value(prev_balance, "accounts_receiv"),
    )
    inv_yoy = _yoy(
        _first_value(latest_balance, "inventories"),
        _first_value(prev_balance, "inventories"),
    )

    goodwill = risk.get("goodwill") if isinstance(risk.get("goodwill"), Mapping) else {}
    goodwill_ratio = _as_float(goodwill.get("to_net_assets_percent"))
    cfo = _as_float(_first_value(latest_cash, "n_cashflow_act"))
    n_income = _as_float(_first_value(latest_income, "n_income", "n_income_attr_p"))
    cfo_ratio = (cfo / n_income) if cfo is not None and n_income not in (None, 0) else None

    industry_na = is_finance_na_industry(industry)
    rd_fcf_na = is_na_industry(industry)
    klass = _mapped_class(profile)
    rules = _class_rules(profile)
    finance_cfo_na = rules.get("finance_cfo_to_ni") == "na" or industry_na
    replace_keys = {
        str(item) for item in (rules.get("finance_ni_negative_replace") or [])
        if str(item).strip()
    }
    ebitda_row = _latest_disclosed_row(income_rows, "ebitda")
    ebitda = _as_float(_first_value(ebitda_row, "ebitda"))
    int_exp = _as_float(_first_value(ebitda_row or latest_income, "int_exp"))
    coverage = (ebitda / int_exp) if ebitda is not None and int_exp not in (None, 0) else None
    income_rev = _as_float(_first_value(latest_income, "revenue", "total_revenue"))
    cfo_to_rev = (cfo / income_rev * 100.0) if cfo is not None and income_rev not in (None, 0) else None
    ni_negative = n_income is not None and n_income < 0
    use_cycle_replace = bool(replace_keys) and ni_negative
    cfo_quality = None if finance_cfo_na or use_cycle_replace else cfo_to_ni_score(cfo_ratio)
    scores = [
        cfo_quality,
        interest_bearing_score(interest_ratio) if interest_ratio is not None and not interest_undisclosed else None,
        goodwill_to_equity_score(goodwill_ratio) if goodwill_ratio is not None else None,
        None if industry_na else yoy_versus_revenue_score(ar_yoy, revenue_yoy),
        None if industry_na else yoy_versus_revenue_score(inv_yoy, revenue_yoy),
    ]
    if use_cycle_replace and "cfo_to_rev" in replace_keys:
        scores.append(cfo_to_revenue_score(cfo_to_rev))
    if use_cycle_replace and "ebitda_interest_coverage" in replace_keys and coverage is not None:
        scores.append(ebitda_interest_coverage_score(coverage))
    score = average_available_scores(scores)
    risks: list[str] = []
    if goodwill_ratio is not None and goodwill_ratio > 30:
        risks.append("商誉/净资产超过 30%")
    if interest_ratio is not None and interest_ratio > 70 and not interest_undisclosed:
        risks.append("有息负债率偏高")
    if cfo is not None and cfo < 0:
        risks.append("经营现金流为负")

    metrics = [
        _na_metric(
            "free_cashflow_trend", "自由现金流三年趋势",
            tooltip="cashflow.free_cashflow 年报近三期",
            extra={"points": fcf_points, "trend": "不适用"},
        ) if rd_fcf_na else metric(
            "free_cashflow_trend", "自由现金流三年趋势", fcf_values[-1] if fcf_values else None,
            display=fcf_trend, missing=len(fcf_values) < 2,
            tooltip="cashflow.free_cashflow 年报近三期",
            extra={"points": fcf_points, "trend": fcf_trend},
        ),
        metric(
            "interest_bearing_ratio", "有息负债率", interest_ratio, unit="%", period=period,
            undisclosed=interest_undisclosed,
            tooltip=(
                "未披露按 0；(st_borr+lt_borr+bond_payable+st_bonds_payable+cb_borr+pledge_borr)÷total_assets"
                if interest_undisclosed
                else "(st_borr+lt_borr+bond_payable+st_bonds_payable+cb_borr+pledge_borr)÷total_assets；None 当 0"
            ),
        ),
        _na_metric(
            "ar_yoy_vs_rev", "应收同比 vs 营收同比", unit="pct", period=period,
            tooltip="同报告期口径：应收账款同比 − 营收同比",
            extra={"ar_yoy": ar_yoy, "revenue_yoy": revenue_yoy},
        ) if industry_na else metric(
            "ar_yoy_vs_rev", "应收同比 vs 营收同比",
            None if ar_yoy is None or revenue_yoy is None else ar_yoy - revenue_yoy,
            unit="pct", period=period,
            display=(
                f"应收 {ar_yoy:.1f}% / 营收 {revenue_yoy:.1f}%"
                if ar_yoy is not None and revenue_yoy is not None
                else None
            ),
            tooltip="同报告期口径：应收账款同比 − 营收同比",
            extra={"ar_yoy": ar_yoy, "revenue_yoy": revenue_yoy},
        ),
        _na_metric(
            "inv_yoy_vs_rev", "存货同比 vs 营收同比", unit="pct", period=period,
            tooltip="inventories 同比 − 营收同比",
            extra={"inv_yoy": inv_yoy, "revenue_yoy": revenue_yoy},
        ) if industry_na else metric(
            "inv_yoy_vs_rev", "存货同比 vs 营收同比",
            None if inv_yoy is None or revenue_yoy is None else inv_yoy - revenue_yoy,
            unit="pct", period=period,
            display=(
                f"存货 {inv_yoy:.1f}% / 营收 {revenue_yoy:.1f}%"
                if inv_yoy is not None and revenue_yoy is not None
                else None
            ),
            tooltip="inventories 同比 − 营收同比",
            extra={"inv_yoy": inv_yoy, "revenue_yoy": revenue_yoy},
        ),
        (
            _na_metric(
                "cfo_to_ni", "经营现金流/净利润", unit="倍", period=period,
                tooltip="金融型不适用 CFO/NI 口径",
            )
            if finance_cfo_na
            else (
                metric(
                    "cfo_to_ni", "经营现金流/净利润", None, unit="倍", period=period,
                    tooltip="周期底部净利润为负，CFO/NI 失效",
                    not_applicable=True, na_reason="不适用（亏损）", display="不适用（亏损）",
                )
                if use_cycle_replace
                else metric(
                    "cfo_to_ni", "经营现金流/净利润", cfo_ratio, unit="倍", period=period,
                    tooltip="与好生意同一口径，用于财务质量交叉验证",
                )
            )
        ),
    ]
    if use_cycle_replace and "cfo_to_rev" in replace_keys:
        metrics.append(metric(
            "cfo_to_rev", "经营现金流/营收", cfo_to_rev, unit="%", period=period,
            tooltip="周期底部 NI<0 时用 cashflow.n_cashflow_act ÷ income.revenue 替换 CFO/NI",
            in_score=True,
        ))
    if use_cycle_replace and "ebitda_interest_coverage" in replace_keys:
        metrics.append(
            metric(
                "ebitda_interest_coverage", "EBITDA 利息保障", coverage, unit="倍", period=period,
                tooltip="income.ebitda ÷ income.int_exp；缺 ebitda 或 int_exp 时跳过不计分",
                missing=coverage is None,
                in_score=coverage is not None,
            )
        )
    return {
        "key": "finance",
        "name": SCORE_LABELS["finance"],
        "score": round(score, 2),
        "coverage": _coverage(scores),
        "conclusion": _conclusion_for(score, (
            "财务质量稳健，利润现金含量高，资产负债表风险较低。",
            "财务质量中等，需关注现金流与资产减值风险。",
            "财务质量偏弱，存在利润含金量低、债务或商誉风险。",
        )),
        "risks": risks,
        "period": period,
        "period_note": _period_note(period),
        "metrics": metrics,
    }


def _forecast_growth(forecast_payload: Any) -> dict[str, Any]:
    rows = _items(forecast_payload)
    ordered = sorted(rows, key=lambda row: _as_float(row.get("year")) or 0)
    if len(ordered) < 2:
        first = ordered[0] if ordered else {}
        return {
            "available": False,
            "eps_y1": _as_float(_first_value(first, "eps_avg")),
            "eps_y2": None,
            "year1": first.get("year"),
            "year2": None,
            "n_institutions": _as_float(_first_value(first, "n_institutions")),
            "growth_pct": None,
            "negative_growth": False,
            "low_coverage": True,
        }
    y1, y2 = ordered[0], ordered[1]
    eps1 = _as_float(_first_value(y1, "eps_avg"))
    eps2 = _as_float(_first_value(y2, "eps_avg"))
    inst = min(
        _as_float(_first_value(y1, "n_institutions")) or 0.0,
        _as_float(_first_value(y2, "n_institutions")) or 0.0,
    )
    growth = ((eps2 / eps1) - 1.0) * 100.0 if eps1 not in (None, 0) and eps2 is not None else None
    return {
        "available": growth is not None,
        "eps_y1": eps1,
        "eps_y2": eps2,
        "year1": y1.get("year"),
        "year2": y2.get("year"),
        "n_institutions": inst or None,
        "growth_pct": growth,
        "negative_growth": bool(growth is not None and growth < 0),
        "low_coverage": inst < 3,
    }


def _net_profit(income_rows: list[dict[str, Any]], indicator_rows: list[dict[str, Any]]) -> float | None:
    latest_income = _latest_row(income_rows)
    n_income = _as_float(_first_value(latest_income, "n_income", "n_income_attr_p"))
    if n_income is not None:
        return n_income
    latest_ind = _latest_row(indicator_rows)
    return _as_float(_first_value(latest_ind, "n_income", "netprofit"))


def _forecast_year_label(year: Any, fallback: str = "当年") -> str:
    number = _as_float(year)
    if number is None:
        return fallback
    return str(int(number))


def _empty_eps_year() -> dict[str, Any]:
    return {
        "eps_avg": None,
        "year": None,
        "n_institutions": None,
        "low_coverage": False,
        "available": False,
    }


def _forecast_eps_years(forecast_payload: Any, limit: int = 3) -> list[dict[str, Any]]:
    """Take the nearest ``limit`` consensus EPS years (already future-looking)."""
    rows = _items(forecast_payload)
    ordered = sorted(rows, key=lambda row: _as_float(row.get("year")) or 0)
    out: list[dict[str, Any]] = []
    for current in ordered[: max(int(limit), 0)]:
        eps = _as_float(_first_value(current, "eps_avg"))
        inst = _as_float(_first_value(current, "n_institutions"))
        out.append({
            "eps_avg": eps,
            "year": current.get("year"),
            "n_institutions": inst,
            "low_coverage": inst is not None and inst < 3,
            "available": eps not in (None, 0),
        })
    return out


def _current_year_eps(forecast_payload: Any) -> dict[str, Any]:
    years = _forecast_eps_years(forecast_payload, 1)
    return years[0] if years else _empty_eps_year()


def _build_price_card(
    snapshot: Mapping[str, Any],
    valuation: Mapping[str, Any],
    forecast_payload: Any,
    income_rows: list[dict[str, Any]] | None = None,
    indicator_rows: list[dict[str, Any]] | None = None,
    balance_rows: list[dict[str, Any]] | None = None,
    profile: Mapping[str, Any] | None = None,
    industry: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    pe = _as_float(_first_value(snapshot, "pe_ttm", "pe") or valuation.get("pe_ttm"))
    pb = _as_float(_first_value(snapshot, "pb") or valuation.get("pb"))
    dy = _as_float(snapshot.get("dividend_yield"))
    pe_pct = _as_float(valuation.get("pe_percentile") or valuation.get("pe_historical_percentile"))
    pb_pct = _as_float(valuation.get("pb_percentile") or valuation.get("pb_historical_percentile"))
    n_income = _net_profit(income_rows or [], indicator_rows or [])
    loss_making = pe is None or (n_income is not None and n_income < 0)
    pe_missing = pe is None
    growth = _forecast_growth(forecast_payload)
    peg = None
    if pe is not None and growth.get("growth_pct") not in (None, 0):
        peg = pe / float(growth["growth_pct"])

    peg_points = peg_score(peg, negative_growth=bool(growth.get("negative_growth")))
    if growth.get("low_coverage") and peg_points is not None:
        peg_points = peg_points * 0.5 + 50.0 * 0.5

    rules = _class_rules(profile)
    klass = _mapped_class(profile)
    disabled = {str(item) for item in (rules.get("price_disable") or []) if str(item).strip()}
    selected = [str(item) for item in (rules.get("price_score") or []) if str(item).strip()]
    display_extra = {str(item) for item in (rules.get("price_display") or []) if str(item).strip()}
    eps_years = _forecast_eps_years(forecast_payload, 3)
    price = _as_float(snapshot.get("price"))

    def _pe_for(row: Mapping[str, Any]) -> float | None:
        if price is not None and row.get("available"):
            return price / float(row["eps_avg"])
        return None

    pe_by_year = [(row, _pe_for(row)) for row in eps_years]
    y1_eps = eps_years[0] if eps_years else _empty_eps_year()
    y2_eps = eps_years[1] if len(eps_years) > 1 else _empty_eps_year()
    y3_eps = eps_years[2] if len(eps_years) > 2 else _empty_eps_year()
    forward_pe_y1 = pe_by_year[0][1] if pe_by_year else None
    forward_pe_y2 = pe_by_year[1][1] if len(pe_by_year) > 1 else None
    forward_pe_y3 = pe_by_year[2][1] if len(pe_by_year) > 2 else None
    # 主指标 = 第三年；缺第三年 eps 时降级到最近可用年
    if y3_eps.get("available") and forward_pe_y3 is not None:
        primary_eps, forward_pe = y3_eps, forward_pe_y3
    else:
        available = [(row, pe_val) for row, pe_val in pe_by_year if row.get("available") and pe_val is not None]
        if available:
            primary_eps, forward_pe = available[-1]
        else:
            primary_eps, forward_pe = _empty_eps_year(), None
    current_eps = primary_eps
    forward_note = None
    if forward_pe is None and "forward_pe" in selected:
        forward_note = "无 eps_avg，回退静态 PE"
    latest_income = _latest_row(income_rows or [])
    ebitda_row = _latest_disclosed_row(income_rows or [], "ebitda")
    ebitda = _as_float(_first_value(ebitda_row, "ebitda"))
    ev = _enterprise_value(snapshot, _latest_row(balance_rows or []))
    ev_ebitda = (ev / ebitda) if ev is not None and ebitda not in (None, 0) and ebitda > 0 else None
    ps_ttm = _as_float(_first_value(snapshot, "ps_ttm", "ps") or valuation.get("ps_ttm"))
    finance_na = is_finance_na_industry(industry)
    fwd_points = forward_pe_score(forward_pe)
    if current_eps.get("low_coverage") and fwd_points is not None:
        fwd_points = fwd_points * 0.5 + 50.0 * 0.5

    default_scores = {
        "pe_percentile": None if loss_making else percentile_score(pe_pct),
        "pb_percentile": None if loss_making else percentile_score(pb_pct),
        "peg": None if loss_making or pe_missing else peg_points,
        "dividend_yield": None if loss_making else dividend_yield_score(dy),
        "forward_pe": None if loss_making else (fwd_points if forward_pe is not None else (
            percentile_score(pe_pct) if forward_note else None
        )),
        "ev_ebitda": None if loss_making else ev_ebitda_score(ev_ebitda),
    }
    if selected:
        scores = [
            default_scores.get(key) for key in selected
            if key not in disabled
        ]
        if "forward_pe" in selected and forward_pe is None and forward_note and not loss_making:
            # 无一致预期时回退静态 PE 分位，并在指标上注明
            if "pe_percentile" not in selected:
                scores.append(percentile_score(pe_pct))
    else:
        scores = [
            default_scores["pe_percentile"],
            default_scores["pb_percentile"],
            default_scores["peg"],
            default_scores["dividend_yield"],
        ]
    score = average_available_scores(scores)
    risks: list[str] = []
    if pe_pct is not None and pb_pct is not None and pe_pct > 80 and pb_pct > 80 and not loss_making:
        risks.append("PE/PB 历史分位均处高位")
    if peg is not None and peg > 2.5 and not loss_making:
        risks.append("PEG 偏高")
    if growth.get("negative_growth"):
        risks.append("未来两年一致预期 EPS 为负增长")

    growth_display = None
    if growth.get("growth_pct") is not None:
        inst = growth.get("n_institutions")
        inst_text = f"，机构 {int(inst)} 家" if inst is not None else ""
        growth_display = f"{growth['growth_pct']:.1f}%{inst_text}"

    loss_label = "不适用（亏损）" if (n_income is not None and n_income < 0) else "无 PE"
    peg_label = (
        "不适用（亏损）"
        if n_income is not None and n_income < 0
        else ("不适用（无 PE）" if pe_missing else None)
    )

    def _loss_metric(key: str, label: str, value: Any, *, unit: str, tooltip: str, extra=None):
        if key == "pe_ttm" and pe_missing:
            return metric(
                key, label, None, unit=unit, tooltip=tooltip + "；无 PE",
                not_applicable=True, na_reason="无 PE", display="无 PE", extra=extra,
            )
        if key == "pe_ttm" or not loss_making:
            return metric(key, label, value, unit=unit, tooltip=tooltip, extra=extra)
        return metric(
            key, label, None, unit=unit, tooltip=tooltip + f"；{loss_label}",
            not_applicable=True, na_reason=loss_label, display=loss_label, extra=extra,
        )

    metrics = [
        _loss_metric(
            "pe_ttm", "PE(TTM)", pe, unit="倍",
            tooltip="daily-basic.pe_ttm。点击可看同业对比。",
            extra={"peer_metric": "pe_ttm"},
        ),
        metric("pb", "PB(LF)", pb, unit="倍", tooltip="daily-basic.pb。点击可看同业对比。", extra={"peer_metric": "pb"}),
        _loss_metric("dividend_yield", "股息率", dy, unit="%", tooltip="优先 dv_ttm，口径为近 12 个月"),
        _loss_metric(
            "pe_percentile", "PE 历史分位", pe_pct, unit="%",
            tooltip=(
                "成长型禁用静态 PE 历史分位进主分"
                if "pe_percentile" in disabled
                else "近样本历史分位，非行业分位"
            ),
        ),
        _loss_metric("pb_percentile", "PB 历史分位", pb_pct, unit="%", tooltip="近样本历史分位，非行业分位"),
        metric(
            "pe_industry_percentile", "PE 行业分位", None, unit="%",
            tooltip=PERCENTILE_PHASE2_NOTE + "；同源 index/member/sw + daily-basic pe_ttm",
            not_applicable=loss_making,
            na_reason=loss_label if loss_making else None,
            display=loss_label if loss_making else None,
            extra={"peer_metric": "pe_ttm", "industry_percentile": True},
        ),
        (
            _na_metric("peg", "PEG", unit="倍", tooltip="金融型不以 PEG 作主估值")
            if "peg" in disabled
            else metric(
                "peg", "PEG", None if loss_making or pe_missing else peg, unit="倍",
                tooltip=(
                    PEG_BASIS_NOTE
                    + ("；机构数<3 已降权" if growth.get("low_coverage") else "")
                    + (
                        "；增速有值但无 PE，PEG 不适用"
                        if pe_missing and growth.get("growth_pct") is not None
                        else ""
                    )
                ),
                not_applicable=loss_making or pe_missing,
                na_reason=peg_label,
                display=peg_label,
                extra={
                    "basis": "eps_consensus",
                    "low_coverage": growth.get("low_coverage"),
                    "growth_pct": growth.get("growth_pct"),
                    "pe_missing": pe_missing,
                },
                in_score="peg" in selected or not selected,
            )
        ),
        metric(
            "eps_growth_2y", "未来两年预期 EPS 增速", growth.get("growth_pct"), unit="%",
            display=growth_display,
            tooltip="aspd/eps-forecast 相邻年 eps_avg 同比；展示 eps_avg 与 n_institutions",
            extra=growth,
        ),
    ]
    if "forward_pe" in selected or klass == "成长型":
        fallback = forward_pe is None and bool(forward_note)
        primary_label = _forecast_year_label(current_eps.get("year"), "当年")
        forecast_forward_pe = []
        for row, pe_val in pe_by_year:
            if row.get("year") is None and not row.get("available"):
                continue
            forecast_forward_pe.append({
                "year": row.get("year"),
                "eps_avg": row.get("eps_avg"),
                "forward_pe": None if loss_making else pe_val,
                "n_institutions": row.get("n_institutions"),
                "low_coverage": row.get("low_coverage"),
            })
        metrics.append(metric(
            "forward_pe",
            "前瞻 PE" if fallback else f"{primary_label} 前瞻 PE",
            None if loss_making else forward_pe, unit="倍",
            tooltip=(
                (
                    "snapshot.price ÷ aspd/eps-forecast 当年 eps_avg"
                    if fallback else
                    f"snapshot.price ÷ aspd/eps-forecast {primary_label} 年 eps_avg"
                )
                + (f"；{forward_note}" if fallback else "")
                + ("；机构数<3 已降权" if current_eps.get("low_coverage") else "")
            ),
            display=("回退静态 PE" if fallback and not loss_making else None),
            missing=not fallback and forward_pe is None and not loss_making,
            not_applicable=loss_making,
            na_reason=loss_label if loss_making else None,
            extra={
                "eps_avg": current_eps.get("eps_avg"),
                "year": current_eps.get("year"),
                "n_institutions": current_eps.get("n_institutions"),
                "low_coverage": current_eps.get("low_coverage"),
                "fallback_static_pe": fallback,
                "forward_pe_y1": None if loss_making else forward_pe_y1,
                "forward_pe_y2": None if loss_making else forward_pe_y2,
                "forecast_forward_pe": forecast_forward_pe,
            },
            in_score=True,
        ))
        if not fallback:
            ref_slots = (
                ("forward_pe_y1", y1_eps, forward_pe_y1),
                ("forward_pe_y2", y2_eps, forward_pe_y2),
            )
            for ref_key, row, pe_val in ref_slots:
                if row.get("year") is None and not row.get("available"):
                    continue
                if row.get("year") == current_eps.get("year") and row.get("available"):
                    continue
                year_label = _forecast_year_label(row.get("year"), "参考")
                metrics.append(metric(
                    ref_key,
                    f"{year_label} 前瞻 PE",
                    None if loss_making else pe_val, unit="倍",
                    tooltip=(
                        f"snapshot.price ÷ aspd/eps-forecast {year_label} 年 eps_avg"
                        + ("；机构数<3" if row.get("low_coverage") else "")
                    ),
                    missing=pe_val is None and not loss_making,
                    not_applicable=loss_making,
                    na_reason=loss_label if loss_making else None,
                    extra={
                        "eps_avg": row.get("eps_avg"),
                        "year": row.get("year"),
                        "n_institutions": row.get("n_institutions"),
                        "low_coverage": row.get("low_coverage"),
                    },
                    in_score=False,
                ))
    if "ev_ebitda" in selected:
        metrics.append(
            _na_metric(
                "ev_ebitda", "EV/EBITDA", unit="倍",
                tooltip="金融型或 EBITDA≤0 不适用",
            )
            if finance_na or (ebitda is not None and ebitda <= 0)
            else metric(
                "ev_ebitda", "EV/EBITDA", ev_ebitda, unit="倍",
                tooltip="EV≈daily_basic.total_mv×10000+有息负债−货币资金；÷ income.ebitda；两者都有才计",
                extra={"ev": ev, "ebitda": ebitda, "unit": "yuan"},
                in_score=ev_ebitda is not None,
            )
        )
    if "ps_ttm" in display_extra or klass == "消费型":
        metrics.append(metric(
            "ps_ttm", "PS(TTM)", ps_ttm, unit="倍",
            tooltip="daily-basic.ps_ttm；消费型展示，不替代 PE 主分",
        ))
    if "dcf" in display_extra or klass == "消费型":
        from .profile import unavailable_copy
        metrics.append(_unavailable_metric(
            "dcf", "DCF",
            reason=unavailable_copy("dcf", "暂不提供"),
            tooltip="无折现现金流源，禁止模拟",
        ))
    return {
        "key": "price",
        "name": SCORE_LABELS["price"],
        "score": round(score, 2),
        "coverage": _coverage(scores),
        "conclusion": _conclusion_for(score, (
            "估值处于历史较低区间，安全边际相对较高。",
            "估值中性，需结合成长性判断。",
            "估值偏高或处于历史高位，需警惕业绩不及预期风险。",
        )),
        "risks": risks,
        "period_note": PEG_BASIS_NOTE,
        "metrics": metrics,
    }


def _earnings_inflection(indicator_rows: list[dict[str, Any]]) -> dict[str, Any]:
    series = [
        (_normalise_date(row.get("end_date")), _as_float(row.get("netprofit_yoy")))
        for row in _sorted_rows(indicator_rows)
    ]
    series = [(period, value) for period, value in series if value is not None]
    if len(series) < 2:
        return {"label": None, "available": False, "series": series[-4:]}
    prev, latest = series[-2][1], series[-1][1]
    label = None
    if prev < 0 <= latest:
        label = "转正"
    elif latest > prev >= 0:
        label = "加速"
    elif latest < 0 <= prev:
        label = "转负"
    return {"label": label, "available": label is not None, "series": series[-4:]}


def _technical_tags(factors: Mapping[str, Any], kline: Mapping[str, Any]) -> list[str]:
    latest = factors.get("latest") if isinstance(factors.get("latest"), Mapping) else {}
    ma = kline.get("ma") if isinstance(kline.get("ma"), Mapping) else {}
    tags: list[str] = []
    dif = _as_float(latest.get("macd_dif"))
    dea = _as_float(latest.get("macd_dea"))
    if dif is not None and dea is not None:
        tags.append("MACD金叉" if dif >= dea else "MACD死叉")
    ma20 = _as_float((ma.get("ma20") or [None])[-1] if isinstance(ma.get("ma20"), list) else None)
    ma60 = _as_float((ma.get("ma60") or [None])[-1] if isinstance(ma.get("ma60"), list) else None)
    ma250 = _as_float((ma.get("ma250") or [None])[-1] if isinstance(ma.get("ma250"), list) else None)
    if None not in (ma20, ma60, ma250) and ma20 >= ma60 >= ma250:
        tags.append("均线多头")
    rsi = _as_float(latest.get("rsi_6"))
    if rsi is not None:
        if rsi >= 70:
            tags.append("RSI超买")
        elif rsi <= 30:
            tags.append("RSI超卖")
    return tags


def _keyword_tags(payload: Any, keywords: Iterable[str]) -> list[dict[str, Any]]:
    """Reuse announcement-title matching: first hit per unique keyword."""
    tags: list[dict[str, Any]] = []
    seen: set[str] = set()
    names = [str(item).strip() for item in keywords if str(item).strip()]
    if not names:
        return tags
    for row in _items(payload):
        title = str(row.get("title") or "")
        if not title:
            continue
        for keyword in names:
            if keyword in title and keyword not in seen:
                seen.add(keyword)
                tags.append({
                    "keyword": keyword,
                    "title": title[:80],
                    "date": _normalise_date(row.get("date") or row.get("ann_date")),
                })
    return tags


def _announcement_tags(payload: Any) -> list[dict[str, Any]]:
    return _keyword_tags(payload, ANNOUNCEMENT_KEYWORDS)


def _industry_catalyst_tags(
    payload: Any,
    profile: Mapping[str, Any] | None,
) -> list[dict[str, Any]]:
    from .profile import catalyst_keywords_for

    return _keyword_tags(payload, catalyst_keywords_for(_mapped_class(profile)))


def _float_ratio(events: Mapping[str, Any], snapshot: Mapping[str, Any]) -> dict[str, Any]:
    rows = _items(events.get("share_float") if isinstance(events.get("share_float"), Mapping) else events.get("share_float"))
    price = _as_float(snapshot.get("price"))
    circ_mv = _as_float(snapshot.get("circ_mv"))
    total_float = 0.0
    counted = 0
    for row in rows:
        share = _as_float(_first_value(row, "float_share", "float_ratio"))
        if share is None:
            continue
        total_float += share
        counted += 1
    ratio = None
    if counted and price is not None and circ_mv not in (None, 0):
        # float_share 万股 × 现价 元 = 万元，与 circ_mv 同量纲
        ratio = total_float * price / circ_mv * 100.0
    return {
        "count": len(rows),
        "ratio": ratio,
        "available": ratio is not None,
    }


def _format_mkv_yi(mkv_wan: Any) -> str | None:
    """hold_market_value 合计为万元 → 展示为亿元。"""
    number = _as_float(mkv_wan)
    if number is None:
        return None
    return f"{number / 10000.0:.2f} 亿"


def _holder_number_metric(risk: Mapping[str, Any]) -> dict[str, Any]:
    holder = risk.get("holder_number") if isinstance(risk.get("holder_number"), Mapping) else {}
    value = _as_float(holder.get("value"))
    period = _normalise_date(holder.get("end_date") or holder.get("ann_date"))
    display = f"{int(value)} 户" if value is not None else None
    return metric(
        "holder_number",
        "股东户数",
        value,
        display=display,
        missing=value is None,
        period=period,
        tooltip=holder.get("note") or "tushare stk_holdernumber；无路由时保持数据缺失，不硬造",
        extra=holder if holder else {"available": False, "status": "unavailable"},
    )


def _format_fund_holdings(fund: Mapping[str, Any]) -> str:
    if not fund.get("available"):
        latest = fund.get("latest_available_quarter")
        if latest:
            return f"数据缺失（库内最近季度 {latest}）"
        return "数据缺失"
    parts: list[str] = []
    count = fund.get("holder_count")
    if count is not None:
        parts.append(f"{int(count)} 只")
    mkv_text = _format_mkv_yi(fund.get("total_mkv"))
    if mkv_text:
        parts.append(mkv_text)
    ratio = _as_float(fund.get("float_ratio"))
    if ratio is not None:
        parts.append(f"占流通 {ratio:.2f}%")
    text = " / ".join(parts) if parts else "数据缺失"
    quarter = fund.get("quarter")
    if quarter:
        text += f"（{quarter}）"
    return text


def _fund_or_research(
    fund_payload: Any,
    research_payload: Any,
    snapshot: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """优先用 ifund 汇总；旧 fund/portfolio 明细仅作兼容；失败标数据缺失。"""
    snapshot = snapshot or {}
    circ_mv = _as_float(snapshot.get("circ_mv"))
    if isinstance(fund_payload, Mapping) and fund_payload.get("source") == "ifund":
        if fund_payload.get("available") and (fund_payload.get("holder_count") or 0) > 0:
            mkv = _as_float(fund_payload.get("total_mkv"))
            ratio = _as_float(fund_payload.get("float_ratio"))
            if ratio is None and mkv is not None and circ_mv not in (None, 0):
                ratio = mkv / circ_mv * 100.0
            quarter = fund_payload.get("quarter")
            result = {
                "available": True,
                "degraded": False,
                "source": "ifund",
                "holder_count": fund_payload.get("holder_count"),
                "total_mkv": mkv,
                "float_ratio": ratio,
                "quarter": quarter,
                "latest_available_quarter": fund_payload.get("latest_available_quarter"),
                "note": fund_payload.get("note"),
                "tags": [f"基金持仓 {fund_payload.get('holder_count')} 只"],
            }
            result["display"] = _format_fund_holdings(result)
            return result
        return {
            "available": False,
            "degraded": True,
            "source": "ifund",
            "holder_count": None,
            "total_mkv": None,
            "float_ratio": None,
            "quarter": fund_payload.get("quarter"),
            "latest_available_quarter": fund_payload.get("latest_available_quarter"),
            "note": fund_payload.get("note") or "数据缺失",
            "tags": [],
            "display": _format_fund_holdings({
                "available": False,
                "latest_available_quarter": fund_payload.get("latest_available_quarter"),
            }),
        }

    rows = _items(fund_payload)
    if rows:
        mkv = sum(_as_float(row.get("mkv")) or 0.0 for row in rows)
        result = {
            "available": True,
            "degraded": False,
            "source": "fund_portfolio",
            "holder_count": len(rows),
            "total_mkv": mkv or None,
            "float_ratio": None,
            "quarter": None,
            "note": None,
            "tags": [f"基金持仓 {len(rows)} 条"],
        }
        result["display"] = _format_fund_holdings(result)
        return result
    research_rows = _items(research_payload)
    return {
        "available": False,
        "degraded": True,
        "source": None,
        "holder_count": None,
        "total_mkv": None,
        "float_ratio": None,
        "quarter": None,
        "note": "数据缺失",
        "tags": [f"研报 {len(research_rows)} 篇"] if research_rows else [],
        "display": "数据缺失",
    }


def _fund_holdings_metric(fund: Mapping[str, Any]) -> dict[str, Any]:
    return metric(
        "fund_holdings",
        "基金持仓",
        fund.get("holder_count"),
        display=_format_fund_holdings(fund),
        missing=not fund.get("available"),
        period=None,
        tooltip=fund.get("note") or "ifund fund_holdings 最近完整报告期；数量/市值/占流通",
        extra=fund,
    )


def _build_catalyst_card(
    events: Mapping[str, Any],
    indicator_rows: list[dict[str, Any]],
    snapshot: Mapping[str, Any],
    factors: Mapping[str, Any],
    kline: Mapping[str, Any],
    announcement_payload: Any,
    fund_payload: Any,
    research_payload: Any,
    profile: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    from .profile import industry_catalyst_bonus

    dividend = events.get("dividend") if isinstance(events.get("dividend"), Mapping) else {}
    repurchase = events.get("repurchase") if isinstance(events.get("repurchase"), Mapping) else {}
    float_info = _float_ratio(events, snapshot)
    inflection = _earnings_inflection(indicator_rows)
    tech_tags = _technical_tags(factors, kline)
    ann_tags = _announcement_tags(announcement_payload)
    industry_tags = _industry_catalyst_tags(announcement_payload, profile)
    fund = _fund_or_research(fund_payload, research_payload, snapshot)
    industry_bonus = industry_catalyst_bonus(len(industry_tags))

    score = 70.0
    if inflection.get("label") in {"转正", "加速"}:
        score += 30.0
    if any(tag["keyword"] in {"合同", "中标"} for tag in ann_tags):
        score += 20.0
    if any(tag["keyword"] == "回购" for tag in ann_tags) or (repurchase.get("count") or 0) > 0:
        score += 10.0
    if fund.get("available") and (fund.get("holder_count") or 0) > 0:
        score += 20.0
    if float_info.get("ratio") is not None and float_info["ratio"] > 10:
        score -= 30.0
    if any(tag["keyword"] == "减持" for tag in ann_tags):
        score -= 20.0
    score += industry_bonus
    score = max(0.0, min(100.0, score))

    risks: list[str] = []
    if float_info.get("ratio") is not None and float_info["ratio"] > 10:
        risks.append("未来 90 天解禁规模占流通市值偏高")
    if any(tag["keyword"] == "减持" for tag in ann_tags):
        risks.append("近期出现减持相关公告")

    focus = []
    if inflection.get("label"):
        focus.append(f"业绩{inflection['label']}")
    if ann_tags:
        focus.append(ann_tags[0]["keyword"] + "公告")
    if not focus and (dividend.get("count") or 0) > 0:
        focus.append("分红落地")
    if not focus:
        focus.append("暂无明确催化")

    div_count = dividend.get("count") or 0
    repo_count = repurchase.get("count") or 0
    float_empty = not float_info.get("available")
    metrics = [
        metric(
            "dividend_count", "分红", None if div_count == 0 else div_count,
            display="无分红记录" if div_count == 0 else f"{int(div_count)} 条",
            missing=False,
            tooltip="复用 fina/dividend；count=0 表示窗口内无记录，不是源缺失",
        ),
        metric(
            "share_float_90d", "未来90天解禁", float_info.get("ratio"), unit="%",
            display="近期无解禁" if float_empty else None,
            missing=False,
            tooltip="share-float 窗口 90 天；估算比例 = float_share×现价/circ_mv；空窗显示近期无解禁",
            extra=float_info,
        ),
        metric(
            "repurchase_count", "回购", None if repo_count == 0 else repo_count,
            display="无回购记录" if repo_count == 0 else f"{int(repo_count)} 条",
            missing=False,
            tooltip="复用 fina/repurchase；count=0 表示窗口内无记录，不是源缺失",
        ),
        metric(
            "earnings_inflection", "业绩拐点", None,
            display=inflection.get("label") or "无拐点信号",
            missing=False,
            tooltip="netprofit_yoy 序列：转正 / 加速 / 转负；未识别则无拐点信号",
            extra=inflection,
        ),
        metric(
            "technical_tags", "技术信号", None,
            display="、".join(tech_tags) if tech_tags else "数据缺失",
            missing=not tech_tags,
            tooltip="复用 factors，仅标签不加分",
            extra={"tags": tech_tags},
        ),
        metric(
            "announcement_tags", "公告关键词", None,
            display="、".join(tag["keyword"] for tag in ann_tags) if ann_tags else "近期无重点公告",
            missing=False,
            tooltip="aspd/announcements 标题含 减持/合同/回购/中标，仅标签；无匹配则近期无重点公告",
            extra={"tags": ann_tags},
        ),
        metric(
            "industry_catalyst_tags", "行业催化剂", None,
            display=(
                "行业催化剂：" + "/".join(tag["keyword"] for tag in industry_tags)
                if industry_tags
                else "无行业催化标签"
            ),
            missing=False,
            tooltip=(
                "分行业催化剂词典命中公告标题；每标签 +2、封顶 +6；无命中不扣分"
                + (f"；本次 +{industry_bonus:.0f}" if industry_bonus else "")
            ),
            extra={"tags": industry_tags, "bonus": industry_bonus},
            in_score=bool(industry_tags),
        ),
        _fund_holdings_metric(fund),
    ]
    return {
        "key": "catalyst",
        "name": SCORE_LABELS["catalyst"],
        "score": round(score, 2),
        "coverage": 1.0,
        "conclusion": f"未来关注{focus[0]}。" + (f"其次关注{focus[1]}。" if len(focus) > 1 else ""),
        "risks": risks,
        "focus": focus,
        "metrics": metrics,
    }


def build_cards(context: Mapping[str, Any]) -> dict[str, Any]:
    """Build the five 2.0 cards from already-fetched source payloads."""
    indicator_rows = _sorted_rows(context.get("indicator_rows") or [])
    income_rows = _sorted_rows(context.get("income_rows") or [])
    balance_rows = _sorted_rows(context.get("balance_rows") or [])
    cashflow_rows = _sorted_rows(context.get("cashflow_rows") or [])
    mainbz_rows = _sorted_rows(context.get("mainbz_rows") or [])
    snapshot = context.get("snapshot") if isinstance(context.get("snapshot"), Mapping) else {}
    valuation = context.get("valuation") if isinstance(context.get("valuation"), Mapping) else {}
    risk = context.get("risk") if isinstance(context.get("risk"), Mapping) else {}
    events = context.get("events") if isinstance(context.get("events"), Mapping) else {}
    factors = context.get("factors") if isinstance(context.get("factors"), Mapping) else {}
    kline = context.get("kline") if isinstance(context.get("kline"), Mapping) else {}
    fund = _fund_or_research(context.get("fund_portfolio"), context.get("research"), snapshot)
    industry = context.get("industry") if isinstance(context.get("industry"), Mapping) else {}
    profile = _profile_from(
        context.get("profile") if isinstance(context.get("profile"), Mapping) else None,
        industry,
    )

    return {
        "business": _build_business_card(
            indicator_rows, income_rows, balance_rows, cashflow_rows, mainbz_rows, industry, profile,
            bank_rows=_bank_rows_from(context),
        ),
        "company": _build_company_card(indicator_rows, income_rows, risk, fund, industry, profile),
        "finance": _build_finance_card(
            income_rows, balance_rows, cashflow_rows, indicator_rows, risk, industry, profile,
        ),
        "price": _build_price_card(
            snapshot, valuation, context.get("forecast"), income_rows, indicator_rows,
            balance_rows, profile, industry,
        ),
        "catalyst": _build_catalyst_card(
            events, indicator_rows, snapshot, factors, kline,
            context.get("announcements"),
            context.get("fund_portfolio"),
            context.get("research"),
            profile,
        ),
    }


INDUSTRY_PERCENTILE_METRIC_KEYS = {
    "pe_ttm": "pe_industry_percentile",
    "roe": "roe_industry_percentile",
    "grossprofit_margin": "gross_industry_percentile",
}


def infer_peers_reason(percentiles: Mapping[str, Any] | None) -> str | None:
    """Map warmup/sample failure to a frontend-facing reason (not 「数据缺失」)."""
    values = percentiles if isinstance(percentiles, Mapping) else {}
    reason = values.get("reason")
    if reason in PEERS_UNAVAILABLE_REASONS:
        return str(reason)
    status = values.get("status")
    if status in {"not_loaded"}:
        return "peers_not_loaded"
    if status in {"timeout", "unavailable", "error"}:
        return "peers_unavailable"
    if status == "sample_empty":
        return "sample_empty"
    if values.get("sample_count") == 0 and status in {"loaded", "cached"}:
        return "sample_empty"
    return None


def apply_industry_percentiles(
    cards: Mapping[str, Any],
    percentiles: Mapping[str, Any] | None,
) -> dict[str, Any]:
    """Fill industry-percentile metrics. Cold-start uses hint copy; true holes stay 「数据缺失」."""
    payload = {key: dict(card) if isinstance(card, Mapping) else card for key, card in dict(cards).items()}
    values = percentiles if isinstance(percentiles, Mapping) else {}
    reason = infer_peers_reason(values)
    for source_key, metric_key in INDUSTRY_PERCENTILE_METRIC_KEYS.items():
        number = _as_float(values.get(source_key))
        for card in payload.values():
            if not isinstance(card, dict):
                continue
            metrics = card.get("metrics")
            if not isinstance(metrics, list):
                continue
            updated = []
            for item in metrics:
                if not isinstance(item, Mapping) or item.get("key") != metric_key:
                    updated.append(item)
                    continue
                if item.get("not_applicable"):
                    updated.append(item)
                    continue
                extra = {
                    "peer_metric": item.get("peer_metric") or source_key,
                    "industry_percentile": True,
                    "in_score": False,
                }
                if number is None and reason in PEERS_UNAVAILABLE_REASONS:
                    extra["reason"] = reason
                    extra["unavailable"] = True
                    updated.append(
                        metric(
                            metric_key,
                            str(item.get("label") or metric_key),
                            None,
                            unit="%",
                            tooltip=str(item.get("tooltip") or PERCENTILE_PHASE2_NOTE),
                            missing=False,
                            display=PEERS_UNAVAILABLE_DISPLAY,
                            extra=extra,
                        )
                    )
                    continue
                updated.append(
                    metric(
                        metric_key,
                        str(item.get("label") or metric_key),
                        number,
                        unit="%",
                        tooltip=str(item.get("tooltip") or PERCENTILE_PHASE2_NOTE),
                        extra=extra,
                    )
                )
            card["metrics"] = updated
    return payload


def score_from_cards(
    cards: Mapping[str, Any],
    *,
    risk_penalties: Mapping[str, Any] | None = None,
    profile: Mapping[str, Any] | None = None,
    weights: Mapping[str, Any] | None = None,
    flags: Mapping[str, Any] | None = None,
    indicator_rows: Any = None,
    cashflow_rows: Any = None,
) -> dict[str, Any]:
    from .profile import apply_rating_guards, weights_for_profile

    scores = {key: (cards.get(key) or {}).get("score") for key in DIMENSION_KEYS}
    coverage = {key: (cards.get(key) or {}).get("coverage", 1.0) for key in DIMENSION_KEYS}
    resolved = weights if weights is not None else weights_for_profile(profile)
    result = calculate_score(
        scores=scores,
        coverage=coverage,
        risk_penalties=risk_penalties,
        weights=resolved,
    )
    return apply_rating_guards(
        result,
        profile,
        cards,
        flags=flags,
        indicator_rows=indicator_rows,
        cashflow_rows=cashflow_rows,
    )


def _quality_word(score: Any) -> str:
    number = _as_float(score)
    if number is None:
        return "中"
    if number >= 80:
        return "好"
    if number >= 60:
        return "中"
    return "差"


def _valuation_word(pe_percentile: Any) -> str:
    number = _as_float(pe_percentile)
    if number is None:
        return "未知分位"
    if number < 40:
        return "历史较低分位"
    if number <= 60:
        return "历史中位"
    return "历史偏高分位"


def _compete_word(company_score: Any) -> str:
    number = _as_float(company_score)
    if number is None:
        return "待观察竞争格局"
    if number >= 80:
        return "竞争优势"
    if number >= 60:
        return "中等竞争地位"
    return "壁垒尚不清晰"


CONCLUSION_SOFT_LIMIT = 160


def split_rule_conclusion(text: str, *, limit: int = CONCLUSION_SOFT_LIMIT) -> str:
    """Keep one paragraph under ``limit``; otherwise split after the first sentence."""
    raw = str(text or "").strip()
    if len(raw) <= limit:
        return raw
    first = raw.find("。")
    if 8 <= first < limit:
        rest = raw[first + 1:].strip()
        if rest:
            return f"{raw[: first + 1]}\n\n{rest}"
    cut = raw.rfind("，", 0, limit)
    if cut < 8:
        cut = limit
    return f"{raw[:cut]}\n\n{raw[cut:].lstrip('，')}"


def build_rule_conclusion(
    *,
    name: str | None,
    industry_label: str | None,
    cards: Mapping[str, Any],
    rating: str | None,
    pe_percentile: Any = None,
    profile: Mapping[str, Any] | None = None,
) -> str:
    """规则结论：可选「大类·周期·风格」前缀，软上限约 160 字，超长分两段。"""
    company = cards.get("company") if isinstance(cards.get("company"), Mapping) else {}
    finance = cards.get("finance") if isinstance(cards.get("finance"), Mapping) else {}
    catalyst = cards.get("catalyst") if isinstance(cards.get("catalyst"), Mapping) else {}
    focus = catalyst.get("focus") if isinstance(catalyst.get("focus"), list) and catalyst.get("focus") else ["后续催化"]
    risks = finance.get("risks") or company.get("risks") or ["估值与基本面变化"]
    body = (
        f"{name or '该公司'}在{industry_label or '所属行业'}中具备{_compete_word(company.get('score'))}，"
        f"财务质量{_quality_word(finance.get('score'))}，"
        f"当前估值处于{_valuation_word(pe_percentile)}。"
        f"未来关注{focus[0]}与{risks[0]}。综合评级：{rating or '中性'}。"
    )
    if isinstance(profile, Mapping) and (
        profile.get("industry_class") or profile.get("style") or profile.get("cycle")
    ):
        cycle = profile.get("cycle")
        cycle_label = "未知" if cycle in (None, "", "unknown") else str(cycle)
        prefix = "·".join(
            [
                str(profile.get("industry_class") or "未分类"),
                cycle_label,
                str(profile.get("style") or "平衡型"),
            ]
        )
        text = f"{prefix}。{body}"
    else:
        text = body
    return split_rule_conclusion(text)


def _bank_rows_from(context: Mapping[str, Any]) -> list[dict[str, Any]]:
    direct = context.get("bank_rows")
    if isinstance(direct, list):
        return [row for row in direct if isinstance(row, Mapping)]
    packed = context.get("bank_indicator")
    if isinstance(packed, Mapping) and isinstance(packed.get("items"), list):
        return [row for row in packed["items"] if isinstance(row, Mapping)]
    return []


def context_from_aggregate(aggregate: Mapping[str, Any]) -> dict[str, Any]:
    """Recover a cards context from a persisted 1.0/2.0 aggregate."""
    fundamental = aggregate.get("fundamental") if isinstance(aggregate.get("fundamental"), Mapping) else {}
    history = fundamental.get("history") if isinstance(fundamental.get("history"), list) else []
    latest = fundamental.get("latest") if isinstance(fundamental.get("latest"), Mapping) else {}
    indicator_rows = list(history) or ([latest] if latest else [])
    cashflow_rows = fundamental.get("cashflow_history") if isinstance(fundamental.get("cashflow_history"), list) else []
    extra = aggregate.get("statements") if isinstance(aggregate.get("statements"), Mapping) else {}
    return {
        "indicator_rows": indicator_rows,
        "income_rows": extra.get("income") or aggregate.get("income_rows") or [],
        "balance_rows": extra.get("balancesheet") or aggregate.get("balance_rows") or [],
        "cashflow_rows": extra.get("cashflow") or cashflow_rows,
        "mainbz_rows": extra.get("mainbz") or aggregate.get("mainbz_rows") or [],
        "snapshot": aggregate.get("snapshot") or {},
        "valuation": aggregate.get("valuation") or {},
        "risk": aggregate.get("risk") or {},
        "events": aggregate.get("events") or {},
        "factors": aggregate.get("factors") or {},
        "kline": aggregate.get("kline") or {},
        "forecast": aggregate.get("forecast"),
        "announcements": aggregate.get("announcements"),
        "fund_portfolio": aggregate.get("fund_portfolio"),
        "research": aggregate.get("research"),
        "industry": aggregate.get("industry") or {},
        "bank_rows": _bank_rows_from(aggregate),
    }


def ensure_v2_aggregate(aggregate: Mapping[str, Any]) -> dict[str, Any]:
    """Return a 2.0 aggregate, rematerializing cards/score from cached 1.0 data."""
    payload = dict(aggregate)
    already_v2 = (
        payload.get("schema_version") == "2.0"
        and isinstance(payload.get("cards"), Mapping)
        and is_v2_score(payload.get("score") if isinstance(payload.get("score"), Mapping) else None)
    )
    risk = payload.get("risk") if isinstance(payload.get("risk"), Mapping) else {}
    penalty = risk.get("risk_penalty") if isinstance(risk.get("risk_penalty"), Mapping) else {}
    industry = payload.get("industry") if isinstance(payload.get("industry"), Mapping) else {}
    if not industry.get("label"):
        industry = build_industry(
            payload.get("sw_industry"),
            payload.get("comparable") if isinstance(payload.get("comparable"), Mapping) else {},
        )
    from .profile import build_profile

    profile = build_profile(industry)
    context = context_from_aggregate(payload)
    context["industry"] = industry
    context["profile"] = profile
    cards = build_cards(context)
    score = score_from_cards(
        cards,
        risk_penalties=penalty.get("items") if isinstance(penalty, Mapping) else None,
        profile=profile,
        indicator_rows=context.get("indicator_rows"),
        cashflow_rows=context.get("cashflow_rows"),
    )
    snapshot = payload.get("score") if isinstance(payload.get("score"), Mapping) else {}
    if isinstance(snapshot.get("data_snapshot"), Mapping):
        score["data_snapshot"] = dict(snapshot["data_snapshot"])
    if not already_v2:
        score["recomputed_note"] = "按 2.0 重算"
    report_period = (
        cards.get("business", {}).get("period")
        or (score.get("data_snapshot") or {}).get("fundamental_period")
    )
    payload["schema_version"] = "2.0"
    payload["cards"] = cards
    payload["score"] = score
    payload["industry"] = industry
    payload["profile"] = profile
    payload["report_period"] = report_period
    payload["report_period_note"] = _period_note(report_period)
    payload["rule_conclusion"] = build_rule_conclusion(
        name=str(payload.get("name") or "") or None,
        industry_label=industry.get("label"),
        cards=cards,
        rating=score.get("rating"),
        pe_percentile=(payload.get("valuation") or {}).get("pe_percentile") if isinstance(payload.get("valuation"), Mapping) else None,
        profile=profile,
    )
    return payload


__all__ = [
    "ANNOUNCEMENT_KEYWORDS",
    "DEFAULT_NA_INDUSTRIES",
    "FINANCE_NA_INDUSTRIES",
    "FINANCE_NA_METRIC_KEYS",
    "INDUSTRY_PERCENTILE_METRIC_KEYS",
    "NA_INDUSTRY_METRIC_KEYS",
    "PEERS_UNAVAILABLE_DISPLAY",
    "PEERS_UNAVAILABLE_REASONS",
    "CONCLUSION_SOFT_LIMIT",
    "PEG_BASIS_NOTE",
    "PERCENTILE_PHASE2_NOTE",
    "PERIOD_NOTE_SUFFIX",
    "RD_FCF_NA_METRIC_KEYS",
    "apply_industry_percentiles",
    "build_cards",
    "build_industry",
    "build_rule_conclusion",
    "context_from_aggregate",
    "ensure_v2_aggregate",
    "infer_peers_reason",
    "is_finance_na_industry",
    "is_na_industry",
    "metric",
    "na_industry_names",
    "score_from_cards",
    "split_rule_conclusion",
]
