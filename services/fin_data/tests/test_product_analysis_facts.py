"""No-network contracts for canonical identity and small research fact modules."""
import asyncio
import copy
import json

import pytest

from product_analysis import facts


CN = {"id": "CN:600570.SH", "symbol": "600570.SH", "market": "CN", "exchange": "SH",
      "name": "恒生电子", "asset_type": "stock", "currency": "CNY"}
HK = {"id": "HK:00700.HK", "symbol": "00700.HK", "market": "HK", "exchange": "HKEX",
      "name": "腾讯控股", "asset_type": "stock", "currency": "HKD"}
US = {"id": "US:AAPL", "symbol": "AAPL", "market": "US", "exchange": "NASDAQ",
      "name": "Apple", "asset_type": "stock", "currency": "USD"}


def run(awaitable):
    return asyncio.run(awaitable)


def stub(monkeypatch, payload):
    calls = []

    async def fetch(path, params=None):
        calls.append((path, params))
        if isinstance(payload, Exception):
            raise payload
        answer = payload(path, params) if callable(payload) else payload
        return copy.deepcopy(answer)

    monkeypatch.setattr(facts, "fetch_json", fetch)
    return calls


def master(code="600570", market="SH", *, name="恒生电子", **extra):
    return {"code": code, "market": market, "name": name, "instrument_type": "equity",
            "governance_flag": "active", "currency": "CNY", "is_index": 0, **extra}


def metrics(result):
    return {row["key"]: row for row in result["metrics"]}


def test_explicit_code_still_uses_canonical_master_and_actual_beijing_venue(monkeypatch):
    calls = stub(monkeypatch, {"items": [master("920118", "BJ", name="并行科技")], "has_more": False})
    result = run(facts.resolve_subject("920118"))
    assert calls == [("/api/v1/instruments", {"limit": 21, "offset": 0, "code": "920118"})]
    assert result["status"] == "resolved"
    assert result["subject"]["symbol"] == "920118.BJ"
    assert result["subject"]["exchange"] == "BJ"
    assert result["subject"]["id"] == "CN:920118.BJ"


def test_wrong_explicit_venue_does_not_rewrite_security_identity(monkeypatch):
    calls = stub(monkeypatch, {"items": [master("600570", "SZ")]})
    result = run(facts.resolve_subject("600570.SH"))
    assert result["status"] == "not_found"
    assert calls[0][1]["market"] == "SH"


def test_market_conflict_is_not_silently_resolved(monkeypatch):
    calls = stub(monkeypatch, {"items": [master()]})
    assert run(facts.resolve_subject("600570.SH", market="HK"))["status"] == "not_found"
    assert not calls


def test_same_code_in_multiple_master_markets_is_ambiguous(monkeypatch):
    stub(monkeypatch, {"items": [master("000001", "SZ"), master("000001", "SH")]})
    result = run(facts.resolve_subject("000001"))
    assert result["status"] == "ambiguous"
    assert {s["id"] for s in result["candidates"]} == {"CN:000001.SZ", "CN:000001.SH"}


def test_names_search_master_and_never_guess_from_substring(monkeypatch):
    calls = stub(monkeypatch, {"items": [master(name="招商银行"), master("600999", "SH", name="招商证券")]})
    result = run(facts.resolve_subject("招商"))
    assert result["status"] == "ambiguous"
    assert calls[0][1]["name"] == "招商"


def test_truncated_name_search_cannot_claim_unique_identity(monkeypatch):
    stub(monkeypatch, {"items": [master()], "has_more": True})
    assert run(facts.resolve_subject("恒生"))["status"] == "ambiguous"


@pytest.mark.parametrize("kind", ["etf", "index", "other"])
def test_non_equities_are_unsupported_even_for_explicit_code(monkeypatch, kind):
    stub(monkeypatch, {"items": [master(instrument_type=kind)]})
    assert run(facts.resolve_subject("600570"))["status"] == "unsupported"


def test_quarantined_row_never_becomes_a_stock(monkeypatch):
    stub(monkeypatch, {"items": [master(governance_flag="quarantine")]})
    assert run(facts.resolve_subject("600570"))["status"] == "unsupported"


def test_short_hk_code_is_padded_then_verified_by_master(monkeypatch):
    calls = stub(monkeypatch, {"items": [master("00700", "HK", name="腾讯控股", exchange="HKEX", currency="HKD")]})
    result = run(facts.resolve_subject("700"))
    assert calls[0][1]["code"] == "00700"
    assert result["subject"]["id"] == "HK:00700.HK"
    assert result["subject"]["currency"] == "HKD"


