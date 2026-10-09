"""实时条件选股自然语言路由回归测试。"""

from __future__ import annotations

import json
from datetime import datetime

import pytest
import requests
from fastapi import FastAPI
from fastapi.testclient import TestClient

from routes import realtime_routes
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


def _freeze_conditions_time(monkeypatch, instant: str) -> None:
    frozen = datetime.fromisoformat(instant)

    class FrozenDateTime(datetime):
        @classmethod
        def now(cls, tz=None):
            return frozen.astimezone(tz)

    monkeypatch.setattr(realtime_conditions, "datetime", FrozenDateTime)


@pytest.mark.parametrize(
    "instant, session, note",
    [
        ("2026-09-10T09:14:00+08:00", "pre_open", "盘前（通常为上一交易日数据）"),
        (
            "2026-09-10T09:14:59.999999+08:00",
            "pre_open",
            "盘前（通常为上一交易日数据）",
        ),
        ("2026-09-10T09:15:00+08:00", "call_auction", "集合竞价（尚未进入连续交易）"),
        (
            "2026-09-10T09:24:59.999999+08:00",
            "call_auction",
            "集合竞价（尚未进入连续交易）",
        ),
        ("2026-09-10T09:25:00+08:00", "pre_open", "集合竞价结束，等待开盘"),
        ("2026-09-10T09:29:59.999999+08:00", "pre_open", "集合竞价结束，等待开盘"),
        ("2026-09-10T09:30:00+08:00", "morning", "盘中实时"),
        ("2026-09-10T11:29:59.999999+08:00", "morning", "盘中实时"),
        ("2026-09-10T11:30:00+08:00", "lunch", "午间休市（通常为上午收盘数据）"),
        ("2026-09-10T12:59:59.999999+08:00", "lunch", "午间休市（通常为上午收盘数据）"),
        ("2026-09-10T13:00:00+08:00", "afternoon", "盘中实时"),
        ("2026-09-10T14:59:59.999999+08:00", "afternoon", "盘中实时"),
        ("2026-09-10T15:00:00+08:00", "after_close", "盘后（通常为当日收盘数据）"),
        ("2026-09-10T23:59:59+08:00", "after_close", "盘后（通常为当日收盘数据）"),
        (
            "2026-09-12T10:00:00+08:00",
            "non_trading_day",
            "非交易日（通常为上一交易日数据）",
        ),
        (
            "2026-09-13T14:00:00+08:00",
            "non_trading_day",
            "非交易日（通常为上一交易日数据）",
        ),
        # 上海日期优先，不能按输入时区或服务器本地日期判断周末。
        (
            "2026-09-11T16:00:00+00:00",
            "non_trading_day",
            "非交易日（通常为上一交易日数据）",
        ),
        ("2026-09-13T16:00:00+00:00", "pre_open", "盘前（通常为上一交易日数据）"),
        ("2026-09-10T01:30:00+00:00", "morning", "盘中实时"),
        # 契约明确不接交易日历：工作日节假日仍按工作日近似。
        ("2026-10-01T10:00:00+08:00", "morning", "盘中实时"),
    ],
)
def test_session_boundaries_in_response(
    conditions_client, fake_session, monkeypatch, instant, session, note
):
    _freeze_conditions_time(monkeypatch, instant)
    response = conditions_client.get(
        "/api/v1/realtime/conditions", params={"q": "储能"}
    )
    assert response.status_code == 200
    body = response.json()
    assert body["trading_session"] == session
    assert body["realtime"] is (session in {"morning", "afternoon"})
    assert body["session_note"] == note
    assert ("实时" in note) is body["realtime"]
    assert body["data_time"] is None
    # 剔除纯新增字段后，旧成功响应（包括空结果）逐字段不变。
    legacy = {
        key: value
        for key, value in body.items()
        if key not in {"trading_session", "realtime", "session_note", "data_time"}
    }
    assert legacy == {
        "source": "realtime_market",
        "strategy": "storage",
        "query": "储能",
        "limit": 200,
        "add_index": 1,
        "upstream_status": 200,
        "fetched_at": datetime.fromisoformat(instant)
        .astimezone(realtime_conditions.BEIJING_TZ)
        .isoformat(),
        "upstream_raw": None,
        "items": [],
        "returned_count": 0,
        "total_matched": None,
        "constraints": [{"clause": "储能", "status": "executed"}],
        "warnings": [],
    }


