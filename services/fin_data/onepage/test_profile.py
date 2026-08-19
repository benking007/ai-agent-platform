"""OnePage profile：申万映射 / 风格权重 / 旧缓存补算。"""

from __future__ import annotations

import asyncio

from onepage.calculator import SCORE_WEIGHTS, calculate_score
from onepage.cards import build_cards, build_rule_conclusion, ensure_v2_aggregate, score_from_cards
from onepage.profile import (
    DEFAULT_STYLE,
    UNMAPPED_CLASS,
    build_profile,
    classify_industry,
    current_revision,
    profile_revision_changed,
    weights_for_style,
)
from onepage.test_cards import _context
import onepage.routes as routes_module


def test_sw_l2_maps_to_six_classes() -> None:
    assert classify_industry({"l1": "食品饮料", "l2": "白酒Ⅱ"}) == "消费型"
    assert classify_industry({"l1": "电子", "l2": "半导体"}) == "成长型"
    assert classify_industry({"l1": "煤炭", "l2": "煤炭开采"}) == "周期型"
    assert classify_industry({"l1": "银行", "l2": "银行Ⅱ"}) == "金融型"
    assert classify_industry({"l1": "非银金融", "l2": "保险Ⅱ"}) == "金融型"
    assert classify_industry({"l1": "公用事业", "l2": "电力"}) == "公用事业型"
    assert classify_industry({"l1": "公用事业", "l2": "水务"}) == "公用事业型"
    assert classify_industry({"l1": "机械设备", "l2": "工程机械"}) == "制造型"
    assert classify_industry({"l1": "汽车", "l2": "乘用车"}) == "制造型"


def test_unmapped_industry_stays_balanced() -> None:
    assert classify_industry({"l1": "综合", "l2": "综合Ⅱ"}) is None
    profile = build_profile({"l1": "综合", "l2": "综合Ⅱ"})
    assert profile["industry_class"] == UNMAPPED_CLASS
    assert profile["cycle"] == "unknown"
    assert profile["cycle_source"] == "unknown"
    assert profile["style"] == DEFAULT_STYLE
    assert weights_for_style(profile["style"]) == SCORE_WEIGHTS


def test_class_plus_default_cycle_selects_style() -> None:
    moutai = build_profile({"l1": "食品饮料", "l2": "白酒Ⅱ"})
    assert moutai["industry_class"] == "消费型"
    assert moutai["cycle"] == "成熟期"
    assert moutai["cycle_source"] == "rules"
    assert moutai["style"] == "平衡型"
    assert "平衡型" in moutai["style_reason"]
    assert "合同负债/营收" in moutai["core_metrics"]

    huachuang = build_profile({"l1": "电子", "l2": "半导体"})
    assert huachuang["industry_class"] == "成长型"
    assert huachuang["cycle"] == "成长期"
    assert huachuang["style"] == "进攻型"

    shenhua = build_profile({"l1": "煤炭", "l2": "煤炭开采"})
    assert shenhua["industry_class"] == "周期型"
    assert shenhua["cycle"] == "衰退期"
    assert shenhua["style"] == "防御型"

    zoomlion = build_profile({"l1": "机械设备", "l2": "工程机械"})
    assert zoomlion["industry_class"] == "制造型"
    assert zoomlion["style"] == "平衡型"


def test_style_weights_presets() -> None:
    assert weights_for_style("进攻型") == {
        "business": 25.0, "company": 30.0, "finance": 15.0, "price": 15.0, "catalyst": 15.0,
    }
    assert weights_for_style("平衡型") == SCORE_WEIGHTS
    assert weights_for_style("防御型") == {
        "business": 15.0, "company": 15.0, "finance": 30.0, "price": 30.0, "catalyst": 10.0,
    }


def test_score_from_cards_switches_weights_by_profile() -> None:
    cards = {
        "business": {"score": 30.0, "coverage": 1.0},
        "company": {"score": 86.67, "coverage": 1.0},
        "finance": {"score": 74.0, "coverage": 1.0},
        "price": {"score": 20.0, "coverage": 1.0},
        "catalyst": {"score": 100.0, "coverage": 1.0},
    }
    balanced = score_from_cards(cards)
    attack = score_from_cards(cards, profile={"style": "进攻型"})
    assert balanced["weights"] == SCORE_WEIGHTS
    assert attack["weights"]["company"] == 30.0
    assert attack["weights"]["catalyst"] == 15.0
    assert attack["total"] != balanced["total"]


def test_rule_conclusion_gets_profile_prefix() -> None:
    cards = build_cards(_context())
    profile = build_profile({"l1": "食品饮料", "l2": "白酒Ⅱ"})
    text = build_rule_conclusion(
        name="贵州茅台",
        industry_label="食品饮料 - 白酒Ⅱ",
        cards=cards,
        rating="优秀",
        pe_percentile=35,
        profile=profile,
    )
    assert text.startswith("消费型·成熟期·平衡型")
    assert "综合评级：优秀" in text
    assert len(text.replace("\n\n", "")) <= 200


