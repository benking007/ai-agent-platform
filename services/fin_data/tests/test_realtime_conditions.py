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
def test_q_with_explicit_compound_connector_is_passed_through(
    fake_session, connector
) -> None:
    q = f"　箱体突破{connector}排除ST　"

    result = _fetch(fake_session, q=q)

    assert result["strategy"] is None
    assert result["query"] == f"箱体突破{connector}排除ST"


def test_q_with_multiple_condition_terms_is_passed_through(fake_session) -> None:
    q = "　20日新高　量比大于1.5　振幅小于10　"

    result = _fetch(fake_session, q=q)

    assert result["strategy"] is None
    assert result["query"] == "20日新高 量比大于1.5 振幅小于10"


def test_parameterized_single_condition_q_still_uses_mapping(fake_session) -> None:
    result = _fetch(fake_session, q="市盈率 10-20")

    assert result["strategy"] == "pe_range"
    assert result["query"] == "市盈率10-20"