def test_session_is_recomputed_when_reusing_http_session(
    conditions_client, fake_session, monkeypatch
):
    for instant, expected in [
        ("2026-09-10T11:29:59+08:00", "morning"),
        ("2026-09-10T11:30:00+08:00", "lunch"),
        ("2026-09-10T13:00:00+08:00", "afternoon"),
        ("2026-09-10T15:00:00+08:00", "after_close"),
    ]:
        _freeze_conditions_time(monkeypatch, instant)
        body = conditions_client.get(
            "/api/v1/realtime/conditions", params={"q": "储能"}
        ).json()
        assert body["trading_session"] == expected
        assert body["realtime"] is (expected in {"morning", "afternoon"})
    assert len(fake_session.posts) == 4


def test_session_metadata_is_outside_upstream_result_cache(monkeypatch):
    upstream_result = {
        "fetched_at": "2026-09-10T11:29:59+08:00",
        "items": [],
        "trading_session": "morning",
        "realtime": True,
        "session_note": "盘中实时",
    }
    monkeypatch.setattr(
        realtime_conditions, "_fetch_conditions", lambda *args: upstream_result
    )
    _freeze_conditions_time(monkeypatch, "2026-09-10T11:30:00+08:00")
    body = realtime_conditions.fetch_realtime_conditions(q="储能")
    assert body["trading_session"] == "lunch"
    assert body["realtime"] is False
    assert body["session_note"] == "午间休市（通常为上午收盘数据）"
    assert body["data_time"] is None
    assert body["fetched_at"] == upstream_result["fetched_at"]
    assert upstream_result["trading_session"] == "morning"


@pytest.mark.parametrize(
    "hour, session, live", [(10, "morning", True), (16, "after_close", False)]
)
def test_not_executed_response_has_session_metadata(
    fake_session, monkeypatch, hour, session, live
):
    _freeze_conditions_time(monkeypatch, f"2026-09-10T{hour}:00:00+08:00")
    body = realtime_conditions.fetch_realtime_conditions(q="放量滞涨且振幅小于10%")
    assert body["execution_status"] == "not_executed"
    assert body["trading_session"] == session
    assert body["realtime"] is live
    assert body["data_time"] is None
    assert fake_session.posts == []


@pytest.mark.parametrize("q", [None, "箱体突破", "今日成交额放大", "放量滞涨"])
def test_unknown_strategy_rejected_without_q_fallback(fake_session, q) -> None:
    with pytest.raises(ValueError, match="^unknown_strategy: volume_surge$"):
        realtime_conditions.fetch_realtime_conditions(strategy="volume_surge", q=q)

    assert fake_session.posts == []


@pytest.mark.parametrize("strategy", realtime_conditions.STRATEGY_QUERIES)
def test_known_strategy_preserves_preset_query(fake_session, strategy) -> None:
    result = _fetch(fake_session, strategy=strategy, q="今日成交额放大")

    assert result["strategy"] == strategy
    assert result["query"] == realtime_conditions.STRATEGY_QUERIES[strategy]


@pytest.mark.parametrize("strategy", [None, "", "   "])
@pytest.mark.parametrize(
    "q, expected_query",
    [
        ("箱体突破", "箱体突破"),
        ("今日成交额放大 且 今日涨幅大于3%", "成交额放大"),
        ("业绩不错的白马股", "业绩不错的白马股"),
    ],
)
def test_empty_strategy_preserves_q_routing(
    fake_session, strategy, q, expected_query
) -> None:
    result = _fetch(fake_session, strategy=strategy, q=q)

    assert result["query"] == expected_query


@pytest.mark.parametrize("strategy", [None, "", "   "])
@pytest.mark.parametrize("q, error", [(None, "query_is_empty")])
def test_empty_strategy_preserves_q_errors(fake_session, strategy, q, error) -> None:
    with pytest.raises(ValueError, match=f"^{error}"):
        realtime_conditions.fetch_realtime_conditions(strategy=strategy, q=q)

    assert fake_session.posts == []


@pytest.fixture
def conditions_client():
    app = FastAPI()
    app.include_router(realtime_routes.router)
    with TestClient(app) as client:
        yield client


