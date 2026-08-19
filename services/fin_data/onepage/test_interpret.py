from __future__ import annotations

import asyncio
import json

from fastapi import FastAPI
from fastapi.testclient import TestClient

import onepage.interpret as interpret_module


def _aggregate() -> dict:
    return {
        "code": "600519",
        "name": "测试股票",
        "as_of": "2026-08-14",
        "snapshot": {
            "price": 1500.0,
            "change_percent": 1.2,
            "pe_ttm": 30.0,
            "pb": 8.0,
            "turnover_rate": 2.5,
            "dividend_yield": 1.1,
        },
        "fundamental": {
            "latest": {
                "roe": 12.5,
                "grossprofit_margin": 42.0,
                "tr_yoy": 5.0,
                "netprofit_yoy": 8.0,
                "debt_to_assets": 35.0,
            }
        },
        "valuation": {"pe_percentile": 80.0, "pb_percentile": 70.0, "pe_ttm": 30.0, "pb": 8.0},
        "flow": {"items": [{"main_net": 100.0}, {"main_net": -50.0}]},
        "northbound": {"items": [{"trade_date": "20260814", "ratio": 2.0}]},
        "kline": {"close_qfq": [1500.0], "ma": {"ma20": [1400.0], "ma60": [1300.0], "ma250": [1200.0]}},
        "factors": {
            "latest": {
                "close_qfq": 1500.0,
                "macd_dif": 2.0,
                "macd_dea": 1.0,
                "macd": 3.0,
                "kdj_k": 60.0,
                "kdj_d": 55.0,
                "kdj_j": 70.0,
                "rsi_6": 55.0,
                "rsi_12": 52.0,
                "rsi_24": 50.0,
                "boll_upper": 1550.0,
                "boll_mid": 1500.0,
                "boll_lower": 1450.0,
            }
        },
        "events": {
            "dividend": {"count": 1, "items": []},
            "share_float": {"count": 0, "items": []},
            "repurchase": {"count": 0, "items": []},
        },
        "comparable": {"available": False, "status": "not_loaded"},
        "risk": {
            "pledge": {"pledge_ratio": 55.0},
            "goodwill": {"to_net_assets_percent": 12.0},
            "cashflow_divergence": {"flag": False},
            "risk_penalty": -15.0,
        },
        "score": {
            "total": 62.5,
            "rating": "增持",
            "breakdown": {
                "fundamental": 70.0,
                "valuation": 40.0,
                "flow": 50.0,
                "technical": 60.0,
                "sentiment": 80.0,
            },
            "coverage": {
                "fundamental": 1.0,
                "valuation": 1.0,
                "flow": 0.0,
                "technical": 1.0,
                "sentiment": 1.0,
            },
        },
    }


def _valid_model_output() -> str:
    return json.dumps(
        {
            "conclusion": "基本面与估值存在分歧",
            "bull": ["ROE净资产收益率 12.5%（fundamental.roe=12.5），盈利质量有支撑"],
            "bear": ["PE历史分位 80%（valuation.pe_percentile=80），估值压力仍在"],
            "catalysts": [],
            "risks": ["质押比例 55%（risk.pledge_ratio=55），需关注结构性风险"],
            "dispute": "关键分歧在于盈利改善能否兑现。",
        },
        ensure_ascii=False,
    )


def test_summary_includes_three_year_forward_pe() -> None:
    aggregate = _aggregate()
    aggregate["cards"] = {
        "price": {
            "metrics": [
                {
                    "key": "forward_pe",
                    "value": 14.138,
                    "year": 2028,
                    "forward_pe_y1": 35.736,
                    "forward_pe_y2": 20.096,
                },
                {"key": "forward_pe_y1", "value": 35.736, "year": 2026},
                {"key": "forward_pe_y2", "value": 20.096, "year": 2027},
            ]
        }
    }
    summary = interpret_module.build_interpret_summary(aggregate, {})
    assert summary["price"]["forward_pe"] == 14.138
    assert summary["price"]["forward_pe_year"] == 2028
    assert summary["price"]["forward_pe_y1"] == 35.736
    assert summary["price"]["forward_pe_y2"] == 20.096
    assert summary["price"]["forward_pe_y1_year"] == 2026
    assert summary["price"]["forward_pe_y2_year"] == 2027


def test_summary_contains_only_scalars_and_labels() -> None:
    summary = interpret_module.build_interpret_summary(
        _aggregate(),
        {
            "sentiment_level": "中性",
            "sh000001_change_percent": 0.3,
            "sz399006_change_percent": -0.2,
        },
    )

    def assert_no_lists(value: object) -> None:
        assert not isinstance(value, list)
        if isinstance(value, dict):
            for child in value.values():
                assert_no_lists(child)

    assert_no_lists(summary)
    assert summary["moneyflow"]["main_net_5d"] == 50
    assert summary["market_env"]["sentiment_level"] == "中性"
    assert summary["score"]["total"] == 62.5
    assert summary["score"]["rating"] == "增持"
    assert summary["score"]["breakdown"]["fundamental"] == 70
    assert summary["score"]["coverage"]["flow"] == 0
    prompt = interpret_module.build_user_prompt(summary)
    assert len(prompt) < 6000
    assert "score.rating" in prompt
    assert "62.5" in prompt


