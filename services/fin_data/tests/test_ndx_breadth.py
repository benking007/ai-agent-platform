"""NDX breadth: local MA200 first, Yahoo timeout/budget, no stale success."""

from __future__ import annotations

import asyncio
import json
import time
from datetime import date, datetime, timedelta, timezone

from fastapi.responses import JSONResponse


def _fresh_row(ticker: str, *, source: str = "mirror_us_daily", as_of: str = "2026-10-06") -> dict:
    return {
        "ticker": ticker,
        "current_price": 120.0,
        "ma200": 100.0,
        "latest_close_date": as_of,
        "source": source,
    }


def _holdings(tickers: list[str]) -> dict:
    return {
        "success": True,
        "date": "2026-07-30",
        "total_holdings": len(tickers),
        "stocks": [
            {"ticker": ticker, "name": ticker, "weight": float(len(tickers) - idx)}
            for idx, ticker in enumerate(tickers)
        ],
        "source": "qqq_etf",
    }


def _freeze_today(monkeypatch, module) -> None:
    frozen = datetime(2026, 10, 7, 8, 0, tzinfo=timezone(timedelta(hours=8)))
    monkeypatch.setattr(module, "_now_bj", lambda: frozen)
    monkeypatch.setattr(module, "_SPY_BREADTH_CACHE", {})


