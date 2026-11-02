"""二期：分行业核心指标切换 / 周期底部 / 前瞻 PE / EV-EBITDA / 金融 NA。"""

from __future__ import annotations

import pytest

from onepage.calculator import (
    cfo_positive_score,
    cfo_to_revenue_score,
    ev_ebitda_score,
    forward_pe_score,
    gross_margin_trend_score,
    rd_exp_ratio_score,
)
from onepage.cards import build_cards, score_from_cards
from onepage.profile import UNMAPPED_CLASS, build_profile
from onepage.test_cards import _context


def _keys(card: dict) -> list[str]:
    return [item["key"] for item in card.get("metrics") or []]


def _metric(card: dict, key: str) -> dict:
    return next(item for item in card["metrics"] if item["key"] == key)


def _with_profile(industry: dict, **overrides) -> dict:
    ctx = _context()
    ctx.update(overrides)
    ctx["industry"] = industry
    ctx["profile"] = build_profile(industry)
    return ctx


def test_unmapped_matches_live_default_scores() -> None:
    baseline = build_cards(_context())
    unmapped = build_cards(_with_profile({"l1": "综合", "l2": "综合Ⅱ"}))
    assert unmapped["business"]["score"] == baseline["business"]["score"]
    assert unmapped["company"]["score"] == baseline["company"]["score"]
    assert unmapped["finance"]["score"] == baseline["finance"]["score"]
    assert unmapped["price"]["score"] == baseline["price"]["score"]
    assert "contract_liab_to_rev" not in _keys(unmapped["business"])
    assert "forward_pe" not in _keys(unmapped["price"])
    assert "ev_ebitda" not in _keys(unmapped["price"])
    assert build_profile({"l1": "综合", "l2": "综合Ⅱ"})["industry_class"] == UNMAPPED_CLASS


def test_consumer_adds_contract_liab_and_sell_exp() -> None:
    ctx = _with_profile(
        {"l1": "食品饮料", "l2": "白酒Ⅱ"},
        balance_rows=[{
            "end_date": "20251231", "accounts_receiv": 20.0, "inventories": 40.0,
            "total_assets": 2000.0, "st_borr": 0, "contract_liab": 80.07,
        }],
        income_rows=[{
            "end_date": "20251231", "revenue": 100.0, "n_income": 50.0,
            "rd_exp": 1.0, "sell_exp": 8.0,
        }],
    )
    cards = build_cards(ctx)
    contract = _metric(cards["business"], "contract_liab_to_rev")
    sell = _metric(cards["business"], "sell_exp_ratio")
    dcf = _metric(cards["price"], "dcf")
    ps = _metric(cards["price"], "ps_ttm")
    assert contract["in_score"] is True
    assert contract["value"] == 80.07
    assert sell["in_score"] is True
    assert dcf["display"] == "暂不提供"
    assert dcf["not_applicable"] is True
    assert ps["key"] == "ps_ttm"
    assert "合同负债/营收" in build_profile({"l1": "食品饮料", "l2": "白酒Ⅱ"})["core_metrics"]


def test_growth_uses_revenue_rd_and_forward_pe() -> None:
    ctx = _with_profile(
        {"l1": "电子", "l2": "半导体"},
        snapshot={"price": 1364.60, "pe_ttm": 40.0, "pb": 6.0, "dividend_yield": 0.5, "circ_mv": 1},
        forecast={"records": [
            {"year": 2026, "eps_avg": 20.0, "n_institutions": 12},
            {"year": 2027, "eps_avg": 26.0, "n_institutions": 10},
            {"year": 2028, "eps_avg": 32.0, "n_institutions": 8},
        ]},
        valuation={"pe_percentile": 90.0, "pb_percentile": 40.0, "pe_ttm": 40.0, "pb": 6.0},
    )
    cards = build_cards(ctx)
    assert "tr_yoy" in _keys(cards["business"])
    assert "rd_exp_ratio" in _keys(cards["business"])
    assert "gross_trend" in _keys(cards["business"])
    assert _metric(cards["business"], "tr_yoy")["in_score"] is True
    assert _metric(cards["business"], "rd_exp_ratio")["in_score"] is True
    forward = _metric(cards["price"], "forward_pe")
    forward_y1 = _metric(cards["price"], "forward_pe_y1")
    forward_y2 = _metric(cards["price"], "forward_pe_y2")
    assert forward["value"] == pytest.approx(1364.60 / 32.0)
    assert forward["year"] == 2028
    assert "2028" in (forward["label"] or "")
    assert forward["in_score"] is True
    assert forward_y1["value"] == pytest.approx(68.23)
    assert forward_y1["year"] == 2026
    assert "2026" in (forward_y1["label"] or "")
    assert forward_y1["in_score"] is False
    assert forward_y2["value"] == pytest.approx(1364.60 / 26.0)
    assert forward_y2["year"] == 2027
    assert "2027" in (forward_y2["label"] or "")
    assert forward_y2["in_score"] is False
    series = forward.get("forecast_forward_pe") or []
    assert len(series) == 3
    assert series[0]["forward_pe"] == pytest.approx(68.23)
    assert series[1]["forward_pe"] == pytest.approx(1364.60 / 26.0)
    assert series[2]["forward_pe"] == pytest.approx(1364.60 / 32.0)
    assert "成长型禁用静态 PE" in (_metric(cards["price"], "pe_percentile")["tooltip"] or "")
    high_pe = build_cards(_context())["price"]["score"]
    # 90% PE 分位不再进成长主分，分数应高于默认路径
    assert cards["price"]["score"] != high_pe