def test_validate_interpretation_rejects_untraceable_number() -> None:
    summary = interpret_module.build_interpret_summary(_aggregate(), {})
    valid = _valid_model_output()
    assert interpret_module.validate_interpretation(valid, summary)["conclusion"]

    invalid = valid.replace("12.5", "13.5")
    try:
        interpret_module.validate_interpretation(invalid, summary)
    except ValueError as exc:
        assert "number" in str(exc)
    else:
        raise AssertionError("new model number should fail validation")


def _leaf_paths(value: object, prefix: str = "") -> list[str]:
    if not isinstance(value, dict):
        return [prefix]
    paths: list[str] = []
    for key, child in value.items():
        path = f"{prefix}.{key}" if prefix else key
        paths.extend(_leaf_paths(child, path))
    return paths


def test_field_path_labels_cover_summary_leaf_paths() -> None:
    summary = interpret_module.build_interpret_summary(_aggregate(), {})

    missing = [
        path
        for path in _leaf_paths(summary)
        if path not in interpret_module.FIELD_PATH_LABELS
    ]

    assert missing == []
    assert all(
        entry["name"]
        for entry in interpret_module.FIELD_PATH_LABELS.values()
        if isinstance(entry, dict)
    )


def test_validate_interpretation_accepts_chinese_trace_with_parenthesized_path() -> None:
    summary = interpret_module.build_interpret_summary(_aggregate(), {})
    content = json.dumps(
        {
            "conclusion": "ROE净资产收益率12.5%，PE历史分位80%偏高",
            "bull": ["ROE净资产收益率12.5%（fundamental.roe=12.5），盈利质量有支撑"],
            "bear": ["PE历史分位80%（valuation.pe_percentile=80），估值压力仍在"],
            "catalysts": ["主力净流入50元（moneyflow.main_net_5d=50），资金面改善"],
            "risks": ["质押比例55%（risk.pledge_ratio=55），需关注结构性风险"],
            "dispute": "净利润同比8%与市盈率TTM30倍的匹配度存在分歧",
        },
        ensure_ascii=False,
    )

    validated = interpret_module.validate_interpretation(content, summary)

    assert validated["bull"][0].startswith("ROE净资产收益率")


def test_validate_interpretation_truncates_overlong_output() -> None:
    summary = interpret_module.build_interpret_summary(_aggregate(), {})
    pad = "本段为额外补充说明以超出字数上限并触发截断处理路径避免整页降级。" * 20
    content = json.dumps(
        {
            "conclusion": "ROE净资产收益率12.5%，PE历史分位80%偏高",
            "bull": [
                f"ROE净资产收益率12.5%（fundamental.roe=12.5），盈利质量有支撑，{pad}",
                f"主力净流入50元（moneyflow.main_net_5d=50），资金面持续改善，{pad}",
            ],
            "bear": [
                f"PE历史分位80%（valuation.pe_percentile=80），估值压力仍在，{pad}",
                f"质押比例55%（risk.pledge_ratio=55），需持续跟踪，{pad}",
            ],
            "catalysts": [f"主力净流入50元（moneyflow.main_net_5d=50），{pad}"],
            "risks": [f"质押比例55%（risk.pledge_ratio=55），需关注结构性风险，{pad}"],
            "dispute": f"净利润同比8%与市盈率TTM30倍的匹配度存在分歧，{pad}",
        },
        ensure_ascii=False,
    )

    validated = interpret_module.validate_interpretation(content, summary)

    assert interpret_module._total_chars(validated) <= 800
    assert validated["conclusion"]
    assert validated["conclusion"] == "ROE净资产收益率12.5%，PE历史分位80%偏高"
    assert all(validated[key] for key in ("bull", "bear", "catalysts", "risks"))
    assert all(len(item) <= 120 for item in validated["bull"] + validated["bear"] + validated["catalysts"] + validated["risks"])