def test_chart_timeout_is_a_single_budget_not_stacked_retries(monkeypatch):
    from clients import yahoo_finance_client

    calls = {"n": 0}

    class FakeClient:
        def __init__(self, *_args, **_kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

        async def get(self, *_args, **_kwargs):
            calls["n"] += 1
            await asyncio.sleep(30)
            raise AssertionError("request should have been cancelled")

    monkeypatch.setattr(yahoo_finance_client, "_curl_requests", None)
    monkeypatch.setattr(yahoo_finance_client, "_cache_get", lambda *_a, **_k: None)
    monkeypatch.setattr(yahoo_finance_client, "_cache_put", lambda *_a, **_k: None)
    monkeypatch.setattr(yahoo_finance_client, "_last_request_time", 0.0)
    monkeypatch.setattr(yahoo_finance_client.httpx, "AsyncClient", FakeClient)

    started = time.monotonic()
    out = asyncio.run(yahoo_finance_client.fetch_quote("AAPL", range="1d", timeout=0.35, max_attempts=2))
    elapsed = time.monotonic() - started

    assert out["success"] is False
    assert "timeout" in str(out.get("error"))
    assert calls["n"] == 1
    assert elapsed < 1.2


def test_chart_http_errors_do_not_retry_three_times_per_transport(monkeypatch):
    from clients import yahoo_finance_client

    calls = {"n": 0}

    class FakeResponse:
        status_code = 503

        def json(self):
            return {}

    class FakeClient:
        def __init__(self, *_args, **_kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

        async def get(self, *_args, **_kwargs):
            calls["n"] += 1
            return FakeResponse()

    monkeypatch.setattr(yahoo_finance_client, "_curl_requests", None)
    monkeypatch.setattr(yahoo_finance_client, "_cache_get", lambda *_a, **_k: None)
    monkeypatch.setattr(yahoo_finance_client, "_cache_put", lambda *_a, **_k: None)
    monkeypatch.setattr(yahoo_finance_client, "_last_request_time", 0.0)
    monkeypatch.setattr(yahoo_finance_client.httpx, "AsyncClient", FakeClient)

    out = asyncio.run(
        yahoo_finance_client.fetch_quote(
            "MSFT",
            range="5d",
            timeout=2.0,
            max_attempts=2,
            respect_throttle=False,
        )
    )
    assert out["success"] is False
    assert calls["n"] == 2
    assert "http_503" in str(out.get("error"))


def test_yahoo_batch_stops_at_budget(monkeypatch):
    from clients import spy_holdings_client

    async def slow_quote(*_args, **_kwargs):
        await asyncio.sleep(5)
        return {"success": False, "error": "slow"}

    monkeypatch.setattr(spy_holdings_client, "fetch_quote", slow_quote)
    monkeypatch.setattr(spy_holdings_client, "_MA200_CACHE", {})
    holdings = _holdings([f"T{i}" for i in range(6)])
    started = time.monotonic()
    stats: dict = {}
    rows = asyncio.run(
        spy_holdings_client.fetch_spy_ma200_data(
            holdings,
            limit=6,
            concurrency=2,
            timeout=5.0,
            budget_sec=0.4,
            progress=True,
            stats=stats,
        )
    )
    elapsed = time.monotonic() - started
    assert rows == {}
    assert stats["budget_exhausted"] is True
    assert stats["requested"] == 6
    assert elapsed < 1.5


def test_mirror_rows_compute_ma200_without_yahoo(monkeypatch):
    import composite_routes.us_temperature as us_temperature

    captured: dict = {}

    def fake_fetchall(sql, params):
        captured["sql"] = sql
        captured["params"] = params
        start = date(2025, 12, 1)
        rows = []
        for i in range(220):
            day = start + timedelta(days=i)
            rows.append({"ts_code": "AAPL", "trade_date": day.strftime("%Y%m%d"), "close": 100.0 + i})
        rows.append({"ts_code": "BRK-B", "trade_date": "20261006", "close": 300.0})
        return rows

    _freeze_today(monkeypatch, us_temperature)
    monkeypatch.setattr(us_temperature, "_db_fetchall", fake_fetchall)
    out = us_temperature._load_mirror_ma200(["AAPL", "BRK.B", "MSFT"])
    assert "mirror_us_daily" in captured["sql"]
    assert "BRK.B" in captured["params"]
    assert "BRK-B" in captured["params"]
    assert "AAPL" in out
    assert out["AAPL"]["latest_close_date"] == "2026-07-08"
    assert out["AAPL"]["bar_count"] == 220
    assert "MSFT" not in out
    assert "BRK.B" not in out


def test_ndx_breadth_prefers_local_and_reuses_fresh_members(monkeypatch):
    import composite_routes.us_temperature as us_temperature

    tickers = [f"T{i:02d}" for i in range(40)]
    yahoo_calls: list[list[str]] = []
    member_writes: list[dict] = []

    async def fake_holdings():
        return _holdings(tickers)

    def fake_local(names):
        return {name: _fresh_row(name) for name in names if name != "T39"}

    def fake_members(_index, names):
        if "T39" in names:
            return {"T39": _fresh_row("T39", source="yahoo_finance")}
        return {}

    async def fake_yahoo(*_args, **_kwargs):
        yahoo_calls.append(["unexpected"])
        return {}

    _freeze_today(monkeypatch, us_temperature)
    monkeypatch.setattr(us_temperature, "_fetch_qqq_holdings", fake_holdings)
    monkeypatch.setattr(us_temperature, "_load_mirror_ma200", fake_local)
    monkeypatch.setattr(us_temperature, "_read_breadth_members", fake_members)
    monkeypatch.setattr(us_temperature, "_write_breadth_members", lambda _index, rows: member_writes.append(rows))
    monkeypatch.setattr(us_temperature, "fetch_spy_ma200_data", fake_yahoo)

    payload = asyncio.run(us_temperature._fetch_qqq_breadth_factor_cached(limit=40, force=True))
    assert yahoo_calls == []
    assert payload["success"] is True
    assert payload["date"] == "2026-10-06"
    assert payload["sample_count"] == 40
    assert payload["above_200dma_pct"] == 100.0
    assert "mirror_us_daily" in payload["source"]
    assert "member_cache" in payload["source"]
    assert "qqq_etf" in payload["source"]
    assert "T39" not in member_writes[0]
    assert len(member_writes[0]) == 39


def test_ndx_breadth_yahoo_only_for_names_missing_locally(monkeypatch):
    import composite_routes.us_temperature as us_temperature

    tickers = [f"T{i:02d}" for i in range(40)]
    seen: list[list[str]] = []

    async def fake_holdings():
        return _holdings(tickers)

    async def fake_yahoo(holdings, **kwargs):
        names = [row["ticker"] for row in holdings["stocks"]]
        seen.append(names)
        assert kwargs["budget_sec"] == us_temperature.BREADTH_YAHOO_BUDGET_SEC
        assert kwargs["max_attempts"] == 1
        assert kwargs["retry_429"] is False
        return {name: _fresh_row(name, source="yahoo_finance") for name in names}

    _freeze_today(monkeypatch, us_temperature)
    monkeypatch.setattr(us_temperature, "_fetch_qqq_holdings", fake_holdings)
    monkeypatch.setattr(
        us_temperature,
        "_load_mirror_ma200",
        lambda names: {name: _fresh_row(name) for name in names if name != "T39"},
    )
    monkeypatch.setattr(us_temperature, "_read_breadth_members", lambda *_a, **_k: {})
    monkeypatch.setattr(us_temperature, "_write_breadth_members", lambda *_a, **_k: None)
    monkeypatch.setattr(us_temperature, "fetch_spy_ma200_data", fake_yahoo)

    payload = asyncio.run(us_temperature._fetch_qqq_breadth_factor_cached(limit=40, force=True))
    assert seen == [["T39"]]
    assert payload["success"] is True
    assert payload["ma200_stats"]["local"] == 39
    assert payload["ma200_stats"]["yahoo"] == 1
    assert "yahoo_finance" in payload["source"]


def test_ndx_partial_sample_above_minimum_is_success(monkeypatch):
    import composite_routes.us_temperature as us_temperature

    tickers = [f"T{i:02d}" for i in range(40)]
    local_names = set(tickers[:35])

    async def fake_holdings():
        return _holdings(tickers)

    async def fake_yahoo(holdings, **_kwargs):
        assert holdings["stocks"]
        return {}

    _freeze_today(monkeypatch, us_temperature)
    monkeypatch.setattr(us_temperature, "_fetch_qqq_holdings", fake_holdings)
    monkeypatch.setattr(
        us_temperature,
        "_load_mirror_ma200",
        lambda names: {name: _fresh_row(name) for name in names if name in local_names},
    )
    monkeypatch.setattr(us_temperature, "_read_breadth_members", lambda *_a, **_k: {})
    monkeypatch.setattr(us_temperature, "_write_breadth_members", lambda *_a, **_k: None)
    monkeypatch.setattr(us_temperature, "fetch_spy_ma200_data", fake_yahoo)

    payload = asyncio.run(
        us_temperature._fetch_qqq_breadth_factor_cached(limit=40, force=True, budget_sec=0.2)
    )
    assert payload["success"] is True
    assert payload["partial"] is True
    assert payload["sample_count"] == 35
    assert payload["date"] == "2026-10-06"


def test_stale_member_cache_is_not_a_successful_breadth(monkeypatch):
    import composite_routes.us_temperature as us_temperature

    tickers = [f"T{i:02d}" for i in range(40)]

    async def fake_holdings():
        return _holdings(tickers)

    async def fake_yahoo(*_args, **_kwargs):
        return {tickers[0]: _fresh_row(tickers[0], as_of="2026-07-30", source="yahoo_finance")}

    _freeze_today(monkeypatch, us_temperature)
    monkeypatch.setattr(us_temperature, "_fetch_qqq_holdings", fake_holdings)
    monkeypatch.setattr(us_temperature, "_load_mirror_ma200", lambda _names: {})
    monkeypatch.setattr(
        us_temperature,
        "_read_breadth_members",
        lambda _index, names: {name: _fresh_row(name, as_of="2026-07-30") for name in names},
    )
    monkeypatch.setattr(us_temperature, "_write_breadth_members", lambda *_a, **_k: None)
    monkeypatch.setattr(us_temperature, "fetch_spy_ma200_data", fake_yahoo)

    payload = asyncio.run(us_temperature._fetch_qqq_breadth_factor_cached(limit=40, force=True))
    assert payload["success"] is False
    assert payload["error"] in {"ndx_breadth_unverified", "ndx_breadth_budget_exhausted"}
    assert us_temperature._ndx_breadth_verified(payload, "2026-10-06") is False
    assert us_temperature._ndx_breadth_verified(
        {
            "success": True,
            "date": "2026-07-30",
            "sample_count": 100,
            "source": "qqq_etf+yahoo_finance:holding_ma200",
        },
        "2026-10-06",
    ) is False


def test_assemble_refuses_unverified_ndx_breadth(monkeypatch):
    import composite_routes.us_temperature as us_temperature

    history = []
    start = date(2026, 9, 28) - timedelta(days=29)
    for i in range(30):
        close = 10000.0 + i
        history.append(
            {
                "date": (start + timedelta(days=i)).isoformat(),
                "open": close,
                "high": close,
                "low": close,
                "close": close,
                "volume": 1,
            }
        )
    vix_history = []
    for i in range(30):
        close = 18.0 + i * 0.01
        day = date(2026, 9, 7) + timedelta(days=i)
        vix_history.append(
            {"date": day.isoformat(), "open": close, "high": close, "low": close, "close": close, "volume": 1}
        )
    written: list[dict] = []

    async def fake_fetch(symbol, *, range_value, interval="1d", ttl_sec=60, timeout=8.0):
        del interval, ttl_sec, timeout
        if symbol == "^NDX" and range_value == "10y":
            return {"success": True, "history": history}
        if symbol == "^NDX" and range_value == "1d":
            return {"success": True, "price": history[-1]["close"], "previous_close": history[-2]["close"]}
        if symbol == "^VIX" and range_value == "5y":
            return {"success": True, "history": vix_history, "source": "yahoo_finance:VIX_5y"}
        if symbol == "^VIX" and range_value == "1d":
            return {"success": True, "price": vix_history[-1]["close"], "previous_close": vix_history[-2]["close"]}
        return {"success": False, "error": "unexpected"}

    async def fake_breadth(*_args, **_kwargs):
        return {
            "success": False,
            "error": "ndx_breadth_unverified",
            "date": "2026-07-30",
            "sample_count": 0,
            "source": "qqq_etf+yahoo_finance:holding_ma200",
        }

    async def fake_empty(**_kwargs):
        return {"success": False, "error": "unused"}

    monkeypatch.setattr(us_temperature, "_fetch_yahoo_cached", fake_fetch)
    monkeypatch.setattr(us_temperature, "_fetch_vix_fred_cached", fake_empty)
    monkeypatch.setattr(us_temperature, "_fetch_credit_spreads_cached", fake_empty)
    monkeypatch.setattr(us_temperature, "_fetch_safe_asset_fred_cached", fake_empty)
    monkeypatch.setattr(us_temperature, "_fetch_pcr_cached", fake_empty)
    monkeypatch.setattr(us_temperature, "_get_breadth_factor_read_through", fake_breadth)
    monkeypatch.setattr(us_temperature, "_fetch_qqq_pe_proxy_cached", fake_empty)
    monkeypatch.setattr(us_temperature, "_load_mirror_proxy_bars", lambda *_a, **_k: [])
    monkeypatch.setattr(us_temperature, "_read_vix_percentile", lambda *_a, **_k: None)
    monkeypatch.setattr(us_temperature, "_write_vix_percentile", lambda *_a, **_k: None)
    monkeypatch.setattr(us_temperature, "_write_temperature_snapshot", lambda payload: written.append(payload))
    monkeypatch.setattr(us_temperature, "_cache_put", lambda *_a, **_k: None)
    monkeypatch.setattr(us_temperature, "temperature_cache_table_counts", lambda: {})

    response = asyncio.run(us_temperature._assemble_snapshot("NDX"))
    assert isinstance(response, JSONResponse)
    assert response.status_code == 503
    body = json.loads(response.body.decode("utf-8"))
    assert body["error"] == "us_temperature_breadth_stale"
    assert "ndx_breadth_stale_unverified" in body["detail"]

    result = asyncio.run(us_temperature.refresh_temperature_cache(["NDX"], force=True))
    assert result["ok"] is False
    assert written == []
    assert "ndx_breadth_stale_unverified" in result["warnings"]


def test_backfill_dry_run_does_not_write(monkeypatch):
    import composite_routes.us_temperature as us_temperature
    from scripts import backfill_ndx_breadth

    snapshot_writes: list[dict] = []
    member_writes: list[dict] = []
    tickers = [f"T{i:02d}" for i in range(40)]

    async def fake_holdings():
        return _holdings(tickers)

    _freeze_today(monkeypatch, us_temperature)
    monkeypatch.setattr(us_temperature, "_fetch_qqq_holdings", fake_holdings)
    monkeypatch.setattr(
        us_temperature,
        "_load_mirror_ma200",
        lambda names: {name: _fresh_row(name) for name in names},
    )
    monkeypatch.setattr(us_temperature, "_read_breadth_members", lambda *_a, **_k: {})
    monkeypatch.setattr(us_temperature, "_write_breadth_members", lambda _i, rows: member_writes.append(rows))
    monkeypatch.setattr(us_temperature, "_write_breadth_snapshot", lambda *_a, **_k: snapshot_writes.append({}))
    monkeypatch.setattr(us_temperature, "fetch_spy_ma200_data", lambda *_a, **_k: (_ for _ in ()).throw(AssertionError("yahoo")))

    result = asyncio.run(us_temperature.refresh_ndx_breadth(dry_run=True, budget_sec=1))
    assert result["ok"] is True
    assert result["dry_run"] is True
    assert result["date"] == "2026-10-06"
    assert result["sample_count"] == 40
    assert snapshot_writes == []
    assert member_writes == []

    code = backfill_ndx_breadth.main(["--dry-run", "--budget-sec", "1"])
    assert code == 0
    assert snapshot_writes == []
