"""三期：分行业催化剂词典 + 评级约束配置化（默认 off）。"""

from __future__ import annotations

from onepage.cards import build_cards, score_from_cards
from onepage.profile import (
    apply_rating_guards,
    build_profile,
    catalyst_keywords_for,
    detect_reversal_signals,
    industry_catalyst_bonus,
    load_profile_rules,
    preview_rating_guard_impact,
)
from onepage.test_cards import _context
from onepage.test_profile_metrics import _metric, _with_profile


def _announcements(*titles: str) -> dict:
    return {"records": [{"title": title, "date": "2026-08-01"} for title in titles]}


def test_catalyst_keywords_cover_six_classes() -> None:
    expected = {
        "周期型": ("涨价", "限产", "去产能", "长协价", "减产"),
        "公用事业型": ("电价", "煤价联动", "来水", "消纳"),
        "制造型": ("中标", "订单", "出口", "排产"),
        "成长型": ("订单", "扩产", "研发里程碑", "客户导入"),
        "金融型": ("不良率", "拨备", "息差", "分红"),
        "消费型": ("提价", "新品", "渠道", "动销"),
    }
    for klass, words in expected.items():
        assert catalyst_keywords_for(klass) == words
    assert catalyst_keywords_for("未分类") == ()
    assert catalyst_keywords_for(None) == ()
    flags = load_profile_rules().get("flags") or {}
    assert flags.get("cycle_clearance_cap") is False
    assert flags.get("defense_redline") is False


def test_industry_catalyst_hit_adds_two() -> None:
    announcements = _announcements("关于动力煤长协价与涨价的说明")
    baseline = build_cards({**_context(), "announcements": announcements})
    cyclical = build_cards(_with_profile(
        {"l1": "煤炭", "l2": "煤炭开采"},
        announcements=announcements,
    ))
    item = _metric(cyclical["catalyst"], "industry_catalyst_tags")
    assert item["display"] == "行业催化剂：涨价/长协价"
    assert item["in_score"] is True
    assert item["bonus"] == 4.0
    assert cyclical["catalyst"]["score"] == baseline["catalyst"]["score"] + 4.0


def test_industry_catalyst_bonus_caps_at_six() -> None:
    announcements = _announcements(
        "涨价限产去产能长协价减产事项公告",
    )
    cards = build_cards(_with_profile(
        {"l1": "煤炭", "l2": "煤炭开采"},
        announcements=announcements,
    ))
    item = _metric(cards["catalyst"], "industry_catalyst_tags")
    assert item["bonus"] == 6.0
    assert industry_catalyst_bonus(5) == 6.0
    assert industry_catalyst_bonus(3) == 6.0
    assert industry_catalyst_bonus(2) == 4.0
    keywords = [tag["keyword"] for tag in item["tags"]]
    assert set(keywords) == {"涨价", "限产", "去产能", "长协价", "减产"}


def test_industry_catalyst_no_hit_does_not_deduct() -> None:
    announcements = _announcements("日常关联交易公告")
    baseline = build_cards({**_context(), "announcements": announcements})
    consumer = build_cards(_with_profile(
        {"l1": "食品饮料", "l2": "白酒Ⅱ"},
        announcements=announcements,
    ))
    item = _metric(consumer["catalyst"], "industry_catalyst_tags")
    assert item["display"] == "无行业催化标签"
    assert item["in_score"] is False
    assert item["bonus"] == 0.0
    assert item["tags"] == []
    assert consumer["catalyst"]["score"] == baseline["catalyst"]["score"]


def test_manufacturing_bid_hits_industry_tag() -> None:
    announcements = _announcements("关于中标重大项目的公告")
    cards = build_cards(_with_profile(
        {"l1": "机械设备", "l2": "工程机械"},
        announcements=announcements,
    ))
    item = _metric(cards["catalyst"], "industry_catalyst_tags")
    assert item["display"] == "行业催化剂：中标"
    assert item["bonus"] == 2.0
    generic = _metric(cards["catalyst"], "announcement_tags")
    assert "中标" in (generic["display"] or "")