def test_validate_interpretation_keeps_conclusion_over_soft_limit() -> None:
    """略超 100 字不得句末截断；提示词软限制不进入硬校验。"""
    summary = interpret_module.build_interpret_summary(_aggregate(), {})
    conclusion = (
        "中性：盈利质量仍有支撑但估值分位80%偏高，"
        "需继续跟踪质押比例55%与后续催化，避免只看单一分数。"
        "综合看基本面与估值仍存分歧，后续仍需核对资金与业绩是否同步改善。"
        "本句只为超过一百字软上限而补足说明，不得被拦腰截断。"
    )
    assert 100 < len(conclusion) <= 200
    content = json.dumps(
        {
            "conclusion": conclusion,
            "bull": ["ROE净资产收益率12.5%（fundamental.roe=12.5），盈利质量有支撑"],
            "bear": ["PE历史分位80%（valuation.pe_percentile=80），估值压力仍在"],
            "catalysts": [],
            "risks": ["质押比例55%（risk.pledge_ratio=55），需关注结构性风险"],
            "dispute": "净利润同比8%与市盈率TTM30倍的匹配度存在分歧",
        },
        ensure_ascii=False,
    )

    validated = interpret_module.validate_interpretation(content, summary)

    assert validated["conclusion"] == conclusion
    assert not validated["conclusion"].endswith("分歧") or conclusion.endswith("分歧")


def test_validate_interpretation_rejects_conclusion_over_hard_limit() -> None:
    summary = interpret_module.build_interpret_summary(_aggregate(), {})
    conclusion = "中性：估值与盈利质量仍有分歧，" + ("需跟踪后续催化与风险。" * 50)
    assert len(conclusion) > 500
    content = json.dumps(
        {
            "conclusion": conclusion,
            "bull": ["ROE净资产收益率12.5%（fundamental.roe=12.5），盈利质量有支撑"],
            "bear": ["PE历史分位80%（valuation.pe_percentile=80），估值压力仍在"],
            "catalysts": [],
            "risks": ["质押比例55%（risk.pledge_ratio=55），需关注结构性风险"],
            "dispute": "净利润同比8%与市盈率TTM30倍的匹配度存在分歧",
        },
        ensure_ascii=False,
    )

    try:
        interpret_module.validate_interpretation(content, summary)
    except ValueError as exc:
        assert "500" in str(exc)
    else:
        raise AssertionError("conclusion 超过 500 字应被拒绝而不是截断")


def test_validate_interpretation_allows_percent_context_decimals() -> None:
    """「若股息率跌破 3.5%」这类证伪阈值未命中源数时，紧邻 % 且 ≤100 应放行。"""
    summary = interpret_module.build_interpret_summary(_aggregate(), {})
    content = json.dumps(
        {
            "conclusion": "ROE净资产收益率12.5%，PE历史分位80%偏高",
            "bull": [
                "ROE净资产收益率12.5%（fundamental.roe=12.5），盈利质量有支撑",
                "股息率1.1%（quote.dividend_yield=1.1），若股息率跌破 3.5% 则防守逻辑弱化",
            ],
            "bear": ["PE历史分位80%（valuation.pe_percentile=80），估值压力仍在"],
            "catalysts": ["近5日主力净流入50元（moneyflow.main_net_5d=50）"],
            "risks": ["质押比例55%（risk.pledge_ratio=55），需关注结构性风险"],
            "dispute": "净利润同比8%与市盈率TTM30倍的匹配度存在分歧",
        },
        ensure_ascii=False,
    )
    validated = interpret_module.validate_interpretation(content, summary)
    assert "3.5%" in validated["bull"][1]


def test_validate_interpretation_allows_common_percent_scale_integers() -> None:
    """-5/-3 等 1-100 整数（涨跌幅/百分比语境）未命中源数也应放行，避免整页降级。"""
    summary = interpret_module.build_interpret_summary(_aggregate(), {})
    content = json.dumps(
        {
            "conclusion": "ROE净资产收益率12.5%，PE历史分位80%偏高",
            "bull": [
                "ROE净资产收益率12.5%（fundamental.roe=12.5），盈利质量有支撑",
                "本周资金面扰动约为-5%级别，但趋势未破坏（moneyflow.main_net_5d=50）",
            ],
            "bear": [
                "PE历史分位80%（valuation.pe_percentile=80），估值压力仍在",
                "若回撤达到-3成将考验支撑（risk.pledge_ratio=55）",
            ],
            "catalysts": ["主力净流入50元（moneyflow.main_net_5d=50）"],
            "risks": ["质押比例55%（risk.pledge_ratio=55），需关注结构性风险"],
            "dispute": "净利润同比8%与市盈率TTM30倍的匹配度存在分歧",
        },
        ensure_ascii=False,
    )
    validated = interpret_module.validate_interpretation(content, summary)
    assert validated["bull"][1].startswith("本周资金面扰动")