def test_us_unclassified_equity_is_supported_and_venue_is_master_owned(monkeypatch):
    calls = stub(monkeypatch, {"items": [master("AAPL", "US", name="Apple", exchange="NASDAQ", currency="USD", governance_flag="unclassified")]})
    result = run(facts.resolve_subject("aapl", market="US", exchange="NASDAQ"))
    assert result["subject"] == US
    assert "active_only" not in calls[0][1]


def test_master_failure_is_distinct_from_no_such_security(monkeypatch):
    stub(monkeypatch, {"error": "database_unavailable"})
    with pytest.raises(RuntimeError, match="security_master_unavailable"):
        run(facts.resolve_subject("600570"))


def test_english_name_falls_back_only_to_master_name_index(monkeypatch):
    calls = stub(monkeypatch, lambda path, params: {"items": []} if "code" in params else {
        "items": [master("AAPL", "US", name="Apple", exchange="NASDAQ", currency="USD")]})
    assert run(facts.resolve_subject("Apple"))["subject"]["symbol"] == "AAPL"
    assert calls[0][1]["code"] == "APPLE"
    assert calls[1][1]["name"] == "Apple"


def test_quote_is_atomic_preserves_actual_zero_and_has_observation_time(monkeypatch):
    calls = stub(monkeypatch, {"items": [{"symbol": "sh600570", "last": 30, "prev_close": 30,
        "open": 29, "high": 31, "low": 28, "change_percent": 0, "time": "20261103153000"}]})
    result = run(facts.load_module(CN, "quote"))
    assert calls == [("/api/v1/realtime/quotes", {"symbols": "sh600570"})]
    assert result["status"] == "ok"
    assert result["as_of"] == "2026-11-03T15:30:00"
    assert metrics(result)["change_pct"]["value"] == 0
    assert metrics(result)["price"]["currency"] == "CNY"


def test_quote_does_not_accept_wrong_security_or_currency(monkeypatch):
    stub(monkeypatch, {"items": [{"symbol": "sz600570", "last": 30}]})
    assert run(facts.load_module(CN, "quote"))["metrics"] == []
    stub(monkeypatch, {"items": [{"symbol": "sh600570", "last": 30, "currency": "USD"}]})
    assert run(facts.load_module(CN, "quote"))["missing"] == ["quote_currency_conflict"]


def test_invalid_provider_time_is_not_presented_as_an_observation(monkeypatch):
    stub(monkeypatch, {"items": [{"symbol": "sh600570", "last": 30, "time": "20261303153000"}]})
    result = run(facts.load_module(CN, "quote"))
    assert result["as_of"] is None
    assert any("观察时间" in note for note in result["limitations"])


def test_hk_quote_latency_and_us_daily_scope_are_explicit(monkeypatch):
    calls = stub(monkeypatch, {"items": [{"ts_code": "AAPL", "trade_date": "20261102", "close": 200}]})
    result = run(facts.load_module(US, "quote"))
    assert calls[0] == ("/api/v1/tushare/us/quote/daily", {"ts_code": "AAPL", "limit": 1})
    assert result["as_of"] == "2026-11-02"
    assert "并非盘中实时" in result["limitations"][0]
    calls = stub(monkeypatch, {"items": [{"symbol": "hk00700", "last": 400}]})
    hk = run(facts.load_module(HK, "quote"))
    assert calls[0][1] == {"symbols": "hk00700"}
    assert "港股行情延迟 15 分钟。" in hk["limitations"]


