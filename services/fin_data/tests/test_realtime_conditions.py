"""实时条件选股自然语言路由回归测试。"""

from __future__ import annotations

import json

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
    assert response.json() == {
        "error": "unknown_strategy",
        "message": "未知策略 volume_surge；请改用 ?q=<自然语言条件>（会自动翻译为海通条件），"
        "或使用 fin-data 预设策略 key（见 services/fin_data/docs/htsc-conditions-nl-map.md 与 STRATEGY_QUERIES）",
    }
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
    # 预设执行后，排除 ST 必须保留状态并警告。
    q = f"　箱体突破{connector}排除ST　"

    result = _fetch(fake_session, q=q)

    assert result["strategy"] == "box_breakout"
    assert result["query"] == realtime_conditions.STRATEGY_QUERIES["box_breakout"]

    assert result["constraints"] == [
        {"clause": "箱体突破", "status": "executed"},
        {
            "clause": "排除ST",
            "status": "dropped",
            "reason": "复合查询中尚无可确认的条件映射",
        },
    ]
    assert len(result["warnings"]) == 1
    assert "排除ST" in result["warnings"][0]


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
    params = {
        p["name"]: p
        for p in schema["paths"]["/api/v1/realtime/conditions"]["get"]["parameters"]
    }
    for name in ("strategy", "q"):
        assert "400" in params[name]["description"]
        assert "不回退" in params[name]["description"]
    assert params["debug"]["schema"]["default"] is False