@pytest.mark.parametrize("q", [None, "箱体突破"])
def test_unknown_strategy_route_returns_400(conditions_client, fake_session, q) -> None:
    params = {"strategy": "volume_surge"}
    if q is not None:
        params["q"] = q

    response = conditions_client.get("/api/v1/realtime/conditions", params=params)

    assert response.status_code == 400
    body = response.json()
    assert body["error"] == "unknown_strategy"
    assert body["message"] == (
        "未知策略 volume_surge；请改用 ?q=<自然语言条件>（会自动翻译为海通条件），"
        "或使用 fin-data 预设策略 key（见 services/fin_data/docs/htsc-conditions-nl-map.md 与 STRATEGY_QUERIES）"
    )
    assert "supported" in body
    assert "hint" in body
    assert "did_you_mean" in body
    assert fake_session.posts == []


@pytest.mark.parametrize(
    "message, expected",
    [
        (
            "query_is_empty",
            {"error": "query_is_empty", "message": "strategy 与 q 不能同时为空"},
        ),
        (
            "query_unsupported: 不支持的条件",
            {"error": "query_unsupported", "message": "不支持的条件"},
        ),
        ("invalid parameter", {"error": "bad_request", "message": "invalid parameter"}),
    ],
)
def test_existing_route_value_errors_unchanged(
    conditions_client, monkeypatch, message, expected
) -> None:
    def fail_fetch(**kwargs):
        raise ValueError(message)

    monkeypatch.setattr(realtime_routes, "fetch_realtime_conditions", fail_fetch)

    response = conditions_client.get("/api/v1/realtime/conditions")

    assert response.status_code == 400
    assert response.json() == expected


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
    # 「排除ST」已有确认方言「非ST」，与箱体突破一起提交，不再丢弃。
    q = f"　箱体突破{connector}排除ST　"

    result = _fetch(fake_session, q=q)

    assert result["strategy"] is None
    assert result["query"] == "箱体突破 非ST"
    assert result["constraints"] == [
        {"clause": "箱体突破", "status": "executed"},
        {"clause": "排除ST", "status": "executed"},
    ]
    assert result["warnings"] == []


def test_compound_q_with_preset_keyword_maps_to_preset(fake_session) -> None:
    # 近 20 日新高不等于历史新高，近似映射和剩余约束都不能标成完整执行。
    q = "　20日新高　量比大于1.5　振幅小于10　"

    result = _fetch(fake_session, q=q)

    assert result["strategy"] == "new_high"
    assert result["query"] == "创历史新高5日内"

    assert [item["clause"] for item in result["constraints"]] == [
        "20日新高",
        "量比大于1.5",
        "振幅小于10",
    ]
    assert [item["status"] for item in result["constraints"]] == [
        "dropped",
        "dropped",
        "unsupported",
    ]
    assert len(result["warnings"]) == 3


def test_compound_q_without_preset_rewrites_to_dialect(fake_session) -> None:
    # 方言执行成交额放大，但必须显式标注未执行的涨幅阈值。
    q = "今日成交额放大 且 今日涨幅大于3%"

    result = _fetch(fake_session, q=q)

    assert result["strategy"] is None
    assert result["query"] == "成交额放大"

    assert [item["clause"] for item in result["constraints"]] == [
        "今日成交额放大",
        "今日涨幅大于3%",
    ]
    assert [item["status"] for item in result["constraints"]] == ["executed", "dropped"]
    assert len(result["warnings"]) == 1
    assert "今日涨幅大于3%" in result["warnings"][0]


def test_all_unsupported_returns_status_without_upstream_empty_set(
    fake_session,
) -> None:
    result = realtime_conditions.fetch_realtime_conditions(q="放量滞涨且振幅小于10%")
    assert result["execution_status"] == "not_executed"
    assert result["upstream_status"] is None
    assert result["upstream_raw"] is None
    assert result["query"] == ""
    assert [item["status"] for item in result["constraints"]] == [
        "unsupported",
        "unsupported",
    ]
    assert len(result["warnings"]) == 2
    assert fake_session.posts == []