def test_fundamentals_reads_only_atomic_indicator_and_statements_with_own_periods(monkeypatch):
    indicator = {"items": [{"ts_code": "600570.SH", "end_date": "20260930", "ann_date": "20261030",
        "roe": 0, "roa": 3, "grossprofit_margin": 70, "netprofit_margin": 20, "debt_to_assets": 20,
        "tr_yoy": 10, "netprofit_yoy": -4, "eps": 0.51}]}
    income = {"items": [
        {"ts_code": "600570.SH", "end_date": "20260930", "ann_date": "20261030", "report_type": "1",
         "revenue": 300, "n_income": 30, "n_income_attr_p": 28},
        {"ts_code": "600570.SH", "end_date": "20260630", "ann_date": "20260830", "report_type": "1",
         "revenue": 200, "n_income": 15, "n_income_attr_p": 14}]}
    cashflow = {"items": [
        {"ts_code": "600570.SH", "end_date": "20260930", "ann_date": "20261031", "report_type": "1", "n_cashflow_act": 0},
        {"ts_code": "600570.SH", "end_date": "20260630", "ann_date": "20260830", "report_type": "1", "n_cashflow_act": -10}]}
    calls = stub(monkeypatch, lambda path, params: income if path.endswith("/income") else cashflow if path.endswith("/cashflow") else indicator)
    result = run(facts.load_module(CN, "fundamentals"))
    assert set(path for path, _ in calls) == {"/api/v1/tushare/fina/indicator", "/api/v1/tushare/fina/income", "/api/v1/tushare/fina/cashflow"}
    assert calls[1][1] == {"ts_code": "600570.SH", "limit": 2, "report_type": "1"}
    assert result["status"] == "ok"
    assert result["as_of"] == "2026-10-31"
    assert metrics(result)["roe"]["value"] == 0
    assert metrics(result)["eps"]["period"] == "2026-09-30"
    assert metrics(result)["eps"]["currency"] == "CNY"
    assert metrics(result)["operating_cashflow"]["value"] == 0
    assert metrics(result)["operating_cashflow"]["as_of"] == "2026-10-31"
    assert metrics(result)["revenue"]["as_of"] == "2026-10-30"
    assert metrics(result)["revenue_growth_yoy"]["value"] == 10  # Not 300/200-1.
    assert "operating_cashflow_growth_yoy" not in metrics(result)
    assert len(result["items"]) == 4
    assert all(item["comparison"] == "reported_periods_not_yoy" for item in result["items"])


def test_statement_failure_preserves_independent_income_facts(monkeypatch):
    calls = []

    async def fetch(path, params=None):
        calls.append(path)
        if path.endswith("/cashflow"):
            raise RuntimeError("upstream failure")
        if path.endswith("/income"):
            return {"items": [{"ts_code": "600570.SH", "end_date": "20260930", "ann_date": "20261030",
                               "report_type": "1", "revenue": 10, "n_income": 2, "n_income_attr_p": 1}]}
        return {"items": [{"ts_code": "600570.SH", "end_date": "20260930", "ann_date": "20261030", "roe": 5}]}

    monkeypatch.setattr(facts, "fetch_json", fetch)
    result = run(facts.load_module(CN, "fundamentals"))
    assert result["status"] == "partial"
    assert metrics(result)["revenue"]["value"] == 10
    assert metrics(result)["roe"]["value"] == 5
    assert "cashflow_statement_request_failed" in result["missing"]
    assert len(calls) == 3


@pytest.mark.parametrize("slow_source", ["indicator", "income"])
def test_independent_financial_source_deadlines_preserve_fast_facts_in_service(monkeypatch, tmp_path, slow_source):
    from product_analysis.service import Service
    from product_analysis.store import Store

    monkeypatch.setattr(facts, "OPTIONAL_READ_TIMEOUT_SECONDS", 0.015)
    cancelled = []

    async def fetch(path, params=None):
        kind = path.rsplit("/", 1)[-1]
        if kind == slow_source:
            try:
                await asyncio.sleep(0.2)
            finally:
                cancelled.append(kind)
        if kind == "cashflow":
            return {"items": [{"ts_code": "600570.SH", "end_date": "20260930", "ann_date": "20261030",
                               "report_type": "1", "n_cashflow_act": 0}]}
        if kind == "indicator":
            raise RuntimeError("optional indicator failed")
        return {"items": [{"ts_code": "600570.SH", "end_date": "20260930", "ann_date": "20261030",
                           "report_type": "1", "revenue": 10, "n_income": 2, "n_income_attr_p": 1}]}

    monkeypatch.setattr(facts, "fetch_json", fetch)
    service = Service(Store(tmp_path / "financial-deadline.sqlite"), module_loader=facts.load_module,
                      module_timeout=0.08)
    payload, _ = run(service._module(CN, "fundamentals"))
    assert payload["status"] == "partial"
    assert metrics(payload)["operating_cashflow"]["value"] == 0
    if slow_source == "indicator":
        assert metrics(payload)["revenue"]["value"] == 10
        assert "financial_indicator_timeout" in payload["missing"]
    else:
        assert "income_statement_timeout" in payload["missing"]
        assert "financial_indicator_request_failed" in payload["missing"]
    assert "module_timeout" not in payload["missing"]
    assert payload["limitations"]
    assert cancelled == [slow_source]


def test_foreign_reporting_currency_never_inherits_trading_currency(monkeypatch):
    stub(monkeypatch, {"items": [{"ts_code": "00700.HK", "end_date": "20260630", "basic_eps": 15,
        "operate_income_yoy": 10, "holder_profit_yoy": 20, "gross_profit_ratio": 50}]})
    result = run(facts.load_module(HK, "fundamentals"))
    assert "eps" not in metrics(result)
    assert "eps_reporting_currency" in result["missing"]
    stub(monkeypatch, {"items": [{"ts_code": "00700.HK", "end_date": "20260630", "basic_eps": 15, "currency": "CNY"}]})
    result = run(facts.load_module(HK, "fundamentals"))
    assert metrics(result)["eps"]["currency"] == "CNY"