def test_validate_interpretation_rejects_untraceable_decimal_without_percent() -> None:
    """3.5 若不紧邻 % 且不在源数中，仍应拒绝。"""
    summary = interpret_module.build_interpret_summary(_aggregate(), {})
    content = json.dumps(
        {
            "conclusion": "ROE净资产收益率12.5%，PE历史分位80%偏高",
            "bull": [
                "ROE净资产收益率12.5%（fundamental.roe=12.5），盈利质量有支撑",
                "安全边际大约 3.5 倍（fundamental.roe=12.5）",
            ],
            "bear": ["PE历史分位80%（valuation.pe_percentile=80），估值压力仍在"],
            "catalysts": ["近5日主力净流入50元（moneyflow.main_net_5d=50）"],
            "risks": ["质押比例55%（risk.pledge_ratio=55），需关注结构性风险"],
            "dispute": "净利润同比8%与市盈率TTM30倍的匹配度存在分歧",
        },
        ensure_ascii=False,
    )
    try:
        interpret_module.validate_interpretation(content, summary)
    except ValueError as exc:
        assert "untraceable number" in str(exc)
        assert "3.5" in str(exc)
    else:
        raise AssertionError("不带 % 的无源小数 3.5 应被拒绝")


def test_validate_interpretation_rejects_fabricated_large_integer() -> None:
    """>100 的整数（如编造的 -440）仍未命中源数时拒绝，防止离谱编造放行。"""
    summary = interpret_module.build_interpret_summary(_aggregate(), {})
    content = json.dumps(
        {
            "conclusion": "ROE净资产收益率12.5%，PE历史分位80%偏高",
            "bull": [
                "ROE净资产收益率12.5%（fundamental.roe=12.5），盈利质量有支撑",
                "上周资金净流出约-440（fundamental.roe=12.5）",
            ],
            "bear": [
                "PE历史分位80%（valuation.pe_percentile=80），估值压力仍在",
                "质押比例55%（risk.pledge_ratio=55），需持续跟踪",
            ],
            "catalysts": ["主力净流入50元（moneyflow.main_net_5d=50）"],
            "risks": ["质押比例55%（risk.pledge_ratio=55），需关注结构性风险"],
            "dispute": "净利润同比8%与市盈率TTM30倍的匹配度存在分歧",
        },
        ensure_ascii=False,
    )
    try:
        interpret_module.validate_interpretation(content, summary)
    except ValueError as exc:
        assert "untraceable number" in str(exc)
    else:
        raise AssertionError("应拒绝 >100 且无源数的编造整数")


def test_validate_interpretation_accepts_chinese_label_without_english_path() -> None:
    """生产误杀：risks 只写「质押比例 55%」未带 risk.pledge_ratio 时应放行。"""
    summary = interpret_module.build_interpret_summary(_aggregate(), {})
    content = json.dumps(
        {
            "conclusion": "ROE净资产收益率12.5%，PE历史分位80%偏高",
            "bull": ["ROE净资产收益率12.5%，盈利质量有支撑"],
            "bear": ["PE历史分位80%，估值压力仍在"],
            "catalysts": ["近5日主力净流入50元，资金面改善"],
            "risks": ["质押比例55%，需关注结构性风险"],
            "dispute": "净利润同比8%与市盈率TTM30倍的匹配度存在分歧",
        },
        ensure_ascii=False,
    )

    validated = interpret_module.validate_interpretation(content, summary)

    assert "质押比例" in validated["risks"][0]


def test_validate_field_name_error_includes_item_context() -> None:
    summary = interpret_module.build_interpret_summary(_aggregate(), {})
    content = json.dumps(
        {
            "conclusion": "ROE净资产收益率12.5%，PE历史分位80%偏高",
            "bull": ["ROE净资产收益率12.5%（fundamental.roe=12.5），盈利质量有支撑"],
            "bear": ["PE历史分位80%（valuation.pe_percentile=80），估值压力仍在"],
            "catalysts": [],
            "risks": ["需要关注 55 这个数字背后的压力"],
            "dispute": "净利润同比8%与市盈率TTM30倍的匹配度存在分歧",
        },
        ensure_ascii=False,
    )
    try:
        interpret_module.validate_interpretation(content, summary)
    except ValueError as exc:
        message = str(exc)
        assert "source field name" in message
        assert "需要关注 55" in message
    else:
        raise AssertionError("无指标名的 risks 应被拒绝，且错误需带原文片段")


def test_validate_does_not_reject_late_field_path_before_truncate() -> None:
    """超 800 字时不得先截 120 字再校验，否则句末字段路径会被误杀。"""
    summary = interpret_module.build_interpret_summary(_aggregate(), {})
    pad = "本段为额外判断说明用于把字段路径推到条目后半避免截断误杀。" * 6
    content = json.dumps(
        {
            "conclusion": "ROE净资产收益率12.5%，PE历史分位80%偏高",
            "bull": [f"{pad}ROE净资产收益率12.5%（fundamental.roe=12.5），盈利质量有支撑"],
            "bear": [f"{pad}PE历史分位80%（valuation.pe_percentile=80），估值压力仍在"],
            "catalysts": [f"{pad}主力净流入50元（moneyflow.main_net_5d=50），资金面改善"],
            "risks": [f"{pad}质押比例55%（risk.pledge_ratio=55），需关注结构性风险"],
            "dispute": f"{pad}净利润同比8%与市盈率TTM30倍的匹配度存在分歧",
        },
        ensure_ascii=False,
    )

    validated = interpret_module.validate_interpretation(content, summary)

    assert interpret_module._total_chars(validated) <= 800
    assert validated["risks"]


