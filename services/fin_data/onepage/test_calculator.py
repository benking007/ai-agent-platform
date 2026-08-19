from __future__ import annotations

import math

import pytest

from onepage.calculator import (
    DEFAULT_RATING_THRESHOLDS,
    SENTIMENT_SCORE_CAP,
    ar_to_revenue_score,
    calculate_moving_average,
    calculate_moving_averages,
    calculate_score,
    cfo_to_ni_score,
    detect_cashflow_divergence,
    flow_score_from_20d,
    fundamental_score_from_metrics,
    growth_score,
    get_rating_thresholds,
    historical_percentile,
    is_v2_score,
    margin_absolute_score,
    maximum_drawdown,
    parse_rating_thresholds,
    peg_score,
    percentile_score,
    risk_penalty,
    roe_score,
    rating_for_score,
    rolling_percentile,
    sentiment_score_from_proxies,
    technical_score_from_signals,
    valuation_score_from_percentiles,
)


def test_moving_average_has_input_length_and_expected_values() -> None:
    values = [1, 2, 3, 4, 5]

    result = calculate_moving_average(values, 3)

    assert len(result) == len(values)
    assert result[:2] == [None, None]
    assert result[2:] == pytest.approx([2.0, 3.0, 4.0])


def test_calculate_all_moving_averages_keeps_each_series_aligned() -> None:
    result = calculate_moving_averages(range(1, 251))

    assert set(result) == {"ma5", "ma10", "ma20", "ma60", "ma120", "ma250"}
    assert all(len(series) == 250 for series in result.values())
    assert result["ma5"][-1] == pytest.approx(248.0)
    assert result["ma250"][-1] == pytest.approx(125.5)


def test_historical_percentile_has_zero_and_hundred_boundaries() -> None:
    values = [1, 2, 3]

    assert historical_percentile(values, window=3, current=1) == pytest.approx(0.0)
    assert historical_percentile(values, window=3, current=3) == pytest.approx(100.0)
    # The rolling sample expands until the requested window is full.
    assert rolling_percentile(values, window=3) == pytest.approx([0.0, 100.0, 100.0])


def test_risk_calculations_return_expected_basic_values() -> None:
    assert maximum_drawdown([100, 120, 90, 110]) == pytest.approx(-0.25)

    # A flat series has no return variance and therefore no annualised volatility.
    from onepage.calculator import annualized_volatility

    assert annualized_volatility([10, 10, 10], window=250) == pytest.approx(0.0)


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (80, "优秀"),
        (79.999, "良好"),
        (60, "良好"),
        (59.999, "中性"),
        (40, "中性"),
        (39.999, "警惕"),
    ],
)
def test_rating_boundaries(value: float, expected: str) -> None:
    assert rating_for_score(value) == expected


def test_rating_thresholds_default_unchanged() -> None:
    assert get_rating_thresholds() == DEFAULT_RATING_THRESHOLDS
    assert DEFAULT_RATING_THRESHOLDS == ((80.0, "优秀"), (60.0, "良好"), (40.0, "中性"), (0.0, "警惕"))