def test_missing_nan_and_boolean_financials_are_not_zero_filled(monkeypatch):
    stub(monkeypatch, {"items": [{"end_date": "20260930", "roe": float("nan"), "roa": True, "eps": None}]})
    result = run(facts.load_module(CN, "fundamentals"))
    assert result["metrics"] == []
    assert {"roe", "roa", "eps"}.issubset(result["missing"])
    json.dumps(result, allow_nan=False)


def test_valuation_uses_daily_basic_units_and_does_not_load_full_page(monkeypatch):
    calls = stub(monkeypatch, {"items": [{"ts_code": "600570.SH", "trade_date": "20261102", "pe_ttm": 7.5,
        "pb": 1, "ps_ttm": 2, "dv_ttm": 3.2, "total_mv": 120, "circ_mv": 100, "turnover_rate": 0}]})
    result = run(facts.load_module(CN, "valuation"))
    assert result["status"] == "partial"  # The forecast endpoint has no records in this fixture.
    assert calls[0][0] == "/api/v1/tushare/stock/daily-basic"
    assert metrics(result)["market_cap"]["value"] == 1200000
    assert metrics(result)["market_cap"]["unit"] == "currency"
    assert metrics(result)["dividend_yield_ttm"]["value"] == 3.2
    assert metrics(result)["pe_ttm"]["period"] == "TTM"


def test_scaling_extreme_values_cannot_emit_non_finite_json(monkeypatch):
    stub(monkeypatch, {"items": [{"ts_code": "600570.SH", "trade_date": "20261102", "total_mv": 1e308}]})
    result = run(facts.load_module(CN, "valuation"))
    assert "market_cap" not in metrics(result)
    assert "market_cap" in result["missing"]
    json.dumps(result, allow_nan=False)


def test_foreign_forward_pe_has_no_invented_fiscal_year_and_no_fake_timestamp(monkeypatch):
    stub(monkeypatch, {"success": True, "symbol": "0700.HK", "trailing_pe": 20, "price_to_book": 4,
                       "forward_pe": 16, "market_cap": 1000, "currency": "HKD", "_cached": True})
    result = run(facts.load_module(HK, "valuation"))
    assert metrics(result)["forward_pe"]["period"] is None
    assert result["as_of"] is None
    assert result["status"] == "partial"
    assert any("预测财年" in note for note in result["limitations"])


@pytest.mark.parametrize("subject,symbol,currency", [(HK, "0700:HKG", "HKD"),
                                                     (HK, "0700:HKEX", "HKD"),
                                                     (US, "AAPL:NASDAQ", "USD")])
def test_google_web_quote_real_shape_keeps_verified_market_identity(monkeypatch, subject, symbol, currency):
    # Matches clients.web_quote_google.fetch_from_google_finance's public
    # projection. Google lacks both forecast PE and observation timestamps.
    payload = {"success": True, "symbol": symbol, "source": "google_finance",
               "price": 400, "prev_close": 390, "change_pct": 2.56, "currency": currency,
               "trailing_pe": 22, "market_cap": 1000000, "primary_exchange": "Listed exchange",
               "_missing_fields": ["forward_pe", "eps_forward", "n_analysts"]}
    stub(monkeypatch, payload)
    result = run(facts.load_module(subject, "valuation"))
    assert metrics(result)["pe_ttm"]["value"] == 22
    assert metrics(result)["market_cap"]["currency"] == currency
    assert "valuation_identity_mismatch" not in result["missing"]
    assert "valuation_observation_time" in result["missing"]
    assert result["as_of"] is None
    assert all(metric["as_of"] is None for metric in result["metrics"])
    assert result["status"] == "partial"


@pytest.mark.parametrize("subject,symbol", [(HK, "0700:NASDAQ"), (US, "AAPL:HKG"),
                                           (US, "AAPL:NYSE"), (US, "AAPL:UNKNOWN"),
                                           (HK, "0701:HKG"), (US, "MSFT:NASDAQ")])
def test_google_symbol_wrong_venue_market_or_code_is_rejected(monkeypatch, subject, symbol):
    stub(monkeypatch, {"success": True, "symbol": symbol, "trailing_pe": 22})
    result = run(facts.load_module(subject, "valuation"))
    assert result["metrics"] == []
    assert result["missing"] == ["valuation_identity_mismatch"]