def test_growth_forward_pe_uses_three_consensus_years() -> None:
    ctx = _with_profile(
        {"l1": "电子", "l2": "半导体"},
        snapshot={"price": 988.10, "pe_ttm": 40.0, "pb": 6.0, "dividend_yield": 0.5, "circ_mv": 1},
        forecast={"records": [
            {"year": 2026, "eps_avg": 27.65, "n_institutions": 29},
            {"year": 2027, "eps_avg": 49.17, "n_institutions": 20},
            {"year": 2028, "eps_avg": 69.89, "n_institutions": 10},
        ]},
        valuation={"pe_percentile": 90.0, "pb_percentile": 40.0, "pe_ttm": 40.0, "pb": 6.0},
    )
    cards = build_cards(ctx)
    primary = _metric(cards["price"], "forward_pe")
    y1 = _metric(cards["price"], "forward_pe_y1")
    y2 = _metric(cards["price"], "forward_pe_y2")
    assert primary["value"] == pytest.approx(988.10 / 69.89)
    assert y1["value"] == pytest.approx(988.10 / 27.65)
    assert y2["value"] == pytest.approx(988.10 / 49.17)
    assert primary["label"] == "2028 前瞻 PE"
    assert y1["label"] == "2026 前瞻 PE"
    assert y2["label"] == "2027 前瞻 PE"
    assert primary["in_score"] is True
    assert y1["in_score"] is False
    assert y2["in_score"] is False
    series = primary.get("forecast_forward_pe") or []
    assert [row["year"] for row in series] == [2026, 2027, 2028]
    assert series[2]["forward_pe"] == pytest.approx(988.10 / 69.89)


def test_growth_forward_pe_degrades_when_third_year_missing() -> None:
    ctx = _with_profile(
        {"l1": "电子", "l2": "半导体"},
        snapshot={"price": 988.10, "pe_ttm": 40.0, "pb": 6.0, "dividend_yield": 0.5, "circ_mv": 1},
        forecast={"records": [
            {"year": 2026, "eps_avg": 27.65, "n_institutions": 29},
            {"year": 2027, "eps_avg": 49.17, "n_institutions": 20},
        ]},
        valuation={"pe_percentile": 90.0, "pb_percentile": 40.0, "pe_ttm": 40.0, "pb": 6.0},
    )
    cards = build_cards(ctx)
    primary = _metric(cards["price"], "forward_pe")
    y1 = _metric(cards["price"], "forward_pe_y1")
    assert primary["value"] == pytest.approx(988.10 / 49.17)
    assert primary["year"] == 2027
    assert primary["label"] == "2027 前瞻 PE"
    assert y1["value"] == pytest.approx(988.10 / 27.65)
    assert y1["year"] == 2026
    assert "forward_pe_y2" not in _keys(cards["price"])


def test_growth_forward_pe_low_coverage_on_primary_year() -> None:
    ctx = _with_profile(
        {"l1": "电子", "l2": "半导体"},
        snapshot={"price": 988.10, "pe_ttm": 40.0, "pb": 6.0, "dividend_yield": 0.5, "circ_mv": 1},
        forecast={"records": [
            {"year": 2026, "eps_avg": 27.65, "n_institutions": 29},
            {"year": 2027, "eps_avg": 49.17, "n_institutions": 20},
            {"year": 2028, "eps_avg": 69.89, "n_institutions": 1},
        ]},
        valuation={"pe_percentile": 90.0, "pb_percentile": 40.0, "pe_ttm": 40.0, "pb": 6.0},
    )
    cards = build_cards(ctx)
    primary = _metric(cards["price"], "forward_pe")
    assert primary["year"] == 2028
    assert primary["low_coverage"] is True
    assert "机构数<3 已降权" in (primary["tooltip"] or "")


