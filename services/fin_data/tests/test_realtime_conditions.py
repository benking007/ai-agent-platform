"""实时条件选股自然语言路由回归测试。"""

from __future__ import annotations

import json

import pytest

from services import realtime_conditions


class _FakeResponse:
    status_code = 200
    text = json.dumps({"results": {"datas": []}}, ensure_ascii=False)


class _FakeSession:
    def __init__(self) -> None:
        self.posts: list[dict] = []

    def post(self, url, **kwargs):
        self.posts.append({"url": url, **kwargs})
        return _FakeResponse()


@pytest.fixture
def fake_session(monkeypatch) -> _FakeSession:
    session = _FakeSession()
    monkeypatch.setattr(realtime_conditions, "_get_condition_session", lambda: session)
    return session


def _fetch(fake_session: _FakeSession, **kwargs):
    result = realtime_conditions.fetch_realtime_conditions(**kwargs)
    assert fake_session.posts[-1]["data"]["query"] == result["query"]
    assert result["source"] == "realtime_market"
    return result


def test_single_keyword_q_still_uses_preset_mapping(fake_session) -> None:
    result = _fetch(fake_session, q="箱体突破")

    assert result["strategy"] == "box_breakout"
    assert result["query"] == realtime_conditions.STRATEGY_QUERIES["box_breakout"]


def test_explicit_strategy_still_takes_priority_over_compound_q(fake_session) -> None:
    result = _fetch(
        fake_session,
        strategy="box_breakout",
        q="20日新高 量比大于1.5 振幅小于10",
    )

    assert result["strategy"] == "box_breakout"
    assert result["query"] == realtime_conditions.STRATEGY_QUERIES["box_breakout"]


@pytest.mark.parametrize("connector", ["且", "和", "同时"])
def test_q_with_explicit_compound_connector_prefers_preset(
    fake_session, connector
) -> None:
    # 新契约: 复合条件含强等价词 → 预设优先(不再原样透传;透传长句上游返回空)
    q = f"　箱体突破{connector}排除ST　"

    result = _fetch(fake_session, q=q)

    assert result["strategy"] == "box_breakout"
    assert result["query"] == realtime_conditions.STRATEGY_QUERIES["box_breakout"]


def test_compound_q_with_preset_keyword_maps_to_preset(fake_session) -> None:
    # 「20日新高」含新高类关键词 → resolve 命中 new_high(降级:丢量比/振幅,见 docs/htsc-conditions-nl-map.md D 节)
    q = "　20日新高　量比大于1.5　振幅小于10　"

    result = _fetch(fake_session, q=q)

    assert result["strategy"] == "new_high"
    assert result["query"] == "创历史新高5日内"


def test_compound_q_without_preset_rewrites_to_dialect(fake_session) -> None:
    # 无预设词的复合条件 → 方言改写层(成交额放大),不再原样透传
    q = "今日成交额放大 且 今日涨幅大于3%"

    result = _fetch(fake_session, q=q)

    assert result["strategy"] is None
    assert result["query"] == "成交额放大"


def test_compound_q_with_htsc_unsupported_semantics_rejected(fake_session) -> None:
    # 海通无对应概念且无可改写方言(放量滞涨) → 明确拒绝而非透传空结果
    with pytest.raises(ValueError, match="query_unsupported"):
        _fetch(fake_session, q="放量滞涨：今日成交量大于近10日均量的2.5倍，今日涨幅在-2%到2%之间")


def test_noop_query_falls_back_to_raw_passthrough(fake_session) -> None:
    # 无预设、无方言、无拒绝标记 → 原样兜底(仅适合海通可解析的简单句)
    q = "业绩不错的白马股"

    result = _fetch(fake_session, q=q)

    assert result["strategy"] is None
    assert result["query"] == "业绩不错的白马股"


def test_parameterized_single_condition_q_still_uses_mapping(fake_session) -> None:
    result = _fetch(fake_session, q="市盈率 10-20")

    assert result["strategy"] == "pe_range"
    assert result["query"] == "市盈率10-20"
