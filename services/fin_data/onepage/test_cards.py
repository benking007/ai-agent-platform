from __future__ import annotations

from onepage.calculator import is_v2_score
from onepage.cards import (
    DEFAULT_NA_INDUSTRIES,
    PEERS_UNAVAILABLE_DISPLAY,
    apply_industry_percentiles,
    build_cards,
    build_rule_conclusion,
    ensure_v2_aggregate,
    is_finance_na_industry,
    is_na_industry,
    metric,
    na_industry_names,
)


def _context() -> dict:
    return {
        "indicator_rows": [
            {"end_date": "20231231", "roe_dt": 28.0, "roe": 28.0, "grossprofit_margin": 91.0,
             "netprofit_margin": 50.0, "netprofit_yoy": 10.0, "tr_yoy": 12.0},
            {"end_date": "20241231", "roe_dt": 30.0, "roe": 30.0, "grossprofit_margin": 91.2,
             "netprofit_margin": 51.0, "netprofit_yoy": 8.0, "tr_yoy": 10.0},
            {"end_date": "20250630", "roe_dt": 15.0, "roe": 15.0, "grossprofit_margin": 91.5,
             "netprofit_margin": 52.0, "netprofit_yoy": 6.0, "tr_yoy": 9.0},
        ],
        "income_rows": [
            {"end_date": "20250630", "revenue": 800.0, "n_income": 400.0, "rd_exp": 8.0, "sell_exp": 16.0},
        ],
        "balance_rows": [
            {"end_date": "20250630", "accounts_receiv": 20.0, "inventories": 40.0, "total_assets": 2000.0,
             "st_borr": 0, "lt_borr": None, "goodwill": 1.0, "total_hldr_eqy_exc_min_int": 1000.0},
        ],
        "cashflow_rows": [
            {"end_date": "20231231", "n_cashflow_act": 350.0, "free_cashflow": 200.0},
            {"end_date": "20241231", "n_cashflow_act": 380.0, "free_cashflow": 220.0},
            {"end_date": "20250630", "n_cashflow_act": 420.0, "free_cashflow": 80.0},
        ],
        "mainbz_rows": [
            {"end_date": "20251231", "bz_item": "白酒", "bz_sales": 96.0, "type": "P"},
            {"end_date": "20251231", "bz_item": "系列酒", "bz_sales": 4.0, "type": "P"},
        ],
        "snapshot": {"price": 1300.0, "pe_ttm": 20.0, "pb": 6.0, "dividend_yield": 4.0, "circ_mv": 160000000},
        "valuation": {"pe_percentile": 35.0, "pb_percentile": 40.0, "pe_ttm": 20.0, "pb": 6.0},
        "risk": {
            "goodwill": {"to_net_assets_percent": 0.1, "available": True},
            "pledge": {"pledge_ratio": 0.0, "available": True},
            "risk_penalty": {"items": {}},
        },
        "events": {
            "dividend": {"count": 2, "items": [{"ann_date": "20260601"}]},
            "share_float": {"count": 0, "items": []},
            "repurchase": {"count": 0, "items": []},
        },
        "factors": {"latest": {"macd_dif": 1.0, "macd_dea": 0.2, "rsi_6": 55.0}},
        "kline": {"ma": {"ma20": [100], "ma60": [90], "ma250": [80]}},
        "forecast": {"records": [
            {"year": 2026, "eps_avg": 70.0, "n_institutions": 20},
            {"year": 2027, "eps_avg": 75.0, "n_institutions": 18},
        ]},
        "announcements": {"records": [{"title": "关于回购股份的进展公告", "date": "2026-08-01"}]},
        "fund_portfolio": {},
        "research": {"records": [{"emRatingName": "买入"}]},
    }


def test_metric_missing_is_not_zero() -> None:
    item = metric("grossprofit_margin", "毛利率", None, unit="%", period="2026-06-30")
    assert item["missing"] is True
    assert item["display"] == "数据缺失"
    assert item["value"] is None
    assert "非 TTM" in (item["period_note"] or "")


def test_metric_undisclosed_receivable_is_zero_with_label() -> None:
    item = metric("ar_to_revenue", "应收/营收", 0, unit="%", undisclosed=True)
    assert item["undisclosed"] is True
    assert item["display"] == "未披露"
    assert item["value"] == 0.0