def test_contains_action_advice_is_suggestion_level_not_lexeme() -> None:
    """300750 根因：叙事性买入/减持/加仓不得误伤；仅拒绝明确操作建议。"""
    allow = (
        "估值处于历史低位适合买入区间",
        "机构减持公告已披露",
        "北向加仓与外资减持并存",
        "研报评级买入",
        "规则评级增持",
        "回避高质押标的的叙事",
        "止损线尚未跌破",
        "可能减持压力来自解禁",
        "建仓成本位于均线附近",
    )
    for text in allow:
        assert interpret_module.contains_action_advice(text) is False, text

    reject = (
        "建议买入",
        "可买入",
        "可以买入",
        "立即卖出",
        "应当减仓",
        "应该增持",
        "立刻清仓",
        "强烈推荐",
        "给出操作建议",
        "推荐买入",
        "买入建议",
        "建议减持",
        "可加仓",
    )
    for text in reject:
        assert interpret_module.contains_action_advice(text) is True, text


def test_validate_interpretation_allows_narrative_trade_words() -> None:
    summary = interpret_module.build_interpret_summary(_aggregate(), {})
    content = json.dumps(
        {
            "conclusion": "好：估值处于历史低位适合买入区间，机构减持公告已落地",
            "bull": ["ROE净资产收益率12.5%（fundamental.roe=12.5），研报评级买入仍有支撑"],
            "bear": ["PE历史分位80%（valuation.pe_percentile=80），北向加仓尚未扭转估值压力"],
            "catalysts": ["主力净流入50元（moneyflow.main_net_5d=50），外资减持若收敛则修复弹性打开"],
            "risks": ["质押比例55%（risk.pledge_ratio=55），解禁后可能减持需跟踪"],
            "dispute": "低估值买入区间 vs 机构减持是否趋势性",
        },
        ensure_ascii=False,
    )
    validated = interpret_module.validate_interpretation(content, summary)
    assert "适合买入区间" in validated["conclusion"]
    assert "机构减持" in validated["conclusion"]


def test_validate_interpretation_rejects_explicit_action_advice() -> None:
    summary = interpret_module.build_interpret_summary(_aggregate(), {})
    for phrase in ("建议买入", "可买入", "立即卖出", "应当减仓", "立刻清仓", "强烈推荐"):
        content = json.dumps(
            {
                "conclusion": f"{phrase}，ROE净资产收益率12.5%",
                "bull": ["ROE净资产收益率12.5%（fundamental.roe=12.5），盈利质量有支撑"],
                "bear": ["PE历史分位80%（valuation.pe_percentile=80），估值压力仍在"],
                "catalysts": [],
                "risks": ["质押比例55%（risk.pledge_ratio=55），需关注结构性风险"],
                "dispute": "盈利改善与估值偏高的匹配度",
            },
            ensure_ascii=False,
        )
        try:
            interpret_module.validate_interpretation(content, summary)
        except ValueError as exc:
            assert "instruction" in str(exc), phrase
        else:
            raise AssertionError(f"{phrase} 应被拒绝")


def test_system_prompt_requires_chinese_trace_labels() -> None:
    assert "中文指标名" in interpret_module.SYSTEM_PROMPT
    assert "字段路径=原数字" in interpret_module.SYSTEM_PROMPT
    assert "fundamental.roe=数字" not in interpret_module.SYSTEM_PROMPT
    assert "字段名=原数字" not in interpret_module.SYSTEM_PROMPT
    assert "原样引用" in interpret_module.SYSTEM_PROMPT
    assert "不超过 100 字" in interpret_module.SYSTEM_PROMPT
    assert "优秀/良好" in interpret_module.SYSTEM_PROMPT
    assert "禁止买卖指令" in interpret_module.SYSTEM_PROMPT
    assert "允许叙事性引用" in interpret_module.SYSTEM_PROMPT
    assert "1.0 评级词" in interpret_module.SYSTEM_PROMPT
    assert "截断小数" in interpret_module.SYSTEM_PROMPT
    assert "好/中性/差" in interpret_module.SYSTEM_PROMPT
    assert "须与规则评级对齐" in interpret_module.SYSTEM_PROMPT
    assert "禁止臆造行业分位" in interpret_module.SYSTEM_PROMPT