def test_google_us_venue_does_not_reclassify_unknown_master_venue(monkeypatch):
    subject = {**US, "exchange": "NMS"}  # A verified master may use another vocabulary.
    stub(monkeypatch, {"success": True, "symbol": "AAPL:NASDAQ", "trailing_pe": 22})
    result = run(facts.load_module(subject, "valuation"))
    assert metrics(result)["pe_ttm"]["value"] == 22
    assert subject["exchange"] == "NMS"


@pytest.mark.parametrize("symbol,venue", [("IBM", "NYSE"), ("BTG", "AMEX")])
def test_google_recognises_explicit_us_venues_from_the_master(monkeypatch, symbol, venue):
    subject = {**US, "id": f"US:{symbol}", "symbol": symbol, "name": symbol, "exchange": venue}
    stub(monkeypatch, {"success": True, "symbol": f"{symbol}:{venue}", "trailing_pe": 22})
    result = run(facts.load_module(subject, "valuation"))
    assert metrics(result)["pe_ttm"]["value"] == 22
    assert result["as_of"] is None


def test_actual_consensus_schema_retains_years_and_unknown_observation_time(monkeypatch):
    basic = {"items": [{"ts_code": "600570.SH", "trade_date": "20261102", "pe_ttm": 30}]}
    forecast = {"code": "600570", "count": 3, "records": [
        {"year": 2026, "n_institutions": 13, "eps_min": 0.94, "eps_avg": 1.06, "eps_max": 1.15, "industry_avg": 1.13},
        {"year": 2027, "n_institutions": 13, "eps_avg": 1.54},
        {"year": 2028, "n_institutions": 12, "eps_avg": 2.15}]}
    calls = stub(monkeypatch, lambda path, params: forecast if path.endswith("eps-forecast") else basic)
    result = run(facts.load_module(CN, "valuation"))
    assert {item["forecast_year"] for item in result["items"]} == {2026, 2027, 2028}
    assert metrics(result)["consensus_eps_2028"]["period"] == "FY2028"
    assert metrics(result)["consensus_eps_2028"]["as_of"] is None
    assert metrics(result)["consensus_eps_2028"]["currency"] == "CNY"
    assert not any(key.startswith("forward_pe") for key in metrics(result))
    assert "forecast_observation_time" in result["missing"]
    assert "/api/v1/realtime/quotes" not in [path for path, _ in calls]  # No usable derived PE: save a call.


@pytest.mark.parametrize("slow_source", ["daily-basic", "eps-forecast"])
def test_slow_valuation_dependency_does_not_erase_independent_facts(monkeypatch, tmp_path, slow_source):
    from product_analysis.service import Service
    from product_analysis.store import Store

    monkeypatch.setattr(facts, "OPTIONAL_READ_TIMEOUT_SECONDS", 0.015)

    async def fetch(path, params=None):
        kind = path.rsplit("/", 1)[-1]
        if kind == slow_source:
            await asyncio.sleep(0.2)
        if kind == "eps-forecast":
            return {"code": "600570", "count": 1,
                    "records": [{"year": 2027, "n_institutions": 10, "eps_avg": 2}]}
        return {"items": [{"ts_code": "600570.SH", "trade_date": "20261102", "pe_ttm": 30, "pb": 1}]}

    monkeypatch.setattr(facts, "fetch_json", fetch)
    service = Service(Store(tmp_path / "valuation-deadline.sqlite"), module_loader=facts.load_module,
                      module_timeout=0.08)
    payload, _ = run(service._module(CN, "valuation"))
    assert payload["status"] == "partial"
    assert "module_timeout" not in payload["missing"]
    if slow_source == "daily-basic":
        assert metrics(payload)["consensus_eps_2027"]["value"] == 2
        assert metrics(payload)["consensus_eps_2027"]["as_of"] is None
        assert "daily_valuation_timeout" in payload["missing"]
        assert "forecast_observation_time" in payload["missing"]
    else:
        assert metrics(payload)["pe_ttm"]["value"] == 30
        assert metrics(payload)["pb"]["value"] == 1
        assert "eps_forecast_timeout" in payload["missing"]
    assert payload["limitations"]


