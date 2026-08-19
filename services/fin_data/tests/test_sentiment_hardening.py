from sentiment import config
from sentiment.multi_factor import MultiFactorModel
from sentiment.report_generator import ReportGenerator
from routes.sentiment_routes import _analysis_payload


def _assert_score(result):
    assert 0 <= result["score"] <= 1
    assert isinstance(result["detail"], dict)


def test_multi_factor_handles_dirty_upstream_values():
    model = MultiFactorModel()

    _assert_score(model.calc_text_score(
        flash_scores=[0.6, "0.7", None, "bad"],
        guba_scores={"stock_score": None, "fund_score": "0.7", "stock_count": "1", "fund_count": 1},
    ))
    _assert_score(model.calc_fund_score(
        north_fund={"net_inflow_billion": "12.3"},
        org_consensus={"items": [{"net_buy_amt": "100000000"}, {"net_buy_amt": None}]},
    ))
    _assert_score(model.calc_market_score(
        limit_stats={"limit_up": "10", "limit_down": None},
        north_fund={"up_count": "2000", "down_count": "3000"},
        realtime_quotes=[{"change_percent": "1.2%"}, {"change_percent": None}],
        index_kline=[{"amount": "100"}, {"amount": "120"}, {"amount": None}, {"amount": "130"}, {"amount": "150"}],
    ))
    _assert_score(model.calc_limit_stocks_score(
        limit_stats={"limit_up": "10", "limit_down": None, "max_streak": "2"},
    ))
    _assert_score(model.calc_tech_score([{"close": 0}] * 21))
    _assert_score(model.calc_emotion_strength_score(
        emo_strength={"items": [{"tags": None}, {"tags": "AI,芯片"}]},
        limit_stats={"limit_up": "5", "max_streak": None},
    ))


def test_p0_factor_weights_remove_text_and_add_limit_stocks():
    assert config.FACTOR_WEIGHTS == {
        "market_breadth": 0.40,
        "fund_flow": 0.25,
        "limit_stocks": 0.15,
        "technical": 0.10,
        "emotion_strength": 0.10,
    }
    assert "text_sentiment" not in config.FACTOR_WEIGHTS
    assert round(sum(config.FACTOR_WEIGHTS.values()), 6) == 1.0


def test_run_analysis_uses_p0_composite_factors_only():
    model = MultiFactorModel()
    result = model.run_analysis(
        flash_scores=[0.9],
        guba_scores={"stock_score": 0.9, "fund_score": 0.9, "stock_count": 1, "fund_count": 1},
        market_data={
            "north_fund": {"net_inflow_billion": 0, "up_count": 3000, "down_count": 1000},
            "limit_stats": {"limit_up": 20, "limit_down": 5, "max_streak": 3},
            "realtime_quotes": [{"change_percent": -1.0}, {"change_percent": -2.0}],
            "index_kline": [],
        },
    )

    assert set(result["factor_scores"]) == set(config.FACTOR_WEIGHTS)
    assert "limit_stocks" in result["factor_scores"]
    assert "text_sentiment" not in result["factor_scores"]
    assert result["factors"]["text_sentiment"]["weight"] == 0
    assert result["factors"]["text_sentiment"]["is_composite"] is False


def test_report_generator_renders_p0_weights_and_reference_text(tmp_path):
    advice = {
        "composite_score": 0.4154,
        "level": "偏空",
        "action": "轻仓试探",
        "direction": "偏多",
        "signal_icon": "🟢",
        "signal_color": "#2ecc71",
        "risk": "中",
        "confidence": "中等",
        "reasoning": "test",
        "tips": [],
        "dynamic_tips": [],
        "factor_scores": {
            "market_breadth": 0.2218,
            "fund_flow": 0.532,
            "limit_stocks": 0.7662,
            "technical": 0.2,
            "emotion_strength": 0.5872,
        },
        "factors": {
            "market_breadth": {"score": 0.2218, "weight": 0.4, "detail": {}},
            "fund_flow": {"score": 0.532, "weight": 0.25, "detail": {}},
            "limit_stocks": {"score": 0.7662, "weight": 0.15, "detail": {}},
            "technical": {"score": 0.2, "weight": 0.1, "detail": {}},
            "emotion_strength": {"score": 0.5872, "weight": 0.1, "detail": {}},
            "text_sentiment": {"score": 0.4238, "weight": 0, "detail": {"available": True}},
        },
    }
    analysis = {
        "distribution": {"positive": 0, "neutral": 100, "negative": 0, "total": 0},
        "level": {"name": "中性", "score": 0.5, "position": 50, "color": "#f39c12"},
    }

    path = ReportGenerator(output_dir=str(tmp_path)).generate(analysis_data=analysis, advice=advice)
    html = open(path, encoding="utf-8").read()

    assert "P0 五因子评分明细" in html
    for weight in ["×40%", "×25%", "×15%", "×10%"]:
        assert weight in html
    assert "涨跌停族" in html
    assert "社区情绪</div>" in html
    assert "<div class=\"factor-weight\">参考</div>" in html
    assert "text_sentiment" not in html


def test_route_payload_normalizes_json_shapes():
    payload = _analysis_payload({
        "created_at": "2026-07-28T13:00:00",
        "composite_score": 0.5,
        "level": "中性",
        "advice": None,
        "factors": "bad-json-shape",
        "dynamic_tips": {},
        "distribution": [],
        "keywords": {},
        "market_summary": None,
    })

    assert payload["advice"] == {}
    assert payload["factors"] == {}
    assert payload["dynamic_tips"] == []
    assert payload["distribution"] == {}
    assert payload["keywords"] == []
    assert payload["market_summary"] == {}