@pytest.mark.parametrize(
    "q,expected_query,statuses",
    [
        ("放量突破", "成交额放大", ["executed"]),
        ("箱体突破且非科创板", "箱体突破 非科创板", ["executed", "executed"]),
        ("箱体突破且非北交所", "箱体突破 非北交所", ["executed", "executed"]),
        ("箱体突破且小市值", "箱体突破 小市值", ["executed", "executed"]),
        ("箱体突破且小盘股", "箱体突破 小市值", ["executed", "executed"]),
        (
            "箱体突破且总市值最小的40只",
            "箱体突破 总市值最小的40只",
            ["executed", "executed"],
        ),
        ("5日振幅小于10%", "", ["unsupported"]),
        ("上市满375天", "", ["unsupported"]),
    ],
)
def test_high_frequency_dropped_clauses(fake_session, q, expected_query, statuses):
    if expected_query:
        result = _fetch(fake_session, q=q)
        assert fake_session.posts[-1]["data"]["query"] == expected_query
    else:
        result = realtime_conditions.fetch_realtime_conditions(q=q)
        assert fake_session.posts == []
    assert result["query"] == expected_query
    assert [item["status"] for item in result["constraints"]] == statuses
    if not expected_query:
        assert result["execution_status"] == "not_executed"
        assert any("factor_screen" in item.get("reason", "") for item in result["constraints"])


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


@pytest.mark.parametrize(
    "q,clauses,statuses",
    [
        ("储能且量比大于2", ["储能", "量比大于2"], ["executed", "dropped"]),
        ("老鸭头且振幅小于10", ["老鸭头", "振幅小于10"], ["executed", "unsupported"]),
        (
            "MACD金叉且市值小于100亿",
            ["MACD金叉", "市值小于100亿"],
            ["executed", "dropped"],
        ),
        ("储能量比大于2", ["储能", "量比大于2"], ["executed", "dropped"]),
        (
            "低估值且PE历史分位小于20%",
            ["低估值", "PE历史分位小于20%"],
            ["executed", "unsupported"],
        ),
        ("今日成交额大于5亿元", ["今日成交额大于5亿元"], ["dropped"]),
    ],
)
def test_every_clause_has_execution_status_and_warning(
    fake_session, q, clauses, statuses
):
    result = _fetch(fake_session, q=q)
    assert [item["clause"] for item in result["constraints"]] == clauses
    assert [item["status"] for item in result["constraints"]] == statuses
    assert len(result["warnings"]) == sum(status != "executed" for status in statuses)
    for item in result["constraints"]:
        if item["status"] != "executed":
            assert item["reason"]
            assert any(item["clause"] in warning for warning in result["warnings"])


@pytest.mark.parametrize(
    "q,query",
    [
        ("储能且箱体突破", "储能 箱体突破"),
        ("储能且市盈率 10-20", "储能 市盈率10-20"),
        ("箱体突破", "箱体突破"),
        ("业绩不错的白马股", "业绩不错的白马股"),
    ],
)
def test_fully_submitted_conditions_have_no_warnings(fake_session, q, query):
    result = _fetch(fake_session, q=q)
    assert result["query"] == query
    assert result["warnings"] == []
    assert all(item["status"] == "executed" for item in result["constraints"])


def test_explicit_strategy_reports_ignored_q(fake_session):
    result = _fetch(fake_session, strategy="box_breakout", q="储能且量比大于2")
    assert result["constraints"][0] == {"clause": "箱体突破", "status": "executed"}
    assert [item["status"] for item in result["constraints"][1:]] == [
        "dropped",
        "dropped",
    ]
    assert len(result["warnings"]) == 2


@pytest.mark.parametrize(
    "status,payload,expected_status,retryable",
    [
        (503, {"errorNo": 99}, 502, True),
        (401, {}, 502, False),
        (504, {}, 504, True),
        (200, {"errorNo": 99, "results": {"datas": []}}, 502, True),
        (200, {"errorNo": None, "results": {"datas": []}}, 502, True),
        (200, {"errorNo": 0}, 502, True),
        (200, [], 502, True),
        (200, {"results": {}}, 502, True),
        (200, {"results": {"datas": None}}, 502, True),
        (200, {"results": {"datas": {}}}, 502, True),
        (200, {"results": {"datas": [None]}}, 502, True),
        (200, {"results": {"datas": [{"股票简称": "缺代码"}]}}, 502, True),
    ],
)
def test_upstream_failure_is_structured_http_error(
    conditions_client,
    fake_session,
    monkeypatch,
    status,
    payload,
    expected_status,
    retryable,
):
    monkeypatch.setattr(_FakeResponse, "status_code", status)
    monkeypatch.setattr(_FakeResponse, "text", json.dumps(payload))
    response = conditions_client.get(
        "/api/v1/realtime/conditions", params={"q": "储能"}
    )
    assert response.status_code == expected_status
    body = response.json()
    assert body["error_code"] == (
        "upstream_timeout" if expected_status == 504 else "upstream_error"
    )
    assert body["upstream_status"] == status
    assert body["retryable"] is retryable
    assert "items" not in body