def test_five_cards_have_score_conclusion_and_period_notes() -> None:
    cards = build_cards(_context())
    for key in ("business", "company", "finance", "price", "catalyst"):
        card = cards[key]
        assert card["name"]
        assert 0 <= card["score"] <= 100
        assert card["conclusion"]
        assert len(card["metrics"]) >= 3
    business = cards["business"]
    assert any("非 TTM" in (item.get("period_note") or "") for item in business["metrics"])
    assert business["percentile_note"] == "行业分位仅展示，不进主评分"
    pe_industry = next(item for item in cards["price"]["metrics"] if item["key"] == "pe_industry_percentile")
    assert pe_industry["display"] == "数据缺失"
    assert pe_industry["missing"] is True
    assert pe_industry.get("industry_percentile") is True
    mix = next(item for item in business["metrics"] if item["key"] == "revenue_mix")
    assert "白酒" in (mix["display"] or "")
    price = cards["price"]
    peg = next(item for item in price["metrics"] if item["key"] == "peg")
    assert peg["missing"] is False
    assert "EPS" in (peg["tooltip"] or "")
    catalyst = cards["catalyst"]
    assert any(item["key"] == "technical_tags" for item in catalyst["metrics"])
    fund = next(item for item in catalyst["metrics"] if item["key"] == "fund_holdings")
    assert fund["missing"] is True
    assert fund["display"] == "数据缺失"
    company_fund = next(item for item in cards["company"]["metrics"] if item["key"] == "fund_holdings")
    assert company_fund["missing"] is True
    assert company_fund["display"] == "数据缺失"
    inflection = next(item for item in catalyst["metrics"] if item["key"] == "earnings_inflection")
    assert inflection["label"] == "业绩拐点"
    assert inflection["display"] in {"转正", "加速", "转负", "无拐点信号"}


def test_metric_extra_does_not_overwrite_contract_label() -> None:
    item = metric(
        "earnings_inflection",
        "业绩拐点",
        None,
        display="转负",
        missing=False,
        extra={"label": "转负", "available": True, "series": []},
    )
    assert item["label"] == "业绩拐点"
    assert item["display"] == "转负"
    assert item["available"] is True


def test_rule_conclusion_is_within_160_chars() -> None:
    cards = build_cards(_context())
    text = build_rule_conclusion(
        name="贵州茅台",
        industry_label="食品饮料 - 白酒",
        cards=cards,
        rating="良好",
        pe_percentile=35,
    )
    assert "贵州茅台" in text
    assert "综合评级：良好" in text
    assert len(text.replace("\n\n", "")) <= 160
    from onepage.profile import build_profile
    prefixed = build_rule_conclusion(
        name="贵州茅台",
        industry_label="食品饮料 - 白酒",
        cards=cards,
        rating="良好",
        pe_percentile=35,
        profile=build_profile({"l1": "食品饮料", "l2": "白酒Ⅱ"}),
    )
    assert prefixed.startswith("消费型·成熟期·平衡型")


def test_zero_events_display_empty_copy_not_missing() -> None:
    cards = build_cards(_context())
    catalyst = cards["catalyst"]
    dividend = next(item for item in catalyst["metrics"] if item["key"] == "dividend_count")
    share_float = next(item for item in catalyst["metrics"] if item["key"] == "share_float_90d")
    repurchase = next(item for item in catalyst["metrics"] if item["key"] == "repurchase_count")
    assert dividend["display"] == "2 条"
    assert share_float["display"] == "近期无解禁"
    assert share_float["missing"] is False
    assert share_float["value"] is None
    assert repurchase["display"] == "无回购记录"
    assert repurchase["missing"] is False
    assert repurchase["value"] is None

    empty = _context()
    empty["events"] = {
        "dividend": {"count": 0, "items": []},
        "share_float": {"count": 0, "items": []},
        "repurchase": {"count": 0, "items": []},
    }
    empty["announcements"] = {"records": [{"title": "日常关联交易公告", "date": "2026-08-01"}]}
    empty_cards = build_cards(empty)["catalyst"]
    empty_div = next(item for item in empty_cards["metrics"] if item["key"] == "dividend_count")
    empty_ann = next(item for item in empty_cards["metrics"] if item["key"] == "announcement_tags")
    empty_inf = next(item for item in empty_cards["metrics"] if item["key"] == "earnings_inflection")
    assert empty_div["display"] == "无分红记录"
    assert empty_div["missing"] is False
    assert empty_div["value"] is None
    assert "0 条" not in empty_div["display"]
    assert empty_ann["display"] == "近期无重点公告"
    assert empty_ann["missing"] is False
    assert empty_inf["display"] == "无拐点信号"


