"""OnePage 个股投研报告的数据计算与聚合路由。"""

from .calculator import (
    annualized_volatility,
    beta,
    calculate_moving_average,
    calculate_moving_averages,
    calculate_score,
    historical_percentile,
    maximum_drawdown,
    rating_for_score,
    rolling_percentile,
)

__all__ = [
    "annualized_volatility",
    "beta",
    "calculate_moving_average",
    "calculate_moving_averages",
    "calculate_score",
    "historical_percentile",
    "maximum_drawdown",
    "rating_for_score",
    "rolling_percentile",
]