def test_growth_forward_pe_falls_back_to_static_when_no_eps() -> None:
    ctx = _with_profile(
        {"l1": "电子", "l2": "半导体"},
        forecast={"records": []},
    )
    cards = build_cards(ctx)
    forward = _metric(cards["price"], "forward_pe")
    assert forward["display"] == "回退静态 PE"
    assert "回退静态 PE" in (forward["tooltip"] or "")
    assert "forward_pe_y1" not in _keys(cards["price"])
    assert "forward_pe_y2" not in _keys(cards["price"])
    assert "forward_pe_next" not in _keys(cards["price"])


def test_growth_roe_relax_does_not_penalize() -> None:
    ctx = _with_profile(
        {"l1": "电子", "l2": "半导体"},
        indicator_rows=[
            {"end_date": "20231231", "roe_dt": 9.0, "roe": 9.0, "grossprofit_margin": 40.0,
             "netprofit_margin": 10.0, "netprofit_yoy": 25.0, "tr_yoy": 25.0},
            {"end_date": "20241231", "roe_dt": 8.5, "roe": 8.5, "grossprofit_margin": 41.0,
             "netprofit_margin": 11.0, "netprofit_yoy": 22.0, "tr_yoy": 24.0},
            {"end_date": "20251231", "roe_dt": 8.0, "roe": 8.0, "grossprofit_margin": 42.0,
             "netprofit_margin": 12.0, "netprofit_yoy": 21.0, "tr_yoy": 22.0},
        ],
        income_rows=[{
            "end_date": "20251231", "revenue": 800.0, "n_income": 80.0, "rd_exp": 48.0, "sell_exp": 16.0,
        }],
    )
    cards = build_cards(ctx)
    assert cards["company"]["score"] >= 70
    assert "ROE 三年均值偏低" not in cards["company"]["risks"]


def test_consumer_roe_redline_deducts() -> None:
    ctx = _with_profile(
        {"l1": "食品饮料", "l2": "白酒Ⅱ"},
        indicator_rows=[
            {"end_date": "20231231", "roe_dt": 12.0, "roe": 12.0, "grossprofit_margin": 80.0,
             "netprofit_margin": 40.0, "netprofit_yoy": 8.0, "tr_yoy": 8.0},
            {"end_date": "20241231", "roe_dt": 11.0, "roe": 11.0, "grossprofit_margin": 80.0,
             "netprofit_margin": 40.0, "netprofit_yoy": 7.0, "tr_yoy": 7.0},
            {"end_date": "20251231", "roe_dt": 10.0, "roe": 10.0, "grossprofit_margin": 80.0,
             "netprofit_margin": 40.0, "netprofit_yoy": 6.0, "tr_yoy": 6.0},
        ],
    )
    cards = build_cards(ctx)
    unmapped = build_cards({**ctx, "industry": {"l1": "综合", "l2": "综合Ⅱ"},
                            "profile": build_profile({"l1": "综合", "l2": "综合Ⅱ"})})
    assert any("消费红线" in item for item in cards["company"]["risks"])
    assert cards["company"]["score"] < unmapped["company"]["score"]


def test_cyclical_bottom_replaces_cfo_ni_and_requires_cfo() -> None:
    ctx = _with_profile(
        {"l1": "煤炭", "l2": "煤炭开采"},
        income_rows=[{
            "end_date": "20250630", "revenue": 800.0, "n_income": -40.0,
            "rd_exp": 2.0, "sell_exp": 10.0, "ebitda": 120.0, "int_exp": 15.0,
        }],
        cashflow_rows=[
            {"end_date": "20231231", "n_cashflow_act": 80.0, "free_cashflow": 20.0},
            {"end_date": "20241231", "n_cashflow_act": 90.0, "free_cashflow": 25.0},
            {"end_date": "20250630", "n_cashflow_act": 100.0, "free_cashflow": 30.0},
        ],
        snapshot={"price": 40.0, "pe_ttm": None, "pb": 1.2, "dividend_yield": 5.0,
                  "total_mv": 100.0, "circ_mv": 80.0},
        valuation={"pe_percentile": None, "pb_percentile": 30.0, "pb": 1.2},
        balance_rows=[{
            "end_date": "20250630", "accounts_receiv": 20.0, "inventories": 40.0,
            "total_assets": 2000.0, "st_borr": 50.0, "money_cap": 10.0,
        }],
    )
    cards = build_cards(ctx)
    assert _metric(cards["finance"], "cfo_to_ni")["display"] == "不适用（亏损）"
    assert _metric(cards["finance"], "cfo_to_rev")["in_score"] is True
    coverage = _metric(cards["finance"], "ebitda_interest_coverage")
    assert coverage["in_score"] is True
    assert coverage["value"] == 8.0
    assert _metric(cards["business"], "cfo_positive")["display"] == "持续为正"
    ev = _metric(cards["price"], "ev_ebitda")
    # EV = 100万*10000 + 50 - 10 = 1_000_040；EBITDA=120 → ~8333，量纲锁 *10000
    assert ev["value"] is not None
    assert ev["value"] > 1000
    assert ev.get("ebitda") == 120.0
    assert ev.get("ev") == pytest.approx(1_000_040.0)


