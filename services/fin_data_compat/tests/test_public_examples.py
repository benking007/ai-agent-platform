"""Public request examples follow each route's market, selector, and window."""
from datetime import date

from compat.config import Settings
from compat.main import create_app
from compat.mapping import source_params
from compat.registry import OPERATIONS, PREFIX, example_for

SYMBOL_KEYS = {
    "stockCode", "stockCodes", "fundCode", "fundCodes", "tsCode", "indexCode", "indexCodes",
    "cbCode", "cbCodes", "bondCode", "bondCodes", "futureCode", "futureCodes",
}


def _example(path):
    op = next(item for item in OPERATIONS if item.path == path)
    return op, example_for(op)


def test_every_public_example_is_accepted_by_its_route():
    for op in OPERATIONS:
        example = example_for(op) or {}
        assert set(example) <= set(op.request.model_fields), op.path
        for single in ("stockCode", "fundCode", "indexCode", "cbCode", "bondCode", "futureCode", "tsCode"):
            assert not (single in example and f"{single}s" in example), op.path
        model = op.request.model_validate(example)
        source_params(op, model)
        if "beginDate" in example and "endDate" in example:
            assert date.fromisoformat(example["beginDate"]) <= date.fromisoformat(example["endDate"])


def test_examples_use_the_market_the_route_serves():
    _, cpi = _example("/economic/cn-cpi")
    assert cpi["beginDate"] == "2025-12-01" and cpi["endDate"] == "2025-12-31"
    assert not SYMBOL_KEYS & set(cpi)
    _, pmi = _example("/economic/manufacturing-pmi")
    assert pmi["indicatorCodes"] == ["110166523"]
    assert not {"stockCode", "fundCode", "tsCode"} & set(pmi)
    _, curve = _example("/bonds/yield-curve")
    assert curve["curveCode"] == "CNYYC"
    assert curve["beginDate"] == "2026-01-05" and curve["endDate"] == "2026-01-09"

    _, quotes = _example("/stock/unadjusted-quotes")
    assert quotes["stockCode"] == "000001.SZ"
    assert quotes["beginDate"] == "2026-01-05" and quotes["endDate"] == "2026-01-09"
    _, listed = _example("/stock/all")
    assert not SYMBOL_KEYS & set(listed)

    _, hk = _example("/hk-stock/unadjusted-quotes")
    assert hk["tsCode"] == "00700.HK" and hk["endDate"] == "2026-01-09"
    _, income = _example("/hk-stock/income-state")
    assert income["stockCode"] == "00700.HK"
    assert income["beginDate"] == "2025-01-01" and income["endDate"] == "2025-12-31"
    _, hk_list = _example("/hk-stock/basic-info")
    assert hk_list["stockCodes"] == ["00700.HK"] and "stockCode" not in hk_list

    _, us = _example("/us-stock/unadjusted-quotes")
    assert us["tsCode"] == "AAPL" and us["beginDate"] == "2026-01-02" and us["endDate"] == "2026-01-09"
    _, statement = _example("/us-stock/income")
    assert statement["tsCode"] == "AAPL"
    assert statement["beginDate"] == "2024-01-01" and statement["endDate"] == "2024-12-31"

    _, bj = _example("/stock/margin-requirement-ratios")
    assert bj["stockCode"] == "920038.BJ"
    _, index = _example("/index/quotes")
    assert index["indexCode"] == "000300.SH"
    _, fund = _example("/fund/nav/history")
    assert fund["fundCode"] == "110011"
    _, etf = _example("/fund/daily-quotes")
    assert etf["fundCode"] == "510300"
    _, bond = _example("/cb/daily")
    assert bond["cbCode"] == "110059"
    _, future = _example("/futures/kline-minute")
    assert future["futureCode"] == "CU2612.SHF"
    _, news = _example("/news")
    assert news["beginTime"].startswith("2026-01-05") and "stockCode" not in news

    for op in OPERATIONS:
        if op.category in {"港股", "美股", "基金", "指数", "债券", "期货", "宏观经济", "现货"}:
            blob = str(example_for(op))
            assert "600519" not in blob, op.path


def test_openapi_publishes_the_same_per_route_example():
    app = create_app(Settings(database=":memory:", auto_migrate=False))
    spec = app.openapi()
    for op in OPERATIONS:
        item = spec["paths"][PREFIX + op.path][op.method.lower()]
        example = example_for(op) or {}
        assert item["x-request-example"] == example
        if op.method == "POST":
            body = item["requestBody"]["content"]["application/json"]["example"]
            assert set(body) <= set(example) - set(op.query_fields)
        for parameter in item.get("parameters") or []:
            if parameter["name"] in example and (op.method == "GET" or parameter["name"] in op.query_fields):
                assert parameter["example"] == example[parameter["name"]]
    stock = spec["components"]["schemas"]["StockRequest"]
    assert "example" not in stock