def test_rating_guards_default_off_leave_live_scores() -> None:
    score = {
        "total": 82.0,
        "rating": "优秀",
        "breakdown": {"business": 80, "company": 80, "finance": 50, "price": 50, "catalyst": 80},
    }
    profile = {"cycle": "出清期", "style": "防御型"}
    cards = {"finance": {"score": 50.0}, "price": {"score": 50.0}}
    result = apply_rating_guards(score, profile, cards)
    assert result["total"] == 82.0
    assert result["rating"] == "优秀"
    assert "rating_guard" not in result


def test_clearance_cap_applies_without_reversal() -> None:
    score = {
        "total": 72.0,
        "rating": "良好",
        "breakdown": {"business": 70, "company": 70, "finance": 80, "price": 80, "catalyst": 60},
    }
    result = apply_rating_guards(
        score,
        {"cycle": "出清期", "style": "防御型"},
        flags={"cycle_clearance_cap": True, "defense_redline": False},
        signals={"exempt": False, "reasons": []},
    )
    assert result["total"] == 59.0
    assert result["rating"] == "中性"
    assert result["rating_guard"]["applied"] == ["cycle_clearance_cap"]


def test_clearance_cap_also_treats_default_cyclical_recession() -> None:
    """周期型默认 cycle=衰退期，配置列入 clearance_cycles 时同样封顶。"""
    result = apply_rating_guards(
        {"total": 68.0, "rating": "良好", "breakdown": {}},
        {"cycle": "衰退期", "style": "防御型"},
        flags={"cycle_clearance_cap": True},
        signals={"exempt": False},
    )
    assert result["total"] == 59.0
    assert result["rating"] == "中性"


def test_clearance_reversal_tr_yoy_exempts() -> None:
    result = apply_rating_guards(
        {"total": 72.0, "rating": "良好", "breakdown": {}},
        {"cycle": "出清期"},
        flags={"cycle_clearance_cap": True},
        signals=detect_reversal_signals(tr_yoy=1.2, n_cashflow_act=-10.0, gross_qoq_up=False),
    )
    assert result["total"] == 72.0
    assert result["rating"] == "良好"


def test_clearance_reversal_cfo_exempts() -> None:
    result = apply_rating_guards(
        {"total": 72.0, "rating": "良好", "breakdown": {}},
        {"cycle": "出清期"},
        flags={"cycle_clearance_cap": True},
        signals=detect_reversal_signals(tr_yoy=-3.0, n_cashflow_act=8.0, gross_qoq_up=False),
    )
    assert result["total"] == 72.0
    assert result["rating"] == "良好"


def test_clearance_reversal_gross_qoq_exempts() -> None:
    signals = detect_reversal_signals(
        indicator_rows=[
            {"end_date": "20250331", "grossprofit_margin": 18.0, "tr_yoy": -5.0},
            {"end_date": "20250630", "grossprofit_margin": 21.0, "tr_yoy": -2.0},
        ],
        cashflow_rows=[{"end_date": "20250630", "n_cashflow_act": -1.0}],
    )
    assert signals["gross_qoq_up"] is True
    assert signals["exempt"] is True
    result = apply_rating_guards(
        {"total": 72.0, "rating": "良好", "breakdown": {}},
        {"cycle": "出清期"},
        flags={"cycle_clearance_cap": True},
        signals=signals,
    )
    assert result["total"] == 72.0
    assert result["rating"] == "良好"


def test_defense_redline_downgrades_excellent() -> None:
    result = apply_rating_guards(
        {
            "total": 82.0,
            "rating": "优秀",
            "breakdown": {"finance": 50.0, "price": 80.0},
        },
        {"style": "防御型", "cycle": "成熟期"},
        flags={"defense_redline": True, "cycle_clearance_cap": False},
    )
    assert result["total"] == 82.0
    assert result["rating"] == "良好"
    assert result["rating_guard"]["applied"] == ["defense_redline"]


def test_defense_redline_skips_when_both_dimensions_ok() -> None:
    result = apply_rating_guards(
        {
            "total": 82.0,
            "rating": "优秀",
            "breakdown": {"finance": 70.0, "price": 65.0},
        },
        {"style": "防御型"},
        flags={"defense_redline": True},
    )
    assert result["rating"] == "优秀"
    assert "rating_guard" not in result