def test_invalid_json_is_not_success_empty(
    conditions_client, fake_session, monkeypatch
):
    monkeypatch.setattr(_FakeResponse, "text", "<html>bad gateway</html>")
    response = conditions_client.get(
        "/api/v1/realtime/conditions", params={"q": "储能"}
    )
    assert response.status_code == 502
    assert response.json()["error_code"] == "upstream_error"
    assert "items" not in response.json()


@pytest.mark.parametrize(
    "exception,status,code",
    [
        (requests.Timeout, 504, "upstream_timeout"),
        (requests.ConnectionError, 502, "upstream_error"),
    ],
)
def test_transport_errors_preserve_contract(
    conditions_client, fake_session, monkeypatch, exception, status, code
):
    def fail(*args, **kwargs):
        raise exception("private upstream details")

    monkeypatch.setattr(fake_session, "post", fail)
    response = conditions_client.get(
        "/api/v1/realtime/conditions", params={"q": "储能"}
    )
    assert response.status_code == status
    assert response.json()["error_code"] == code
    assert response.json()["upstream_status"] is None
    assert response.json()["retryable"] is True
    assert "private" not in response.text
    assert "items" not in response.json()


@pytest.mark.parametrize("error_no", [0, "0"])
def test_valid_zero_results_is_success(
    conditions_client, fake_session, monkeypatch, error_no
):
    monkeypatch.setattr(
        _FakeResponse,
        "text",
        json.dumps({"errorNo": error_no, "results": {"datas": []}}),
    )
    response = conditions_client.get(
        "/api/v1/realtime/conditions", params={"q": "储能"}
    )
    assert response.status_code == 200
    assert response.json()["items"] == []
    assert response.json()["warnings"] == []
    assert "error_code" not in response.json()


def test_valid_nonempty_results_preserve_existing_fields(
    conditions_client, fake_session, monkeypatch
):
    _freeze_conditions_time(monkeypatch, "2026-09-10T16:00:00+08:00")
    row = {
        "股票代码": "600519.SH",
        "股票简称": "贵州茅台",
        "最新价": 100,
        "最新涨跌幅": 1.5,
    }
    monkeypatch.setattr(
        _FakeResponse, "text", json.dumps({"errorNo": 0, "results": {"datas": [row]}})
    )
    response = conditions_client.get(
        "/api/v1/realtime/conditions", params={"q": "储能"}
    )
    assert response.status_code == 200
    assert response.json()["data_time"] is None
    assert response.json()["realtime"] is False
    assert response.json()["fetched_at"] == "2026-09-10T16:00:00+08:00"
    item = response.json()["items"][0]
    assert item == {
        "symbol": "600519.SH",
        "code": "600519",
        "market": "SH",
        "name": "贵州茅台",
        "last": 100.0,
        "change_percent": 1.5,
        "raw": row,
    }


@pytest.mark.parametrize("q", ["MACD周线金叉", "MACD上升", "MACD底背离"])
def test_preset_period_or_action_loss_is_warned(fake_session, q):
    result = _fetch(fake_session, q=q)
    assert result["constraints"][0]["status"] == "dropped"
    assert result["warnings"]


def test_explicit_strategy_does_not_silently_apply_ignored_pe_filter(
    fake_session, monkeypatch
):
    row = {"股票代码": "600519.SH", "市盈率": 50}
    monkeypatch.setattr(
        _FakeResponse, "text", json.dumps({"results": {"datas": [row]}})
    )
    result = _fetch(fake_session, strategy="box_breakout", q="市盈率10-20")
    assert len(result["items"]) == 1
    assert result["constraints"][1]["status"] == "dropped"


@pytest.mark.parametrize("debug", [None, "0", "1"])
@pytest.mark.parametrize(
    "query", [{"strategy": "volume_ratio_range"}, {"q": "量比大于2"}]
)
def test_hard_limit_counts_and_debug(
    conditions_client, fake_session, monkeypatch, debug, query
):
    rows = [{"股票代码": f"{600000 + index}.SH"} for index in range(50)]
    upstream = {"results": {"datas": rows, "total": 120}}
    monkeypatch.setattr(_FakeResponse, "text", json.dumps(upstream))
    params = {**query, "limit": 5}
    if debug is not None:
        params["debug"] = debug
    response = conditions_client.get("/api/v1/realtime/conditions", params=params)
    assert response.status_code == 200
    body = response.json()
    assert len(body["items"]) == body["returned_count"] == 5
    assert body["total_matched"] == 120
    assert body["items"][0]["raw"] == rows[0]
    assert body["upstream_raw"] == (upstream if debug == "1" else None)