def test_viewpoints_disagree_detects_rating_vs_conclusion() -> None:
    assert interpret_module.viewpoints_disagree("买入", "中性：估值偏高") is True
    assert interpret_module.viewpoints_disagree("增持", "中性偏好：盈利走弱") is True
    assert interpret_module.viewpoints_disagree("增持", "好：盈利与资金共振") is False
    assert interpret_module.viewpoints_disagree("回避", "差：盈利持续恶化") is False
    assert interpret_module.viewpoints_disagree("买入", "基本面与估值存在分歧") is False
    assert interpret_module.viewpoints_disagree("优秀", "中性：估值偏高") is True
    assert interpret_module.viewpoints_disagree("良好", "好：财务质量稳健") is False
    assert interpret_module.viewpoints_disagree("警惕", "差：多项指标偏弱") is False


def test_annotate_rating_disagreement_appends_explicit_note() -> None:
    text = interpret_module.annotate_rating_disagreement("中性：估值偏高压制盈利", "增持")
    assert "与规则增持不一致" in text
    assert text.startswith("中性：估值偏高压制盈利")
    aligned = interpret_module.annotate_rating_disagreement("好：盈利与资金共振", "增持")
    assert "不一致" not in aligned


def test_interpret_flags_view_disagree_on_validated_output(monkeypatch, tmp_path) -> None:
    aggregate = _aggregate()
    monkeypatch.setenv("DEEPSEEK_API_KEY", "test-key")
    monkeypatch.setattr(interpret_module.page_cache, "CACHE_DIR", tmp_path / "page_cache", raising=False)
    monkeypatch.setattr(
        interpret_module.llm_settings,
        "SETTINGS_PATH",
        tmp_path / "llm_settings.json",
        raising=False,
    )

    async def fake_market_environment():
        return {"sentiment_level": None, "sh000001_change_percent": None, "sz399006_change_percent": None}

    async def fake_call(system_prompt: str | None, user_prompt: str):
        payload = json.loads(_valid_model_output())
        payload["conclusion"] = "中性：估值偏高压制盈利质量"
        return json.dumps(payload, ensure_ascii=False), "deepseek-v4-flash"

    monkeypatch.setattr(interpret_module, "fetch_market_environment", fake_market_environment)
    monkeypatch.setattr(interpret_module, "_call_llm", fake_call)

    result = asyncio.run(interpret_module.interpret_for_aggregate("600519", aggregate, refresh=True))
    assert result["rating"] == "增持"
    assert result["view_disagree"] is True


def test_prompt_override_uses_real_summary_field_paths() -> None:
    text = interpret_module.PROMPT_OVERRIDE_PATH.read_text(encoding="utf-8")
    assert "valuation.pe_percentile" in text
    assert "fundamental.tr_yoy" in text
    assert "fundamental.netprofit_yoy" in text
    assert "score.rating" in text
    assert "允许叙事性引用" in text
    assert "禁止输出增持/观望/减持等动作词" not in text
    assert "pe_history_percentile" not in text
    assert "pe_industry_percentile" not in text
    assert "是否应该增持，还是持有观望或减持" not in text


def test_interpret_returns_200_rule_fallback_without_key(monkeypatch, tmp_path) -> None:
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    monkeypatch.setattr(
        interpret_module.llm_settings,
        "SETTINGS_PATH",
        tmp_path / "llm_settings.json",
        raising=False,
    )
    monkeypatch.setattr(
        interpret_module.page_cache,
        "CACHE_DIR",
        tmp_path / "page_cache",
        raising=False,
    )

    async def fake_aggregate(code: str, refresh: bool = False):
        assert code == "600519"
        return _aggregate()

    monkeypatch.setattr(interpret_module, "_get_aggregate", fake_aggregate)
    app = FastAPI()
    app.include_router(interpret_module.router)

    response = TestClient(app).post(
        "/api/v1/composite/onepage/interpret",
        json={"code": "600519"},
    )

    assert response.status_code == 200
    body = response.json()
    assert body["source"] == "rule-fallback"
    assert body["is_fallback"] is True
    assert body["reason"] == "no_api_key"
    assert "设置" in body["message"]
    assert body["tokens"] == {"prompt": 0, "completion": 0, "total": 0}
    assert body["cost_cny"] == 0.0
    assert "未计费" in body["price_note"]