def test_sparse_ebitda_and_capex_use_latest_disclosed_period() -> None:
    """季报常缺 ebitda/折旧：回退到最近有披露期，不编数。"""
    ctx = _with_profile(
        {"l1": "煤炭", "l2": "煤炭开采"},
        income_rows=[
            {"end_date": "20251231", "revenue": 800.0, "n_income": 80.0,
             "rd_exp": 2.0, "sell_exp": 10.0, "ebitda": 120.0, "int_exp": 15.0},
            {"end_date": "20260331", "revenue": 180.0, "n_income": 20.0,
             "rd_exp": 0.5, "sell_exp": 2.0, "ebitda": None, "int_exp": None},
        ],
        cashflow_rows=[
            {"end_date": "20251231", "n_cashflow_act": 90.0, "free_cashflow": 25.0,
             "c_pay_acq_const_fiolta": 50.0, "depr_fa_coga_dpba": 25.0},
            {"end_date": "20260331", "n_cashflow_act": 20.0, "free_cashflow": 5.0,
             "c_pay_acq_const_fiolta": 10.0, "depr_fa_coga_dpba": None},
        ],
        snapshot={"price": 40.0, "pe_ttm": 10.0, "pb": 1.2, "dividend_yield": 5.0,
                  "total_mv": 100.0, "circ_mv": 80.0},
        valuation={"pe_percentile": 30.0, "pb_percentile": 30.0, "pb": 1.2},
        balance_rows=[{
            "end_date": "20260331", "accounts_receiv": 20.0, "inventories": 40.0,
            "total_assets": 2000.0, "st_borr": 50.0, "money_cap": 10.0,
        }],
    )
    cards = build_cards(ctx)
    ev = _metric(cards["price"], "ev_ebitda")
    assert ev["value"] is not None
    assert ev.get("ebitda") == 120.0
    manufacturing = build_cards(_with_profile(
        {"l1": "机械设备", "l2": "工程机械"},
        cashflow_rows=ctx["cashflow_rows"],
    ))
    capex = _metric(manufacturing["business"], "capex_to_depr")
    assert capex["value"] == 2.0
    assert capex["period"] == "2025-12-31"


def test_cyclical_skips_ebitda_coverage_when_int_exp_missing() -> None:
    ctx = _with_profile(
        {"l1": "煤炭", "l2": "煤炭开采"},
        income_rows=[{
            "end_date": "20250630", "revenue": 800.0, "n_income": -40.0,
            "rd_exp": 2.0, "sell_exp": 10.0, "ebitda": 120.0, "int_exp": None,
        }],
    )
    cards = build_cards(ctx)
    item = _metric(cards["finance"], "ebitda_interest_coverage")
    assert item["missing"] is True
    assert item["in_score"] is False
    assert item["display"] == "数据缺失"


def test_cyclical_skips_ebitda_coverage_when_null() -> None:
    ctx = _with_profile(
        {"l1": "煤炭", "l2": "煤炭开采"},
        income_rows=[{
            "end_date": "20250630", "revenue": 800.0, "n_income": -40.0,
            "rd_exp": 2.0, "sell_exp": 10.0, "ebitda": None, "int_exp": 15.0,
        }],
    )
    cards = build_cards(ctx)
    item = _metric(cards["finance"], "ebitda_interest_coverage")
    assert item["missing"] is True
    assert item["in_score"] is False
    assert item["value"] is None


def test_finance_marks_cfo_ni_and_bank_unavailable() -> None:
    ctx = _with_profile({"l1": "银行", "l2": "银行Ⅱ"})
    cards = build_cards(ctx)
    assert _metric(cards["finance"], "cfo_to_ni")["display"] == "不适用"
    for key in ("nim", "npl_ratio", "provision_coverage", "cet1"):
        item = _metric(cards["business"], key)
        assert item["display"] == "暂不可用"
        assert item["value"] is None
        assert item["not_applicable"] is True
    assert _metric(cards["price"], "peg")["display"] == "不适用"
    assert "ev_ebitda" not in _keys(cards["price"])