@pytest.mark.parametrize(
    "metadata,expected",
    [
        ({}, None),
        ({"count": 50}, None),
        ({"total": 0}, 0),
        ({"totalCount": "123"}, 123),
        ({"total_count": 123}, 123),
        ({"totalNum": 123}, 123),
        ({"total": -1}, None),
        ({"total": True}, None),
        ({"total": 2.5}, None),
        ({"total": "unknown"}, None),
    ],
)
def test_total_matched_requires_explicit_valid_total(
    fake_session, monkeypatch, metadata, expected
):
    upstream = {"results": {"datas": [], **metadata}}
    monkeypatch.setattr(_FakeResponse, "text", json.dumps(upstream))
    body = _fetch(fake_session, q="储能", limit=5)
    assert body["returned_count"] == 0
    assert body["total_matched"] == expected


def test_limit_applied_after_local_filter(fake_session, monkeypatch):
    rows = [
        {"股票代码": f"{600000 + index}.SH", "市盈率": 50 if index < 5 else 15}
        for index in range(10)
    ]
    monkeypatch.setattr(_FakeResponse, "text", json.dumps({"results": {"datas": rows}}))
    body = _fetch(fake_session, q="市盈率10-20", limit=5)
    assert body["returned_count"] == len(body["items"]) == 5
    assert body["items"][0]["symbol"] == "600005.SH"
    assert body["total_matched"] is None


@pytest.mark.parametrize("debug", [False, True])
def test_not_executed_counts_and_debug(fake_session, debug):
    body = realtime_conditions.fetch_realtime_conditions(
        q="放量滞涨且振幅小于10%", debug=debug
    )
    assert body["returned_count"] == 0
    assert body["total_matched"] is None
    assert body["upstream_raw"] is None
    assert fake_session.posts == []


def test_openapi_describes_strategy_rejection_and_debug(conditions_client):
    schema = conditions_client.get("/openapi.json").json()
    description = schema["paths"]["/api/v1/realtime/conditions"]["get"]["description"]
    assert "实时条件选股" not in description
    for field in (
        "realtime",
        "trading_session",
        "session_note",
        "data_time",
        "fetched_at",
    ):
        assert field in description
    params = {
        p["name"]: p
        for p in schema["paths"]["/api/v1/realtime/conditions"]["get"]["parameters"]
    }
    for name in ("strategy", "q"):
        assert "400" in params[name]["description"]
        assert "不回退" in params[name]["description"]
    assert params["debug"]["schema"]["default"] is False


@pytest.mark.parametrize(
    "value,reason",
    [
        (None, "missing"),
        ("", "empty"),
        ("  ", "empty"),
        ("bad", "invalid"),
        (True, "invalid"),
        ([], "invalid"),
        ("NaN", "non_finite"),
        ("inf", "non_finite"),
        (float("nan"), "non_finite"),
        (float("inf"), "non_finite"),
        (-float("inf"), "non_finite"),
    ],
)
@pytest.mark.parametrize("debug", [False, True])
def test_missing_numbers_are_json_null_with_field_reasons(
    conditions_client, fake_session, monkeypatch, value, reason, debug
):
    row = {"股票代码": "600001.SH", "最新价": value, "最新涨跌幅": value}
    monkeypatch.setattr(
        _FakeResponse, "text", json.dumps({"results": {"datas": [row]}})
    )
    response = conditions_client.get(
        "/api/v1/realtime/conditions", params={"q": "储能", "debug": debug}
    )
    assert response.status_code == 200
    body = response.json()
    item = body["items"][0]
    assert item["last"] is None
    assert item["change_percent"] is None
    assert item["missing"] is True
    assert item["value_reason"] == {"last": reason, "change_percent": reason}
    json.dumps(body, allow_nan=False)


@pytest.mark.parametrize("value", [0, 0.0, -1.5, 12.34, "0", "12.34", "-1.5", "1e2"])
def test_valid_numbers_including_real_zero_are_unchanged(value):
    item = realtime_conditions._parse_items_from_upstream(
        {
            "results": {
                "datas": [
                    {"股票代码": "600001.SH", "最新价": value, "最新涨跌幅": value}
                ]
            }
        }
    )[0]
    assert item["last"] == float(value)
    assert item["change_percent"] == float(value)
    assert "missing" not in item
    assert "value_reason" not in item