def test_interpret_caches_validated_core(monkeypatch, tmp_path) -> None:
    aggregate = _aggregate()
    calls = {"llm": 0}
    monkeypatch.setenv("DEEPSEEK_API_KEY", "test-key")
    monkeypatch.setattr(
        interpret_module.page_cache,
        "CACHE_DIR",
        tmp_path / "page_cache",
        raising=False,
    )
    monkeypatch.setattr(
        interpret_module.llm_settings,
        "SETTINGS_PATH",
        tmp_path / "llm_settings.json",
        raising=False,
    )

    async def fake_aggregate(code: str, refresh: bool = False):
        assert code == "600519"
        return aggregate

    async def fake_market_environment():
        return {"sentiment_level": None, "sh000001_change_percent": None, "sz399006_change_percent": None}

    async def fake_call(system_prompt: str | None, user_prompt: str):
        calls["llm"] += 1
        return _valid_model_output(), "deepseek-v4-flash"

    monkeypatch.setattr(interpret_module, "aggregate_onepage", fake_aggregate)
    monkeypatch.setattr(interpret_module, "fetch_market_environment", fake_market_environment)
    monkeypatch.setattr(interpret_module, "_call_llm", fake_call)

    first = asyncio.run(interpret_module.interpret(interpret_module.InterpretRequest(code="600519")))
    second = asyncio.run(interpret_module.interpret(interpret_module.InterpretRequest(code="600519")))

    assert first["source"] == "deepseek-v4-flash"
    assert first["score"] == 62.5
    assert first["from_cache"] is False
    assert second["rating"] == "增持"
    assert second["from_cache"] is True
    assert second["cost_cny"] == 0.0
    assert "缓存" in second["price_note"]
    assert calls["llm"] == 1


def test_interpret_cache_expires_and_rebuilds(monkeypatch, tmp_path) -> None:
    from datetime import datetime, timedelta, timezone

    aggregate = _aggregate()
    calls = {"llm": 0}
    cache_dir = tmp_path / "page_cache"
    monkeypatch.setenv("DEEPSEEK_API_KEY", "test-key")
    monkeypatch.setattr(interpret_module.page_cache, "CACHE_DIR", cache_dir, raising=False)
    monkeypatch.setattr(
        interpret_module.llm_settings,
        "SETTINGS_PATH",
        tmp_path / "llm_settings.json",
        raising=False,
    )

    async def fake_aggregate(code: str, refresh: bool = False):
        return aggregate

    async def fake_market_environment():
        return {"sentiment_level": None, "sh000001_change_percent": None, "sz399006_change_percent": None}

    async def fake_call(system_prompt: str | None, user_prompt: str):
        calls["llm"] += 1
        return _valid_model_output(), "deepseek-v4-flash"

    monkeypatch.setattr(interpret_module, "aggregate_onepage", fake_aggregate)
    monkeypatch.setattr(interpret_module, "fetch_market_environment", fake_market_environment)
    monkeypatch.setattr(interpret_module, "_call_llm", fake_call)

    asyncio.run(interpret_module.interpret(interpret_module.InterpretRequest(code="600519")))
    path = cache_dir / "600519.json"
    payload = json.loads(path.read_text(encoding="utf-8"))
    payload["interpret_expires_at"] = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat(timespec="seconds")
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")

    rebuilt = asyncio.run(interpret_module.interpret(interpret_module.InterpretRequest(code="600519")))
    assert rebuilt["from_cache"] is False
    assert calls["llm"] == 2


def test_interpret_attaches_token_cost_from_llm_usage(monkeypatch, tmp_path) -> None:
    aggregate = _aggregate()
    monkeypatch.setenv("DEEPSEEK_API_KEY", "test-key")
    monkeypatch.setattr(interpret_module.page_cache, "CACHE_DIR", tmp_path / "page_cache", raising=False)
    monkeypatch.setattr(
        interpret_module.llm_settings,
        "SETTINGS_PATH",
        tmp_path / "llm_settings.json",
        raising=False,
    )

    async def fake_market_environment():
        return {"sentiment_level": None, "sh000001_change_percent": None, "sz399006_change_percent": None}

    async def fake_call(system_prompt: str | None, user_prompt: str):
        return (
            _valid_model_output(),
            "deepseek-chat",
            {
                "tokens": {"prompt": 1000, "completion": 200, "total": 1200},
                "cost_cny": 0.0002,
                "model": "deepseek-chat",
                "price_note": "按 DeepSeek deepseek-chat 公开价测算",
            },
        )

    monkeypatch.setattr(interpret_module, "fetch_market_environment", fake_market_environment)
    monkeypatch.setattr(interpret_module, "_call_llm", fake_call)

    result = asyncio.run(interpret_module.interpret_for_aggregate("600519", aggregate, refresh=True))
    assert result["from_cache"] is False
    assert result["tokens"]["total"] == 1200
    assert result["cost_cny"] == 0.0002
    assert result["model"] == "deepseek-chat"


def _prompt_client() -> TestClient:
    app = FastAPI()
    app.include_router(interpret_module.router)
    return TestClient(app)