def test_negative_eps_growth_uses_peg_20_path() -> None:
    ctx = _context()
    ctx["forecast"] = {"records": [
        {"year": 2026, "eps_avg": 10.0, "n_institutions": 8},
        {"year": 2027, "eps_avg": 6.0, "n_institutions": 8},
    ]}
    price = build_cards(ctx)["price"]
    growth = next(item for item in price["metrics"] if item["key"] == "eps_growth_2y")
    assert growth.get("negative_growth") is True
    assert growth["value"] < 0
    assert "负增长" in "；".join(price["risks"])
    from onepage.calculator import peg_score
    assert peg_score(3.0, negative_growth=True) == 20.0


def test_legacy_aggregate_rematerializes_without_error() -> None:
    legacy = {
        "code": "600519",
        "name": "贵州茅台",
        "as_of": "2026-08-17",
        "snapshot": {"price": 1297.99, "pe_ttm": 19.85, "pb": 6.4, "dividend_yield": 4.0},
        "fundamental": {
            "latest": {"end_date": "20260630", "roe": 15.0, "grossprofit_margin": 91.0,
                       "netprofit_margin": 50.0, "tr_yoy": 9.0, "netprofit_yoy": 6.0},
            "history": [
                {"end_date": "20241231", "roe": 30.0, "netprofit_yoy": 8.0},
                {"end_date": "20260630", "roe": 15.0, "grossprofit_margin": 91.0, "netprofit_yoy": 6.0},
            ],
            "cashflow_history": [{"end_date": "20241231", "n_cashflow_act": 100, "free_cashflow": 80}],
        },
        "valuation": {"pe_percentile": 40.0, "pb_percentile": 45.0, "pe_ttm": 19.85, "pb": 6.4},
        "risk": {"goodwill": {"to_net_assets_percent": 0.1}, "pledge": {"pledge_ratio": 0.0},
                 "risk_penalty": {"items": {}}},
        "events": {"dividend": {"count": 1, "items": []}, "share_float": {"count": 0, "items": []},
                   "repurchase": {"count": 0, "items": []}},
        "factors": {"latest": {}},
        "kline": {"ma": {}},
        "forecast": {"records": []},
        "comparable": {"industry": {"name": "食品饮料"}},
        "score": {
            "total": 70.0,
            "rating": "增持",
            "breakdown": {"fundamental": 80, "valuation": 60, "flow": 50, "technical": 40, "sentiment": 70},
        },
    }
    upgraded = ensure_v2_aggregate(legacy)
    assert upgraded["schema_version"] == "2.0"
    assert is_v2_score(upgraded["score"])
    assert upgraded["score"]["recomputed_note"] == "按 2.0 重算"
    assert upgraded["score"]["rating"] in {"优秀", "良好", "中性", "警惕"}
    assert set(upgraded["cards"]) == {"business", "company", "finance", "price", "catalyst"}
    missing = next(
        item for item in upgraded["cards"]["business"]["metrics"] if item["key"] == "ar_to_revenue"
    )
    assert missing["display"] == "数据缺失"
    assert missing["value"] is None


def test_industry_percentiles_are_display_only_and_missing_stays_missing() -> None:
    cards = build_cards(_context())
    before = cards["price"]["score"]
    filled = apply_industry_percentiles(cards, {"pe_ttm": 22.5, "roe": None, "grossprofit_margin": 80.0})
    pe = next(item for item in filled["price"]["metrics"] if item["key"] == "pe_industry_percentile")
    roe = next(item for item in filled["company"]["metrics"] if item["key"] == "roe_industry_percentile")
    gross = next(item for item in filled["business"]["metrics"] if item["key"] == "gross_industry_percentile")
    assert pe["display"] == "22.50%"
    assert pe["missing"] is False
    assert pe.get("in_score") is False
    assert roe["display"] == "数据缺失"
    assert roe["value"] is None
    assert gross["display"] == "80.00%"
    assert filled["price"]["score"] == before


def test_ifund_holdings_show_on_company_and_catalyst() -> None:
    ctx = _context()
    ctx["fund_portfolio"] = {
        "available": True,
        "source": "ifund",
        "quarter": "2026Q2",
        "holder_count": 1728,
        "total_mkv": 7003453.65,
        "float_ratio": None,
        "note": "ifund fund_holdings，报告期 2026Q2",
    }
    cards = build_cards(ctx)
    for key in ("company", "catalyst"):
        item = next(metric for metric in cards[key]["metrics"] if metric["key"] == "fund_holdings")
        assert item["missing"] is False
        assert "1728 只" in item["display"]
        assert "700.35 亿" in item["display"]
        assert "占流通" in item["display"]
        assert "2026Q2" in item["display"]
        assert item["holder_count"] == 1728
        assert "ifund" in (item.get("tooltip") or "")