@pytest.mark.parametrize("failure", ["timeout", "error"])
def test_optional_derived_quote_failure_preserves_valuation_and_eps(monkeypatch, tmp_path, failure):
    from product_analysis.service import Service
    from product_analysis.store import Store

    monkeypatch.setattr(facts, "OPTIONAL_READ_TIMEOUT_SECONDS", 0.015)
    monkeypatch.setattr(facts, "DERIVED_QUOTE_TIMEOUT_SECONDS", 0.015)

    async def fetch(path, params=None):
        if path.endswith("realtime/quotes"):
            if failure == "timeout":
                await asyncio.sleep(0.2)
            raise RuntimeError("quote unavailable")
        if path.endswith("eps-forecast"):
            return {"code": "600570", "as_of": "2026-11-03T09:00:00+08:00",
                    "records": [{"year": 2027, "n_institutions": 10, "eps_avg": 2}]}
        return {"items": [{"ts_code": "600570.SH", "trade_date": "20261102", "pe_ttm": 30, "pb": 1}]}

    monkeypatch.setattr(facts, "fetch_json", fetch)
    service = Service(Store(tmp_path / "derived-deadline.sqlite"), module_loader=facts.load_module,
                      module_timeout=0.08)
    payload, _ = run(service._module(CN, "valuation"))
    assert payload["status"] == "partial"
    assert metrics(payload)["pe_ttm"]["value"] == 30
    assert metrics(payload)["consensus_eps_2027"]["value"] == 2
    assert "forward_pe_2027" not in metrics(payload)
    assert "module_timeout" not in payload["missing"]
    assert ("forward_pe_quote_timeout" if failure == "timeout" else "forward_pe_quote_request_failed") in payload["missing"]


def test_request_scope_cleans_up_timed_out_shielded_source_tasks(monkeypatch, tmp_path):
    from product_analysis import loader
    from product_analysis.service import Service
    from product_analysis.store import Store

    monkeypatch.setattr(facts, "OPTIONAL_READ_TIMEOUT_SECONDS", 0.015)
    cancelled = []

    async def fetch(path, params=None):
        if path.endswith("/income"):
            try:
                await asyncio.sleep(0.2)
            finally:
                cancelled.append("income")
        if path.endswith("/cashflow"):
            return {"items": [{"ts_code": "600570.SH", "end_date": "20260930", "ann_date": "20261030",
                               "report_type": "1", "n_cashflow_act": 10}]}
        return {"items": [{"ts_code": "600570.SH", "end_date": "20260930", "ann_date": "20261030", "roe": 5}]}

    monkeypatch.setattr(loader, "_fetch_json", fetch)
    service = Service(Store(tmp_path / "cleanup-deadline.sqlite"), module_loader=facts.load_module, module_timeout=0.08)

    async def exercise():
        async with loader.request_scope() as usage:
            payload, _ = await service._module(CN, "fundamentals")
            assert metrics(payload)["roe"]["value"] == 5
            assert metrics(payload)["operating_cashflow"]["value"] == 10
            assert "income_statement_timeout" in payload["missing"]
        assert all(task.done() for task in usage._tasks.values())
        assert cancelled == ["income"]

    run(exercise())


def test_forward_pe_requires_verified_time_and_keeps_specific_fiscal_year(monkeypatch):
    def payload(path, params):
        if path.endswith("eps-forecast"):
            return {"code": "600570", "as_of": "2026-11-03T09:00:00+08:00",
                    "records": [{"year": 2028, "n_institutions": 10, "eps_avg": 2}]}
        if path.endswith("realtime/quotes"):
            return {"items": [{"symbol": "sh600570", "last": 60, "time": "20261103153000"}]}
        return {"items": [{"ts_code": "600570.SH", "trade_date": "20261102", "pe_ttm": 40}]}

    calls = stub(monkeypatch, payload)
    result = run(facts.load_module(CN, "valuation"))
    assert metrics(result)["forward_pe_2028"]["value"] == 30
    assert metrics(result)["forward_pe_2028"]["period"] == "FY2028"
    assert metrics(result)["forward_pe_2028"]["basis"]["forecast_as_of"] == "2026-11-03T09:00:00+08:00"
    assert "forward_pe_next_year" not in metrics(result)
    assert calls[-1] == ("/api/v1/realtime/quotes", {"symbols": "sh600570"})
    assert metrics(result)["pe_ttm"]["as_of"] == "2026-11-02"
    assert result["as_of"] == "2026-11-03T15:30:00"


@pytest.mark.parametrize("as_of", ["2026-11-03T16:00:00+08:00", "2026-11-03"])
def test_forecast_never_uses_a_price_from_before_its_observation(monkeypatch, as_of):
    def payload(path, params):
        if path.endswith("eps-forecast"):
            return {"code": "600570", "as_of": as_of, "records": [{"year": 2027, "n_institutions": 10, "eps_avg": 2}]}
        if path.endswith("realtime/quotes"):
            return {"items": [{"symbol": "sh600570", "last": 60, "time": "20261103153000"}]}
        return {"items": []}

    stub(monkeypatch, payload)
    result = run(facts.load_module(CN, "valuation"))
    assert not any(key.startswith("forward_pe") for key in metrics(result))


