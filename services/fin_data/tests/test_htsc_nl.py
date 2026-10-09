"""自然语言 → 海通方言 翻译层测试（词典蓝本: docs/htsc-conditions-nl-map.md）。

决策逻辑与 realtime_conditions.fetch_realtime_conditions 的 q 分支保持一致：
    resolve_q_to_strategy 命中 → strategy(预设)
    translate_dialect 命中   → dialect(方言改写)
    明确不支持(note)        → unsupported
    其余                    → noop(原样兜底)
"""

from __future__ import annotations

import pytest

from services.htsc_nl import translate_dialect
from services.realtime_conditions import STRATEGY_QUERIES, _normalize_q, resolve_q_to_strategy


def _decide(qn: str):
    """镜像 fetch_realtime_conditions q 分支的决策。"""
    resolved = resolve_q_to_strategy(qn)
    if resolved and resolved in STRATEGY_QUERIES:
        return "strategy", STRATEGY_QUERIES[resolved]
    dialect_text, dialect_note = translate_dialect(qn)
    if dialect_text:
        return "dialect", dialect_text
    if dialect_note:
        return "unsupported", dialect_note
    return "noop", qn


# 21 条历史 badcase（退役前空结果话术）：预期全部可决策，其中 18 条可执行(预设/方言)
_BADCASE_CASES = [
    # id, raw_query, 预期 kind, 预期文本断言(子串)
    (2, "今日收盘价创近20个交易日新高 且 今日成交量大于近5日均量1.5倍 且 近5个交易日振幅小于10%",
     "strategy", "创历史新高5日内"),
    (3, "当前市盈率PE大于0且PE处于近5年历史百分位20%以下，当前市净率PB大于0且PB处于近5年历史百分位20%以下，剔除上市不足3年的次新股",
     "dialect", "低市净率低市盈率"),
    (4, "PE大于0且PE历史分位小于20%，PB大于0且PB历史分位小于20%，上市超过3年",
     "dialect", "低市净率低市盈率"),
    (5, "年线冲破枷锁 长期趋势反转：今日收盘价大于250日均线，且昨日收盘价小于250日均线（刚刚上穿突破）；今日成交量大于近10日均量的1.3倍（有效放量）；250日均线方向由下跌转为走平或向上（斜率大于0）",
     "dialect", "股价突破250日线"),
    (6, "收盘价刚刚上穿250日均线，且昨日收盘价低于250日均线，今日成交量大于近10日均量的1.3倍，250日均线斜率大于0",
     "dialect", "股价突破250日线"),
    (7, "年线冲破枷锁", "dialect", "股价突破250日线"),
    (8, "近5个交易日内首次突破250日均线 且 今日成交量大于近10日均量的1.3倍 且 250日均线走平或向上",
     "dialect", "股价突破250日线"),
    (9, "今日收盘价站上250日均线 且 为近30个交易日内首次上穿 且 今日成交量大于近10日均量1.2倍",
     "dialect", "股价突破250日线"),
    (10, "今日收盘价上穿250日均线 且 今日成交量大于近10日均量1.3倍",
     "dialect", "股价突破250日线"),
    (11, "近10个交易日内首次突破250日均线 且 今日成交量大于近10日均量的1.3倍 且 收盘价位于250日均线上方",
     "dialect", "股价突破250日线"),
    (12, "今日成交额大于5亿元 且 今日涨幅大于3% 且 今日成交额大于近5日均值的2倍",
     "dialect", "成交额放大"),
    (13, "均线多头开花：MA5大于MA10大于MA20大于MA60（严格多头排列），且今日收盘价大于MA5，且MA60方向向上",
     "strategy", "均线均线多头排列"),
    (14, "今日成交额大于5亿元 且 今日涨幅大于3% 且 今日成交额大于近5日成交额均值的2倍",
     "dialect", "成交额放大"),
    (15, "今日成交额大于近5日成交额均值的2倍", "dialect", "成交额放大"),
    (16, "均线多头开花：MA5大于MA10大于MA20大于MA60（严格多头排列），且今日收盘价大于MA5，且MA60方向向上",
     "strategy", "均线均线多头排列"),
    (17, "今日成交额大于5亿元 且 今日涨幅大于3% 且 今日成交额大于近5日均值的2倍",
     "dialect", "成交额放大"),
    (18, "今日成交额大于5亿元 且 今日涨幅大于3% 且 今日成交额大于近5日均值的2倍",
     "dialect", "成交额放大"),
    (19, "今日成交额大于5亿元 且 今日涨幅大于3% 且 今日成交额大于近5日均值的2倍",
     "dialect", "成交额放大"),
    (20, "放量滞涨：今日成交量大于近10日均量的2.5倍，今日涨幅在-2%到2%之间，换手率大于5%",
     "unsupported", "滞涨"),
    (21, "今日成交量较5日均量放大2倍以上 但股价涨幅在-2%至2%之间 换手率大于5%",
     "unsupported", "滞涨"),
    (22, "今日成交量大于近10日均量的2.5倍，今日涨幅在-2%到2%之间，换手率大于5%",
     "unsupported", "滞涨"),
]