def test_old_cache_without_profile_is_backfilled_in_memory() -> None:
    legacy = {
        "code": "600519",
        "name": "贵州茅台",
        "as_of": "2026-08-18",
        "schema_version": "2.0",
        "industry": {"l1": "食品饮料", "l2": "白酒Ⅱ", "label": "食品饮料 - 白酒Ⅱ"},
        "snapshot": {"price": 1297.99, "pe_ttm": 19.85, "pb": 6.4, "dividend_yield": 4.0},
        "fundamental": {
            "latest": {"end_date": "20260630", "roe": 15.0, "grossprofit_margin": 91.0},
            "history": [{"end_date": "20260630", "roe": 15.0, "grossprofit_margin": 91.0}],
        },
        "valuation": {"pe_percentile": 40.0, "pb_percentile": 45.0},
        "risk": {"goodwill": {"to_net_assets_percent": 0.1}, "pledge": {"pledge_ratio": 0.0},
                 "risk_penalty": {"items": {}}},
        "events": {"dividend": {"count": 1, "items": []}, "share_float": {"count": 0, "items": []},
                   "repurchase": {"count": 0, "items": []}},
        "score": {
            "total": 89.36,
            "rating": "优秀",
            "breakdown": {"business": 90, "company": 100, "finance": 80, "price": 80, "catalyst": 100},
        },
        "cards": {"business": {}, "company": {}, "finance": {}, "price": {}, "catalyst": {}},
    }
    upgraded = ensure_v2_aggregate(legacy)
    assert upgraded["profile"]["industry_class"] == "消费型"
    assert upgraded["profile"]["style"] == "平衡型"
    assert upgraded["rule_conclusion"].startswith("消费型")
    assert "profile" not in legacy


def test_profile_revision_changed_ignores_missing_profile(monkeypatch) -> None:
    assert profile_revision_changed(None) is False
    assert profile_revision_changed({}) is False
    monkeypatch.setenv("ONEPAGE_PROFILE_REVISION", "2")
    assert current_revision() == "2"
    assert profile_revision_changed({"revision": "1"}) is True
    assert profile_revision_changed(None) is False


def test_old_cache_hit_does_not_force_expire(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(routes_module.page_cache, "CACHE_DIR", tmp_path)
    scheduled: list[str] = []
    monkeypatch.setattr(routes_module, "_schedule_stale_rebuild", scheduled.append)
    routes_module.page_cache.save(
        "600519",
        aggregate={
            "code": "600519",
            "name": "贵州茅台",
            "as_of": "2026-08-18",
            "schema_version": "2.0",
            "industry": {"l1": "食品饮料", "l2": "白酒Ⅱ", "label": "食品饮料 - 白酒Ⅱ"},
            "snapshot": {"price": 1400, "name": "贵州茅台", "pe_ttm": 20},
            "kline": {"dates": ["2026-08-18"], "close_qfq": [1400]},
            "score": {
                "total": 70.0,
                "rating": "良好",
                "breakdown": {"business": 80, "company": 70, "finance": 60, "price": 50, "catalyst": 40},
            },
            "cards": {"business": {}, "company": {}, "finance": {}, "price": {}, "catalyst": {}},
        },
    )
    result = asyncio.run(routes_module.onepage(code="600519"))
    assert result["cache"]["hit"] is True
    assert result["profile"]["industry_class"] == "消费型"
    assert result["profile"]["style"] == "平衡型"
    assert "消费型" in (result.get("rule_conclusion") or "")
    cached = routes_module.page_cache.load("600519")
    assert cached is not None
    assert "profile" not in (cached.get("aggregate") or {})
    assert scheduled == []


def test_revision_env_marks_profiled_cache_stale(monkeypatch, tmp_path) -> None:
    monkeypatch.setenv("ONEPAGE_PROFILE_REVISION", "9")
    monkeypatch.setattr(routes_module.page_cache, "CACHE_DIR", tmp_path)
    scheduled: list[str] = []
    monkeypatch.setattr(routes_module, "_schedule_stale_rebuild", scheduled.append)
    routes_module.page_cache.save(
        "600519",
        aggregate={
            "code": "600519",
            "name": "贵州茅台",
            "as_of": "2026-08-18",
            "schema_version": "2.0",
            "industry": {"l1": "食品饮料", "l2": "白酒Ⅱ", "label": "食品饮料 - 白酒Ⅱ"},
            "profile": {"industry_class": "消费型", "style": "平衡型", "revision": "1"},
            "snapshot": {"price": 1400, "name": "贵州茅台", "pe_ttm": 20},
            "kline": {"dates": ["2026-08-18"], "close_qfq": [1400]},
            "score": {
                "total": 70.0,
                "rating": "良好",
                "breakdown": {"business": 80, "company": 70, "finance": 60, "price": 50, "catalyst": 40},
            },
            "cards": {"business": {}, "company": {}, "finance": {}, "price": {}, "catalyst": {}},
        },
    )
    result = asyncio.run(routes_module.onepage(code="600519"))
    assert result["cache"]["hit"] is True
    assert result["cache"]["stale"] is True
    assert scheduled == ["600519"]


def test_calculate_score_accepts_custom_weights() -> None:
    scores = {
        "business": 100, "company": 100, "finance": 0, "price": 0, "catalyst": 0,
    }
    default = calculate_score(scores=scores)
    attack = calculate_score(
        scores=scores,
        weights={"business": 25, "company": 30, "finance": 15, "price": 15, "catalyst": 15},
    )
    assert default["weights"] == SCORE_WEIGHTS
    assert attack["weights"]["company"] == 30.0
    assert attack["total"] != default["total"]