def test_forecast_parser_zero_fallback_and_conflicting_year_are_not_facts(monkeypatch):
    forecast = {"code": "600570", "records": [
        {"year": 2026, "n_institutions": 5, "eps_avg": 0},
        {"year": 2027, "n_institutions": 0, "eps_avg": 2},
        {"year": 2028, "n_institutions": 5, "eps_avg": 3},
        {"year": 2028, "n_institutions": 5, "eps_avg": 4}]}
    stub(monkeypatch, lambda path, params: forecast if path.endswith("eps-forecast") else {"items": []})
    result = run(facts.load_module(CN, "valuation"))
    assert not any(key.startswith("consensus_eps") for key in metrics(result))
    assert "forecast_year_conflict" in result["missing"]


def test_events_are_bounded_and_do_not_turn_empty_page_into_all_clear(monkeypatch):
    calls = stub(monkeypatch, {"records": []})
    result = run(facts.load_module(CN, "events"))
    assert result["status"] == "unavailable"
    assert result["items"] == []
    assert calls[0][1] == {"code": "600570", "page_size": 10, "page_num": 1}
    assert any("不代表没有" in note for note in result["limitations"])


def test_informational_limitations_do_not_make_healthy_modules_partial(monkeypatch):
    stub(monkeypatch, {"items": [{"symbol": "hk00700", "last": 400, "prev_close": 390,
        "open": 391, "high": 401, "low": 389, "change_percent": 2.56, "time": "20261103153000"}]})
    quote = run(facts.load_module(HK, "quote"))
    assert quote["status"] == "ok"
    assert quote["limitations"] == ["港股行情延迟 15 分钟。"]
    stub(monkeypatch, {"records": [{"title": "三季报", "date": "2026-10-30", "url": "https://example.org/report.pdf"}]})
    events = run(facts.load_module(CN, "events"))
    assert events["status"] == "ok"
    assert events["limitations"]  # One bounded page still has a scope note.


def test_unknown_or_invalid_dates_remain_quality_gaps(monkeypatch):
    stub(monkeypatch, {"records": [{"title": "公告", "date": "bad"}]})
    result = run(facts.load_module(CN, "events"))
    assert result["status"] == "partial"
    assert "announcement_dates" in result["missing"]
    stub(monkeypatch, {"items": [{"ts_code": "600570.SH", "end_date": "20260930", "ann_date": "bad", "holder_num": 90}]})
    result = run(facts.load_module(CN, "ownership"))
    assert result["status"] == "partial"
    assert "holder_disclosure_date" in result["missing"]


def test_ownership_uses_reported_holdernumber_instead_of_retired_xtick(monkeypatch):
    calls = stub(monkeypatch, {"items": [
        {"ts_code": "600570.SH", "end_date": "20260630", "ann_date": "20260830", "holder_num": 100},
        {"ts_code": "600570.SH", "end_date": "20260930", "ann_date": "20261030", "holder_num": 90}]})
    result = run(facts.load_module(CN, "ownership"))
    assert result["status"] == "ok"
    assert result.get("stale") is not True
    assert metrics(result)["shareholder_count"]["value"] == 90
    assert metrics(result)["shareholder_count"]["period"] == "2026-09-30"
    assert result["as_of"] == "2026-10-30"
    assert len(result["items"]) == 2
    assert calls == [("/api/v1/tushare/fina/holdernumber", {"ts_code": "600570.SH", "limit": 2})]


def test_technical_factors_keep_forward_adjusted_basis(monkeypatch):
    calls = stub(monkeypatch, {"items": [{"ts_code": "600570.SH", "trade_date": "20261102", "rsi_qfq_6": 55,
        "rsi_qfq_12": 52, "rsi_qfq_24": 50, "kdj_k_qfq": 30, "kdj_d_qfq": 40, "kdj_qfq": 10,
        "macd_dif_qfq": 0.1, "macd_dea_qfq": 0.2}]})
    result = run(facts.load_module(CN, "technicals"))
    assert calls[0][0] == "/api/v1/tushare/stock/quote/factor-pro"
    assert result["basis"] == "forward_adjusted"
    assert metrics(result)["rsi_6"]["value"] == 55