def test_ifund_holdings_degrade_when_circ_mv_missing() -> None:
    ctx = _context()
    ctx["snapshot"] = {**ctx["snapshot"], "circ_mv": None}
    ctx["fund_portfolio"] = {
        "available": True,
        "source": "ifund",
        "quarter": "2026Q2",
        "holder_count": 1728,
        "total_mkv": 7003453.65,
        "float_ratio": None,
        "note": "ifund fund_holdings，报告期 2026Q2",
    }
    cards = build_cards(ctx)
    item = next(metric for metric in cards["company"]["metrics"] if metric["key"] == "fund_holdings")
    assert item["missing"] is False
    assert "1728 只" in item["display"]
    assert "700.35 亿" in item["display"]
    assert "占流通" not in item["display"]
    assert item.get("float_ratio") is None


def test_holder_number_shows_on_company_card() -> None:
    ctx = _context()
    ctx["risk"] = {
        **ctx["risk"],
        "holder_number": {
            "available": True,
            "value": 296404,
            "end_date": "2026-06-30",
            "note": "tushare stk_holdernumber；报告期股东户数，非日频",
        },
    }
    cards = build_cards(ctx)
    item = next(metric for metric in cards["company"]["metrics"] if metric["key"] == "holder_number")
    assert item["missing"] is False
    assert item["display"] == "296404 户"
    assert item["period"] == "2026-06-30"


def test_fund_missing_shows_latest_available_quarter() -> None:
    ctx = _context()
    ctx["fund_portfolio"] = {
        "available": False,
        "source": "ifund",
        "holder_count": 0,
        "latest_available_quarter": "2026Q2",
        "note": "ifund 无该股基金持仓（库内最近季度 2026Q2）",
    }
    cards = build_cards(ctx)
    item = next(metric for metric in cards["company"]["metrics"] if metric["key"] == "fund_holdings")
    assert item["missing"] is True
    assert item["display"] == "数据缺失（库内最近季度 2026Q2）"


def test_goodwill_none_is_undisclosed() -> None:
    ctx = _context()
    ctx["risk"] = {
        **ctx["risk"],
        "goodwill": {"to_net_assets_percent": None, "goodwill": None, "available": False},
    }
    cards = build_cards(ctx)
    item = next(metric for metric in cards["company"]["metrics"] if metric["key"] == "goodwill_to_equity")
    assert item["undisclosed"] is True
    assert item["display"] == "未披露"
    assert item["missing"] is False


def test_default_na_industries_cover_rd_fcf_sectors() -> None:
    assert na_industry_names() == DEFAULT_NA_INDUSTRIES
    assert set(DEFAULT_NA_INDUSTRIES) >= {
        "银行",
        "非银金融",
        "房地产",
        "建筑装饰",
        "钢铁",
        "交通运输",
        "商贸零售",
        "公用事业",
    }
    assert is_na_industry({"l1": "房地产", "l2": "房地产开发"}) is True
    assert is_finance_na_industry({"l1": "房地产", "l2": "房地产开发"}) is False
    assert is_finance_na_industry({"l1": "非银金融", "l2": "保险Ⅱ"}) is True


def test_real_estate_marks_rd_and_fcf_na_keeps_gross() -> None:
    ctx = _context()
    ctx["industry"] = {"l1": "房地产", "l2": "房地产开发", "label": "房地产 - 房地产开发"}
    ctx["income_rows"] = [
        {"end_date": "20250630", "revenue": 800.0, "n_income": 400.0, "rd_exp": None, "sell_exp": 16.0},
    ]
    cards = build_cards(ctx)
    rd = next(item for item in cards["company"]["metrics"] if item["key"] == "rd_exp_ratio")
    fcf = next(item for item in cards["finance"]["metrics"] if item["key"] == "free_cashflow_trend")
    gross = next(item for item in cards["business"]["metrics"] if item["key"] == "grossprofit_margin")
    sell = next(item for item in cards["company"]["metrics"] if item["key"] == "sell_exp_ratio")
    ar = next(item for item in cards["business"]["metrics"] if item["key"] == "ar_to_revenue")
    assert rd["display"] == "不适用"
    assert rd["not_applicable"] is True
    assert rd["missing"] is False
    assert fcf["display"] == "不适用"
    assert fcf["not_applicable"] is True
    assert gross["display"] != "不适用"
    assert gross["missing"] is False
    assert sell["display"] != "不适用"
    assert ar["display"] != "不适用"