def test_bank_four_piece_uses_disclosed_indicator_rows() -> None:
    ctx = _with_profile(
        {"l1": "银行", "l2": "银行Ⅱ"},
        bank_rows=[{
            "end_date": "2026-06-30",
            "nim": 1.90,
            "npl_ratio": 0.95,
            "provision_coverage": 380.0,
            "cet1": 13.5,
            "source": "eastmoney/ZYZBAjaxNew",
        }, {
            "end_date": "2026-09-30",
            "nim": 1.82,
            "npl_ratio": 0.94,
            "provision_coverage": 389.39,
            "cet1": 14.39,
            "source": "eastmoney/ZYZBAjaxNew",
        }],
    )
    cards = build_cards(ctx)
    nim = _metric(cards["business"], "nim")
    assert nim["value"] == 1.82
    assert nim["not_applicable"] is False
    assert nim["period"] == "2026-09-30"
    assert _metric(cards["business"], "npl_ratio")["value"] == 0.94
    assert _metric(cards["business"], "provision_coverage")["value"] == 389.39
    assert _metric(cards["business"], "cet1")["value"] == 14.39
    insurer = build_cards(_with_profile(
        {"l1": "非银金融", "l2": "保险Ⅱ"},
        bank_rows=ctx["bank_rows"],
    ))
    assert "cet1" not in _keys(insurer["business"])
    assert _metric(insurer["business"], "nim")["display"] == "暂不可用"


def test_utility_and_manufacturing_add_capex_to_depr() -> None:
    cash = [
        {"end_date": "20241231", "n_cashflow_act": 80.0, "free_cashflow": 20.0,
         "c_pay_acq_const_fiolta": 40.0, "depr_fa_coga_dpba": 20.0},
        {"end_date": "20250630", "n_cashflow_act": 90.0, "free_cashflow": 25.0,
         "c_pay_acq_const_fiolta": 50.0, "depr_fa_coga_dpba": 25.0},
    ]
    utility = build_cards(_with_profile(
        {"l1": "公用事业", "l2": "电力"},
        cashflow_rows=cash,
    ))
    manufacturing = build_cards(_with_profile(
        {"l1": "机械设备", "l2": "工程机械"},
        cashflow_rows=cash,
    ))
    for cards in (utility, manufacturing):
        item = _metric(cards["business"], "capex_to_depr")
        assert item["in_score"] is True
        assert item["value"] == 2.0


def test_score_helpers_match_locked_formulas() -> None:
    assert forward_pe_score(68.23) == 20.0
    assert forward_pe_score(18.0) == 100.0
    assert ev_ebitda_score(10.0) == 80.0
    assert cfo_positive_score(1.0) == 100.0
    assert cfo_positive_score(-1.0) == 20.0
    assert cfo_to_revenue_score(12.0) == 80.0
    assert rd_exp_ratio_score(6.0) == 85.0
    assert gross_margin_trend_score([40.0, 42.0]) == 100.0


def test_six_control_profiles_switch_expected_metrics() -> None:
    samples = {
        "600519": {"l1": "食品饮料", "l2": "白酒Ⅱ", "need": ("contract_liab_to_rev", "sell_exp_ratio", "dcf")},
        "002371": {"l1": "电子", "l2": "半导体", "need": ("tr_yoy", "rd_exp_ratio", "forward_pe")},
        "601088": {"l1": "煤炭", "l2": "煤炭开采", "need": ("cfo_positive", "ev_ebitda")},
        "600036": {"l1": "银行", "l2": "银行Ⅱ", "need": ("nim", "npl_ratio")},
        "000157": {"l1": "机械设备", "l2": "工程机械", "need": ("capex_to_depr",)},
    }
    for payload in samples.values():
        cards = build_cards(_with_profile({"l1": payload["l1"], "l2": payload["l2"]}))
        keys = _keys(cards["business"]) + _keys(cards["finance"]) + _keys(cards["price"])
        for item in payload["need"]:
            assert item in keys


def test_mapped_profile_changes_total_vs_unmapped() -> None:
    base = score_from_cards(build_cards(_context()))
    growth = score_from_cards(
        build_cards(_with_profile({"l1": "电子", "l2": "半导体"})),
        profile=build_profile({"l1": "电子", "l2": "半导体"}),
    )
    assert growth["weights"]["company"] == 30.0
    assert growth["total"] != base["total"]