def test_prompt_get_returns_builtin_default(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(
        interpret_module,
        "PROMPT_OVERRIDE_PATH",
        tmp_path / "prompt_override.txt",
        raising=False,
    )

    response = _prompt_client().get("/api/v1/composite/onepage/prompt")

    assert response.status_code == 200
    body = response.json()
    assert body == {
        "system_prompt": interpret_module.SYSTEM_PROMPT,
        "is_custom": False,
        "default": interpret_module.SYSTEM_PROMPT,
    }


def test_prompt_put_get_and_delete_round_trip(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(
        interpret_module,
        "PROMPT_OVERRIDE_PATH",
        tmp_path / "prompt_override.txt",
        raising=False,
    )
    client = _prompt_client()
    custom_prompt = "你是投研编辑，用中文简洁回答。"

    saved = client.put(
        "/api/v1/composite/onepage/prompt",
        json={"system_prompt": custom_prompt},
    )
    assert saved.status_code == 200
    assert saved.json() == {"ok": True, "is_custom": True}

    current = client.get("/api/v1/composite/onepage/prompt")
    assert current.status_code == 200
    assert current.json() == {
        "system_prompt": custom_prompt,
        "is_custom": True,
        "default": interpret_module.SYSTEM_PROMPT,
    }

    reset = client.delete("/api/v1/composite/onepage/prompt")
    assert reset.status_code == 200
    assert reset.json() == {"ok": True, "is_custom": False}
    assert client.get("/api/v1/composite/onepage/prompt").json()["is_custom"] is False


def test_prompt_put_rejects_oversized_value_and_empty_value_resets(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(
        interpret_module,
        "PROMPT_OVERRIDE_PATH",
        tmp_path / "prompt_override.txt",
        raising=False,
    )
    client = _prompt_client()

    oversized = client.put(
        "/api/v1/composite/onepage/prompt",
        json={"system_prompt": "x" * 20001},
    )
    assert oversized.status_code == 400

    client.put(
        "/api/v1/composite/onepage/prompt",
        json={"system_prompt": "临时自定义"},
    )
    empty = client.put(
        "/api/v1/composite/onepage/prompt",
        json={"system_prompt": ""},
    )
    assert empty.status_code == 200
    assert empty.json() == {"ok": True, "is_custom": False}


def test_interpret_uses_custom_prompt_and_does_not_hit_old_cache(
    monkeypatch, tmp_path
) -> None:
    monkeypatch.setattr(
        interpret_module,
        "PROMPT_OVERRIDE_PATH",
        tmp_path / "prompt_override.txt",
        raising=False,
    )
    monkeypatch.setattr(
        interpret_module.page_cache,
        "CACHE_DIR",
        tmp_path / "page_cache",
        raising=False,
    )
    monkeypatch.setattr(
        interpret_module.llm_settings,
        "SETTINGS_PATH",
        tmp_path / "llm_settings.json",
        raising=False,
    )
    monkeypatch.setenv("DEEPSEEK_API_KEY", "test-key")

    async def fake_market_environment():
        return {
            "sentiment_level": None,
            "sh000001_change_percent": None,
            "sz399006_change_percent": None,
        }

    prompts: list[str] = []

    async def fake_call(system_prompt: str | None, user_prompt: str):
        prompts.append(system_prompt or "")
        return _valid_model_output(), "deepseek-v4-flash"

    monkeypatch.setattr(interpret_module, "fetch_market_environment", fake_market_environment)
    monkeypatch.setattr(interpret_module, "_call_llm", fake_call)

    aggregate = _aggregate()
    first = asyncio.run(
        interpret_module.interpret_for_aggregate("600519", aggregate, refresh=True)
    )
    assert first["source"] == "deepseek-v4-flash"

    custom_prompt = "标记词：CUSTOM_ONEPAGE_PROMPT。只输出六键 JSON。"
    saved = _prompt_client().put(
        "/api/v1/composite/onepage/prompt",
        json={"system_prompt": custom_prompt},
    )
    assert saved.status_code == 200

    # 提示词变更后仍可能命中旧解读缓存；强制 refresh 验证新 prompt 生效
    second = asyncio.run(
        interpret_module.interpret_for_aggregate("600519", aggregate, refresh=True)
    )
    assert second["source"] == "deepseek-v4-flash"
    assert prompts == [interpret_module.SYSTEM_PROMPT, custom_prompt]


def test_llm_settings_api_round_trip(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(
        interpret_module.llm_settings,
        "SETTINGS_PATH",
        tmp_path / "llm_settings.json",
        raising=False,
    )
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    client = _prompt_client()

    saved = client.put(
        "/api/v1/composite/onepage/llm-settings",
        json={
            "base_url": "https://api.example.com",
            "api_key": "sk-abcd1234",
            "model": "demo-model",
        },
    )
    assert saved.status_code == 200
    body = saved.json()
    assert body["ok"] is True
    assert body["model"] == "demo-model"
    assert body["api_key_configured"] is True
    assert body["api_key_masked"].endswith("1234")

    current = client.get("/api/v1/composite/onepage/llm-settings")
    assert current.status_code == 200
    assert current.json()["base_url"] == "https://api.example.com"

    reset = client.delete("/api/v1/composite/onepage/llm-settings")
    assert reset.status_code == 200
    assert reset.json()["ok"] is True