@pytest.mark.parametrize("subject", [HK, US])
@pytest.mark.parametrize("module", ["events", "ownership", "technicals", "specialty"])
def test_unsupported_modules_make_no_requests(monkeypatch, subject, module):
    calls = stub(monkeypatch, AssertionError("network must not run"))
    assert run(facts.load_module(subject, module))["status"] == "unsupported"
    assert calls == []


def specialty_payload(evidence, *, warnings=None):
    return {"ready": False, "has_evidence": True, "stock": {"symbol": "600570", "name": "恒生电子"},
            "data_date": "2026-11-02", "reason_code": "analysis_coverage_incomplete", "warnings": warnings or [],
            "completeness": {"status": "incomplete", "missing_sections": ["innovation"]},
            "sections": [{"key": "valuation", "warnings": ["coverage_not_verified_complete"], "evidence": evidence}]}


def tag_evidence(**extra):
    return {"dataset": "tag_stocks", "scope": "801159:20", "data_date": "2026-11-02", "evidence_ids": ["e1"],
            "semantic_status": "partial", "warnings": ["extended_units_unverified", "institution_period_conflict"],
            "metrics": {"price": 22, "pb": 0.8, "increase_ratio": 12, "forecast_profit_yoy": None},
            "theme_text": "金融科技", "field_schema": [
                {"key": "price", "unit_status": "verified", "unit": "CNY"},
                {"key": "pb", "unit_status": "verified", "unit": "multiple"},
                {"key": "increase_ratio", "unit_status": "unverified", "unit": None},
                {"key": "forecast_profit_yoy", "unit_status": "unverified", "unit": None}], **extra}


def test_partial_specialty_can_expose_independently_verified_fields_only(monkeypatch):
    calls = stub(monkeypatch, specialty_payload([tag_evidence()]))
    result = run(facts.load_module(CN, "specialty"))
    assert calls == [("/api/v1/kaipanla/stock-deep-analysis", {"symbol": "600570", "limit": 10})]
    assert result["status"] == "partial"
    assert result["analysis_ready"] is False
    assert set(metrics(result)) == {"specialty_price", "specialty_pb"}
    assert result["items"] == [{"kind": "observed_theme", "text": "金融科技", "as_of": "2026-11-02"}]
    assert "analysis_coverage_incomplete" in result["missing"]
    assert result["coverage"]["missing_sections"] == ["innovation"]


def test_specialty_auction_is_a_dated_window_not_a_current_quote(monkeypatch):
    evidence = {"dataset": "auction", "scope": "600570", "data_date": "2026-11-02", "evidence_ids": ["e1"],
                "auction": {"min_price": 22, "max_price": 23, "record_count": 66,
                            "first_label": "09:15", "last_label": "09:25"}}
    stub(monkeypatch, specialty_payload([evidence]))
    result = run(facts.load_module(CN, "specialty"))
    assert set(metrics(result)) == {"auction_min_price", "auction_max_price"}
    assert metrics(result)["auction_min_price"]["as_of"] == "2026-11-02T09:25:00+08:00"
    assert metrics(result)["auction_min_price"]["currency"] == "CNY"
    assert result["analysis_ready"] is False


@pytest.mark.parametrize("patch", [{"data_date": "2026-10-30"}, {"evidence_ids": []},
                                   {"warnings": ["cache_expired"]}, {"warnings": ["last_attempt_failed_using_snapshot"]}])
def test_unsafe_specialty_evidence_never_leaks_as_research_metrics(monkeypatch, patch):
    stub(monkeypatch, specialty_payload([tag_evidence(**patch)]))
    result = run(facts.load_module(CN, "specialty"))
    assert result["metrics"] == []
    assert result["items"] == []


def test_specialty_conflicting_stock_identity_blocks_even_safe_values(monkeypatch):
    stub(monkeypatch, specialty_payload([tag_evidence()], warnings=["stock_name_conflict"]))
    result = run(facts.load_module(CN, "specialty"))
    assert result["metrics"] == []
    assert "specialty_stock_name_conflict" in result["missing"]


def test_specialty_missing_rows_do_not_synthesize_zero_features(monkeypatch):
    stub(monkeypatch, specialty_payload([]))
    result = run(facts.load_module(CN, "specialty"))
    assert result["metrics"] == []
    assert result["analysis_ready"] is False
    assert "verified_specialty_facts" in result["missing"]


def test_exception_payload_never_exposes_provider_credentials(monkeypatch):
    stub(monkeypatch, RuntimeError("http://source/?token=SECRET"))
    result = run(facts.load_module(CN, "quote"))
    assert result["status"] == "error"
    assert "SECRET" not in json.dumps(result)
    assert "atomic_request_failed" in result["missing"]