def test_rating_thresholds_env_override(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ONEPAGE_RATING_THRESHOLDS", "85,65,45")
    assert get_rating_thresholds() == ((85.0, "优秀"), (65.0, "良好"), (45.0, "中性"), (0.0, "警惕"))
    assert rating_for_score(85) == "优秀"
    assert rating_for_score(84.999) == "良好"
    assert rating_for_score(65) == "良好"
    assert rating_for_score(64.999) == "中性"
    assert rating_for_score(45) == "中性"
    assert rating_for_score(44.999) == "警惕"


def test_rating_thresholds_labelled_env_and_invalid_fallback(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ONEPAGE_RATING_THRESHOLDS", "82:优秀,62:良好,42:中性,0:警惕")
    assert rating_for_score(82) == "优秀"
    assert parse_rating_thresholds("nope") is None
    monkeypatch.setenv("ONEPAGE_RATING_THRESHOLDS", "bad")
    assert get_rating_thresholds() == DEFAULT_RATING_THRESHOLDS
    assert rating_for_score(80) == "优秀"


def test_score_clamps_dimensions_and_applies_five_weights() -> None:
    result = calculate_score(
        {
            "business": 100,
            "company": 100,
            "finance": 100,
            "price": 100,
            "catalyst": 100,
        }
    )

    assert result["total"] == pytest.approx(100.0)
    assert result["rating"] == "优秀"
    assert result["breakdown"] == {
        "business": 100.0,
        "company": 100.0,
        "finance": 100.0,
        "price": 100.0,
        "catalyst": 100.0,
    }
    assert result["weights"] == {
        "business": 25.0,
        "company": 25.0,
        "finance": 20.0,
        "price": 20.0,
        "catalyst": 10.0,
    }
    assert math.isclose(sum(result["contributions"].values()), 100.0)


def test_calculate_score_optional_weights_default_unchanged() -> None:
    scores = {
        "business": 30,
        "company": 90,
        "finance": 70,
        "price": 20,
        "catalyst": 100,
    }
    default = calculate_score(scores=scores)
    explicit = calculate_score(
        scores=scores,
        weights={"business": 25, "company": 25, "finance": 20, "price": 20, "catalyst": 10},
    )
    attack = calculate_score(
        scores=scores,
        weights={"business": 25, "company": 30, "finance": 15, "price": 15, "catalyst": 15},
    )
    assert default["total"] == explicit["total"]
    assert default["weights"] == {
        "business": 25.0,
        "company": 25.0,
        "finance": 20.0,
        "price": 20.0,
        "catalyst": 10.0,
    }
    assert attack["weights"]["company"] == 30.0
    assert attack["total"] != default["total"]


def test_fundamental_mapping_uses_growth_and_roe_bands() -> None:
    assert growth_score(20) == pytest.approx(85.0)
    assert roe_score(20) == pytest.approx(85.0)
    assert fundamental_score_from_metrics(
        revenue_growth=20,
        netprofit_growth=20,
        roe=20,
        cashflow_positive=True,
    ) == pytest.approx(88.75)


def test_valuation_mapping_uses_historical_percentile_bands() -> None:
    assert percentile_score(10) == pytest.approx(100.0)
    assert percentile_score(70) == pytest.approx(40.0)
    assert valuation_score_from_percentiles(10, 70) == pytest.approx(70.0)


def test_flow_mapping_uses_twenty_day_sign_and_magnitude() -> None:
    assert flow_score_from_20d(2_000, reference=1_000) == pytest.approx(100.0)
    assert flow_score_from_20d(-1, reference=1_000) == pytest.approx(40.0)


def test_technical_mapping_scores_available_boolean_signals() -> None:
    assert technical_score_from_signals([True, False, True]) == pytest.approx(73.333333, rel=1e-5)


def test_sentiment_mapping_uses_research_topic_and_event_proxies() -> None:
    assert sentiment_score_from_proxies(
        research_count=2,
        positive_research_count=2,
        topic_count=1,
        catalyst_event_count=1,
    ) == pytest.approx(70.0)


def test_sentiment_is_capped_so_research_count_cannot_near_max() -> None:
    score = sentiment_score_from_proxies(
        research_count=20,
        positive_research_count=20,
        topic_count=8,
        catalyst_event_count=8,
        forecast_count=9,
    )
    assert score == pytest.approx(SENTIMENT_SCORE_CAP)
    assert score <= 80.0


def test_risk_penalty_covers_pledge_goodwill_and_cashflow_divergence() -> None:
    result = risk_penalty(
        pledge_ratio=60,
        goodwill_to_net_assets=40,
        cashflow_divergence=True,
    )

    assert result["total"] == pytest.approx(-35.0)
    assert result["items"] == {
        "pledge_ratio": -15.0,
        "goodwill_to_net_assets": -10.0,
        "cashflow_divergence": -10.0,
    }


def test_cashflow_divergence_requires_consecutive_negative_cfo_against_profit() -> None:
    rows = [
        {"end_date": "20240331", "n_cashflow_act": -3, "net_profit": 8},
        {"end_date": "20240630", "n_cashflow_act": -2, "net_profit": 7},
        {"end_date": "20240930", "n_cashflow_act": 4, "net_profit": 6},
    ]

    assert detect_cashflow_divergence(rows, min_periods=2) is True


def test_missing_dimension_keeps_neutral_fifty_and_does_not_upgrade() -> None:
    scores = {
        "business": 57.5,
        "company": 90.0,
        "finance": 50.0,
        "price": 20.0,
        "catalyst": 94.9,
    }
    missing = calculate_score(scores=scores, coverage={"finance": 0.0})
    present = calculate_score(scores=scores, coverage={"finance": 1.0})

    assert missing["breakdown"]["finance"] == pytest.approx(50.0)
    assert missing["coverage"]["finance"] == pytest.approx(0.0)
    assert missing["effective_weights"]["finance"] == pytest.approx(20.0)
    assert missing["total"] == pytest.approx(present["total"])
    assert missing["rating"] in {"良好", "中性", "优秀", "警惕"}
    assert math.isclose(sum(missing["effective_weights"].values()), 100.0)


def test_v2_band_scores_and_missing_is_not_zero() -> None:
    assert margin_absolute_score(91) == pytest.approx(100.0)
    assert cfo_to_ni_score(1.2) == pytest.approx(100.0)
    assert cfo_to_ni_score(-0.1) == pytest.approx(0.0)
    assert ar_to_revenue_score(8) == pytest.approx(100.0)
    assert peg_score(0.7) == pytest.approx(100.0)
    assert peg_score(3.0, negative_growth=True) == pytest.approx(20.0)
    assert is_v2_score({"breakdown": {"business": 80}}) is True
    assert is_v2_score({"breakdown": {"fundamental": 80}}) is False