def test_industry_percentiles_cold_start_shows_pending_copy() -> None:
    cards = build_cards(_context())
    before = cards["price"]["score"]
    filled = apply_industry_percentiles(
        cards,
        {"status": "not_loaded", "reason": "peers_not_loaded"},
    )
    pe = next(item for item in filled["price"]["metrics"] if item["key"] == "pe_industry_percentile")
    roe = next(item for item in filled["company"]["metrics"] if item["key"] == "roe_industry_percentile")
    assert pe["display"] == PEERS_UNAVAILABLE_DISPLAY
    assert pe["missing"] is False
    assert pe["reason"] == "peers_not_loaded"
    assert roe["display"] == PEERS_UNAVAILABLE_DISPLAY
    assert roe["reason"] == "peers_not_loaded"
    assert filled["price"]["score"] == before

    sample = apply_industry_percentiles(cards, {"status": "sample_empty", "sample_count": 0})
    gross = next(item for item in sample["business"]["metrics"] if item["key"] == "gross_industry_percentile")
    assert gross["display"] == PEERS_UNAVAILABLE_DISPLAY
    assert gross["reason"] == "sample_empty"

    failed = apply_industry_percentiles(cards, {"status": "timeout", "reason": "peers_unavailable"})
    pe_fail = next(item for item in failed["price"]["metrics"] if item["key"] == "pe_industry_percentile")
    assert pe_fail["display"] == PEERS_UNAVAILABLE_DISPLAY
    assert pe_fail["reason"] == "peers_unavailable"


def test_financial_industry_marks_na_metrics() -> None:
    ctx = _context()
    ctx["industry"] = {"l1": "非银金融", "l2": "保险Ⅱ", "label": "非银金融 - 保险Ⅱ"}
    cards = build_cards(ctx)
    for key in ("grossprofit_margin", "ar_to_revenue"):
        item = next(metric for metric in cards["business"]["metrics"] if metric["key"] == key)
        assert item["not_applicable"] is True
        assert item["display"] == "不适用"
        assert item["missing"] is False
    for key in ("rd_exp_ratio", "sell_exp_ratio"):
        item = next(metric for metric in cards["company"]["metrics"] if metric["key"] == key)
        assert item["display"] == "不适用"
    for key in ("free_cashflow_trend", "ar_yoy_vs_rev", "inv_yoy_vs_rev"):
        item = next(metric for metric in cards["finance"]["metrics"] if metric["key"] == key)
        assert item["display"] == "不适用"


def test_loss_making_marks_valuation_na_and_keeps_growth() -> None:
    ctx = _context()
    ctx["snapshot"] = {**ctx["snapshot"], "pe_ttm": None, "dividend_yield": None}
    ctx["valuation"] = {**ctx["valuation"], "pe_ttm": None, "pe_percentile": None, "pb_percentile": None}
    ctx["income_rows"] = [
        {"end_date": "20250630", "revenue": 800.0, "n_income": -400.0, "rd_exp": 8.0, "sell_exp": 16.0},
    ]
    price = build_cards(ctx)["price"]
    pe = next(item for item in price["metrics"] if item["key"] == "pe_ttm")
    peg = next(item for item in price["metrics"] if item["key"] == "peg")
    growth = next(item for item in price["metrics"] if item["key"] == "eps_growth_2y")
    dy = next(item for item in price["metrics"] if item["key"] == "dividend_yield")
    assert pe["display"] == "无 PE"
    assert pe["not_applicable"] is True
    assert dy["display"] == "不适用（亏损）"
    assert peg["display"] in {"不适用（亏损）", "不适用（无 PE）"}
    assert peg["not_applicable"] is True
    assert growth["missing"] is False
    assert growth["value"] is not None


def test_interest_bearing_all_empty_is_undisclosed() -> None:
    ctx = _context()
    ctx["balance_rows"] = [
        {"end_date": "20250630", "accounts_receiv": 20.0, "inventories": 40.0, "total_assets": 2000.0,
         "st_borr": None, "lt_borr": None, "bond_payable": None, "st_bonds_payable": None,
         "cb_borr": None, "pledge_borr": None},
    ]
    item = next(
        metric for metric in build_cards(ctx)["finance"]["metrics"]
        if metric["key"] == "interest_bearing_ratio"
    )
    assert item["undisclosed"] is True
    assert item["display"] == "未披露"
    assert "未披露按 0" in (item["tooltip"] or "")