def test_absent_field_does_not_mark_valid_zero_as_missing():
    item = realtime_conditions._parse_items_from_upstream(
        {"results": {"datas": [{"股票代码": "600001.SH", "最新涨跌幅": 0}]}}
    )[0]
    assert item["last"] is None
    assert item["change_percent"] == 0.0
    assert item["value_reason"] == {"last": "missing"}


@pytest.mark.parametrize("outer_timeout", [0.5, 10.0, 30.0])
def test_upstream_budget_is_below_outer_deadline(
    conditions_client, fake_session, monkeypatch, outer_timeout
):
    monkeypatch.setattr(realtime_routes, "_REALTIME_TIMEOUT", outer_timeout)
    response = conditions_client.get(
        "/api/v1/realtime/conditions", params={"q": "储能"}
    )
    assert response.status_code == 200
    post = fake_session.posts[0]
    connect, read = post["timeout"]
    assert 0 < connect <= 2
    assert 0 < read <= 6
    assert connect + read <= min(8, outer_timeout * 0.8)
    assert connect + read < outer_timeout
    assert post["allow_redirects"] is False


@pytest.mark.parametrize("elapsed", [3.0, 9.0])
def test_translation_spends_same_deadline(fake_session, monkeypatch, elapsed):
    now = [100.0]
    monkeypatch.setattr(realtime_conditions, "monotonic", lambda: now[0])
    original = realtime_conditions._plan_conditions

    def translate(*args):
        now[0] += elapsed
        return original(*args)

    monkeypatch.setattr(realtime_conditions, "_plan_conditions", translate)
    result = realtime_conditions.fetch_realtime_conditions(q="储能")
    if elapsed > 8:
        assert result.status_code == 504
        assert json.loads(result.body)["error_code"] == "upstream_timeout"
        assert fake_session.posts == []
    else:
        assert sum(fake_session.posts[0]["timeout"]) == 8 - elapsed


@pytest.mark.parametrize("fail", [False, True])
def test_stage_timing_logs_include_success_and_timeout(
    fake_session, monkeypatch, caplog, fail
):
    now = [100.0]
    monkeypatch.setattr(realtime_conditions, "monotonic", lambda: now[0])
    original_plan = realtime_conditions._plan_conditions
    original_parse = realtime_conditions._parse_items_from_upstream

    def plan(*args):
        now[0] += 0.1
        return original_plan(*args)

    def post(*args, **kwargs):
        now[0] += 0.2
        if fail:
            raise requests.Timeout()
        return _FakeResponse()

    def parse(*args):
        now[0] += 0.3
        return original_parse(*args)

    monkeypatch.setattr(realtime_conditions, "_plan_conditions", plan)
    monkeypatch.setattr(fake_session, "post", post)
    monkeypatch.setattr(realtime_conditions, "_parse_items_from_upstream", parse)
    with caplog.at_level("INFO", logger=realtime_conditions.__name__):
        realtime_conditions.fetch_realtime_conditions(q="储能")
    message = caplog.records[-1].getMessage()
    assert "translation_ms=100.000" in message
    assert "upstream_ms=200.000" in message
    assert f"parse_ms={0 if fail else 300:.3f}" in message


@pytest.mark.parametrize("cancel", [False, True])
def test_blocked_workers_keep_slots_until_done_and_other_routes_work(
    monkeypatch, cancel
):
    import asyncio
    import threading
    import time
    from concurrent.futures import ThreadPoolExecutor

    pool = ThreadPoolExecutor(max_workers=2)
    slots = threading.BoundedSemaphore(2)
    release = threading.Event()
    entered = [threading.Event(), threading.Event()]
    monkeypatch.setattr(realtime_routes, "_CONDITIONS_POOL", pool)
    monkeypatch.setattr(realtime_routes, "_CONDITIONS_SLOTS", slots)

    def blocked(index, **kwargs):
        entered[index].set()
        assert release.wait(3), "test worker was not released"
        return {"items": []}

    async def scenario():
        tasks = [
            asyncio.create_task(
                realtime_routes._run_realtime(
                    blocked, i, name="conditions", timeout=0.05 if not cancel else 2
                )
            )
            for i in range(2)
        ]
        try:
            async with asyncio.timeout(1):
                while not all(event.is_set() for event in entered):
                    await asyncio.sleep(0.001)
            if cancel:
                for task in tasks:
                    task.cancel()
            results = await asyncio.wait_for(
                asyncio.gather(*tasks, return_exceptions=True), 0.5
            )
            expected = asyncio.CancelledError if cancel else TimeoutError
            assert all(isinstance(result, expected) for result in results)
            started = time.monotonic()
            for _ in range(10):
                response = await realtime_routes._run_realtime(
                    lambda **kwargs: pytest.fail("full queue must not submit work"),
                    name="conditions",
                )
                assert response.status_code == 503
                assert json.loads(response.body)["error_code"] == "queue_full"
            assert time.monotonic() - started < 0.2
            assert (
                await realtime_routes._run_realtime(lambda: "quotes ok", timeout=0.5)
                == "quotes ok"
            )
        finally:
            release.set()
            await asyncio.gather(*tasks, return_exceptions=True)

    try:
        asyncio.run(scenario())
    finally:
        release.set()
        pool.shutdown(wait=True)
    assert slots.acquire(blocking=False)
    assert slots.acquire(blocking=False)
    assert not slots.acquire(blocking=False)