def test_score_from_cards_flags_override_does_not_touch_default() -> None:
    cards = build_cards(_with_profile({"l1": "煤炭", "l2": "煤炭开采"}))
    profile = build_profile({"l1": "煤炭", "l2": "煤炭开采"})
    live = score_from_cards(cards, profile=profile)
    guarded = score_from_cards(
        cards,
        profile=profile,
        flags={"cycle_clearance_cap": True, "defense_redline": True},
        indicator_rows=_context()["indicator_rows"],
        cashflow_rows=_context()["cashflow_rows"],
    )
    # 默认样本 tr_yoy/CFO/毛利均为正，出清封顶应豁免；防御红线看财务/价格
    assert live["rating"] == score_from_cards(cards, profile=profile)["rating"]
    assert live.get("rating_guard") is None
    if guarded.get("rating") != live["rating"]:
        assert "defense_redline" in (guarded.get("rating_guard") or {}).get("applied", [])


def test_preview_rating_guard_impact_lists_only_changes() -> None:
    cyclical = {
        "code": "601088",
        "name": "中国神华",
        "industry": {"l1": "煤炭", "l2": "煤炭开采", "label": "煤炭 - 煤炭开采"},
        "snapshot": {"price": 40.0, "pe_ttm": 12.0, "pb": 1.5, "dividend_yield": 5.0, "circ_mv": 1},
        "fundamental": {
            "latest": {"end_date": "20250630", "roe": 12.0, "grossprofit_margin": 20.0, "tr_yoy": -8.0},
            "history": [
                {"end_date": "20241231", "roe": 14.0, "grossprofit_margin": 28.0, "tr_yoy": -4.0},
                {"end_date": "20250630", "roe": 12.0, "grossprofit_margin": 20.0, "tr_yoy": -8.0},
            ],
        },
        "statements": {
            "income": [{"end_date": "20250630", "revenue": 100.0, "n_income": 10.0}],
            "cashflow": [{"end_date": "20250630", "n_cashflow_act": -2.0}],
            "balancesheet": [{"end_date": "20250630", "total_assets": 200.0}],
        },
        "valuation": {"pe_percentile": 30.0, "pb_percentile": 30.0},
        "risk": {"goodwill": {"to_net_assets_percent": 0.1}, "pledge": {"pledge_ratio": 0.0},
                 "risk_penalty": {"items": {}}},
        "events": {"dividend": {"count": 0, "items": []}, "share_float": {"count": 0, "items": []},
                   "repurchase": {"count": 0, "items": []}},
        "score": {"total": 70.0, "rating": "良好",
                  "breakdown": {"business": 70, "company": 70, "finance": 70, "price": 70, "catalyst": 70}},
        "cards": {},
    }
    consumer = {
        "code": "600519",
        "name": "贵州茅台",
        "industry": {"l1": "食品饮料", "l2": "白酒Ⅱ", "label": "食品饮料 - 白酒Ⅱ"},
        "snapshot": {"price": 1400.0, "pe_ttm": 20.0, "pb": 6.0, "dividend_yield": 4.0, "circ_mv": 1},
        "fundamental": {
            "latest": {"end_date": "20250630", "roe": 28.0, "grossprofit_margin": 91.0, "tr_yoy": 9.0},
            "history": [{"end_date": "20250630", "roe": 28.0, "grossprofit_margin": 91.0, "tr_yoy": 9.0}],
        },
        "valuation": {"pe_percentile": 40.0, "pb_percentile": 40.0},
        "risk": {"goodwill": {"to_net_assets_percent": 0.1}, "pledge": {"pledge_ratio": 0.0},
                 "risk_penalty": {"items": {}}},
        "events": {"dividend": {"count": 1, "items": []}, "share_float": {"count": 0, "items": []},
                   "repurchase": {"count": 0, "items": []}},
        "score": {"total": 80.0, "rating": "优秀",
                  "breakdown": {"business": 80, "company": 80, "finance": 80, "price": 80, "catalyst": 80}},
        "cards": {},
    }
    rows = preview_rating_guard_impact(
        [cyclical, consumer],
        flags={"cycle_clearance_cap": True, "defense_redline": True},
    )
    codes = {row["code"] for row in rows}
    assert "601088" in codes
    shenhua = next(row for row in rows if row["code"] == "601088")
    assert shenhua["rating_to"] in {"中性", "良好", "警惕"}
    assert shenhua["rating_from"] != shenhua["rating_to"] or shenhua["total_to"] != shenhua["total_from"]