@pytest.mark.parametrize("_id,raw,kind,expect", _BADCASE_CASES)
def test_badcase_regression(_id, raw, kind, expect):
    qn = _normalize_q(raw)
    got_kind, text = _decide(qn)
    assert got_kind == kind, f"id={_id} 预期 {kind}, 实际 {got_kind}: {text}"
    assert expect in text, f"id={_id} 断言子串缺失: {expect} in {text}"
    # 可执行(dialect/strategy)必须产出非空方言/预设文本
    if kind != "unsupported":
        assert text.strip(), f"id={_id} 可执行但文本为空"


def test_noop_fallback_for_simple_unknown_query():
    # 无方言也无明确不支持标记 → 原样兜底(海通自然语言简单句)
    kind, text = _decide(_normalize_q("业绩不错的白马股"))
    assert kind == "noop"
    assert text == "业绩不错的白马股"


def test_strong_equivalence_still_hits_presets():
    # 强等价关键词仍走预设
    for raw, expect_key in [
        ("市盈率10-30", "pe_range"),
        ("创历史新低10日内", "new_low"),
        ("均线5日上穿10日线", "ma_5_cross_10"),
        ("换手率连续3天2%-5%", "turnover_consecutive"),
    ]:
        qn = _normalize_q(raw)
        assert resolve_q_to_strategy(qn) == expect_key, f"{raw} -> {expect_key}"


def test_250ma_above_without_break_action():
    kind, text = _decide(_normalize_q("股价超过250日均线且250日均线向上"))
    assert kind == "dialect"
    assert text == "均线股价超过250日线"


def test_lowval_direct_phrase():
    # 「低估值」由 resolve 命中 low_pb_pe 预设(更精确路径);文本一致即可
    for raw in ("低估值股票", "低市盈率股票"):
        qn = _normalize_q(raw)
        kind, text = _decide(qn)
        assert kind in ("strategy", "dialect"), f"{raw} -> {kind}"
        assert text == "低市净率低市盈率"
    # resolve 不认识的写法「估值低」由方言层兜底
    kind, text = _decide(_normalize_q("估值低"))
    assert kind == "dialect"
    assert text == "低市净率低市盈率"


def test_amplitude_unsupported():
    kind, text = _decide(_normalize_q("近20日振幅小于10%且上涨"))
    assert kind == "unsupported"
    assert "振幅" in text
    assert "factor_screen" in text


@pytest.mark.parametrize(
    "raw,expect",
    [
        ("放量突破", "成交额放大"),
        ("非ST", "非ST"),
        ("排除ST", "非ST"),
        ("剔除ST", "非ST"),
        ("非科创板", "非科创板"),
        ("排除科创", "非科创板"),
        ("非北交所", "非北交所"),
        ("去掉北交所", "非北交所"),
        ("小市值", "小市值"),
        ("小盘股", "小市值"),
        ("总市值最小的40只", "总市值最小的40只"),
        ("总市值最低40只", "总市值最小的40只"),
    ],
)
def test_confirmed_short_dialects(raw, expect):
    kind, text = _decide(_normalize_q(raw))
    assert kind == "dialect"
    assert text == expect


@pytest.mark.parametrize(
    "raw,needle",
    [
        ("5日振幅小于10%", "振幅"),
        ("上市满375天", "上市"),
    ],
)
def test_unsupported_concepts_point_to_factor_screen(raw, needle):
    kind, text = _decide(_normalize_q(raw))
    assert kind == "unsupported"
    assert needle in text
    assert "factor_screen" in text
    assert "成交额放大" not in text