def test_outer_timeout_and_full_queue_http_contract(conditions_client, monkeypatch):
    import threading

    slots = threading.BoundedSemaphore(1)
    release = threading.Event()
    finished = threading.Event()
    monkeypatch.setattr(realtime_routes, "_CONDITIONS_SLOTS", slots)
    monkeypatch.setattr(realtime_routes, "_REALTIME_TIMEOUT", 0.05)

    def blocked(**kwargs):
        try:
            assert release.wait(3)
            return {}
        finally:
            finished.set()

    monkeypatch.setattr(realtime_routes, "fetch_realtime_conditions", blocked)
    try:
        response = conditions_client.get(
            "/api/v1/realtime/conditions", params={"q": "储能"}
        )
        assert response.status_code == 504
        assert response.json()["error_code"] == "upstream_timeout"
        response = conditions_client.get(
            "/api/v1/realtime/conditions", params={"q": "储能"}
        )
        assert response.status_code == 503
        assert response.json()["error_code"] == "queue_full"
        assert response.json()["retryable"] is True
    finally:
        release.set()
        assert finished.wait(1)


def test_submission_failure_releases_admission_slot(monkeypatch):
    import asyncio
    import threading
    from concurrent.futures import ThreadPoolExecutor

    pool = ThreadPoolExecutor(max_workers=1)
    pool.shutdown()
    slots = threading.BoundedSemaphore(1)
    monkeypatch.setattr(realtime_routes, "_CONDITIONS_POOL", pool)
    monkeypatch.setattr(realtime_routes, "_CONDITIONS_SLOTS", slots)
    with pytest.raises(RuntimeError):
        asyncio.run(
            realtime_routes._run_realtime(lambda **kwargs: None, name="conditions")
        )
    assert slots.acquire(blocking=False)


def test_real_http_read_timeout_returns_without_hanging(monkeypatch):
    import threading
    import time
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    release = threading.Event()
    entered = threading.Event()

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            entered.set()
            release.wait(2)

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(
        target=server.serve_forever, kwargs={"poll_interval": 0.01}
    )
    thread.start()
    session = requests.Session()
    session.trust_env = False
    monkeypatch.setattr(realtime_conditions, "_get_condition_session", lambda: session)
    monkeypatch.setattr(
        realtime_conditions, "CONDITION_URL", f"http://127.0.0.1:{server.server_port}"
    )
    try:
        started = time.monotonic()
        result = realtime_conditions.fetch_realtime_conditions(q="储能", timeout=0.1)
        assert time.monotonic() - started < 0.5
        assert entered.is_set()
        assert result.status_code == 504
        assert json.loads(result.body)["error_code"] == "upstream_timeout"
    finally:
        release.set()
        session.close()
        server.shutdown()
        server.server_close()
        thread.join(timeout=1)


def test_late_upstream_success_is_rejected(fake_session, monkeypatch):
    now = [100.0]
    monkeypatch.setattr(realtime_conditions, "monotonic", lambda: now[0])

    def late_post(*args, **kwargs):
        now[0] += 9.0
        return _FakeResponse()

    monkeypatch.setattr(fake_session, "post", late_post)
    result = realtime_conditions.fetch_realtime_conditions(q="储能")
    assert result.status_code == 504
    assert json.loads(result.body)["error_code"] == "upstream_timeout"
