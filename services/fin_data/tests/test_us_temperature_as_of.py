"""美股温度快照 date 与陈旧 Yahoo 指数序列。"""

from __future__ import annotations

import asyncio
import json
from datetime import date, timedelta

from fastapi.responses import JSONResponse


def _bars(end: date, days: int, *, start_close: float) -> list[dict]:
    start = end - timedelta(days=days - 1)
    rows = []
    for i in range(days):
        close = start_close + i
        rows.append(
            {
                "date": (start + timedelta(days=i)).isoformat(),
                "open": close,
                "high": close,
                "low": close,
                "close": close,
                "volume": 1000,
            }
        )
    return rows


def test_snapshot_date_is_index_history_not_source_map_max():
    import composite_routes.us_temperature as us_temperature

    history = _bars(date(2026, 9, 28), 3, start_close=100.0)
    assert us_temperature._history_source_as_of(us_temperature._clean_history(history)) == "2026-09-28"

    mapped = us_temperature._collect_source_as_of_map(
        {
            "trend": {
                "source": "yahoo_finance:SPX_10y_daily",
                "sourceAsOf": "2026-09-28",
            },
            "breadth": {
                "source": "spy_etf+yahoo_finance:top_weight_ma200",
                "sourceAsOf": "2026-10-05",
            },
        },
        {"components": []},
    )
    # source_as_of_map 对同一 source root 取最大日期。SPX 的 yahoo 可以被
    # 宽度持仓日拉到 10-05，但快照 date 仍只看指数序列最后一根。
    assert mapped["yahoo_finance"] == "2026-10-05"
    assert mapped["spy_etf"] == "2026-10-05"


def test_proxy_returns_extend_index_without_using_etf_price():
    import composite_routes.us_temperature as us_temperature

    history = _bars(date(2026, 9, 28), 5, start_close=5000.0)
    last_index = history[-1]["close"]
    extended, meta = us_temperature._extend_index_history_from_proxy(
        history,
        [
            {"trade_date": "20260928", "close": 500.0},
            {"trade_date": "20261002", "close": 510.0},
            {"date": "2026-10-06", "close": 520.0},
        ],
    )
    assert meta["extended"] is True
    assert meta["anchor_date"] == "2026-09-28"
    assert meta["proxy_as_of"] == "2026-10-06"
    assert extended[-1]["date"] == "2026-10-06"
    assert extended[-2]["date"] == "2026-10-02"
    assert extended[-1]["close"] == last_index * (520.0 / 500.0)
    assert extended[-1]["close"] != 520.0
    assert history[-1]["date"] == "2026-09-28"


def test_stale_anchor_does_not_extend():
    import composite_routes.us_temperature as us_temperature

    history = _bars(date(2026, 9, 28), 3, start_close=100.0)
    extended, meta = us_temperature._extend_index_history_from_proxy(
        history,
        [
            {"trade_date": "20260901", "close": 400.0},
            {"trade_date": "20261006", "close": 420.0},
        ],
    )
    assert meta["extended"] is False
    assert meta["proxy_as_of"] == "2026-10-06"
    assert extended[-1]["date"] == "2026-09-28"


def test_refresh_blocks_when_index_stays_behind_mirror_or_stale_is_unverified():
    import composite_routes.us_temperature as us_temperature

    warnings, blocked = us_temperature._index_series_refresh_problem(
        resolved_as_of="2026-09-28",
        proxy_as_of="2026-10-06",
        yahoo_stale=False,
        extended=False,
    )
    assert blocked is True
    assert "index_as_of_behind_mirror_us_daily" in warnings

    warnings, blocked = us_temperature._index_series_refresh_problem(
        resolved_as_of="2026-09-28",
        proxy_as_of=None,
        yahoo_stale=True,
        extended=False,
    )
    assert blocked is True
    assert "yahoo_index_history_stale_unverified" in warnings

    warnings, blocked = us_temperature._index_series_refresh_problem(
        resolved_as_of="2026-10-06",
        proxy_as_of="2026-10-06",
        yahoo_stale=True,
        extended=True,
    )
    assert blocked is False
    assert warnings == [
        "yahoo_index_history_stale",
        "index_history_extended_from_mirror_us_daily",
    ]


def test_fetch_yahoo_cached_does_not_store_stale_success(monkeypatch):
    import composite_routes.us_temperature as us_temperature

    cache: dict = {}
    monkeypatch.setattr(us_temperature, "_HISTORY_CACHE", cache)

    async def fake_quote(*_args, **_kwargs):
        return {
            "success": True,
            "price": 1.0,
            "_stale": True,
            "history": [{"date": "2026-09-28", "close": 1.0}],
        }

    monkeypatch.setattr(us_temperature, "fetch_quote", fake_quote)
    out = asyncio.run(us_temperature._fetch_yahoo_cached("^NDX", range_value="10y", ttl_sec=60))
    assert out["_stale"] is True
    assert cache == {}


def test_assemble_extends_stale_ndx_history_from_qqq(monkeypatch):
    import composite_routes.us_temperature as us_temperature

    history = _bars(date(2026, 9, 28), 200, start_close=10000.0)
    last_index = history[-1]["close"]
    vix_history = _bars(date(2026, 10, 6), 200, start_close=20.0)
    written = []

    async def fake_fetch(symbol, *, range_value, interval="1d", ttl_sec=60, timeout=8.0):
        del interval, ttl_sec, timeout
        if symbol == "^NDX" and range_value == "10y":
            return {"success": True, "_stale": True, "history": history}
        if symbol == "^NDX" and range_value == "1d":
            return {
                "success": True,
                "_stale": True,
                "price": 1.0,
                "previous_close": 1.0,
            }
        if symbol == "^VIX" and range_value == "5y":
            return {"success": True, "history": vix_history, "source": "yahoo_finance:VIX_5y"}
        if symbol == "^VIX" and range_value == "1d":
            return {"success": True, "price": vix_history[-1]["close"], "previous_close": vix_history[-2]["close"]}
        return {"success": False, "error": "unexpected"}

    async def fake_vix_fred(*, limit=1260, ttl_sec=60, timeout=8.0):
        del limit, ttl_sec, timeout
        return {"success": False, "error": "use_vix_history"}

    async def fake_empty(**_kwargs):
        return {"success": False, "error": "unused"}

    async def fake_breadth(*_args, **_kwargs):
        return {
            "success": True,
            "date": "2026-10-06",
            "breadth": 0.5,
            "above_200dma_pct": 50.0,
            "sample_count": 80,
            "source": "qqq_etf+yahoo_finance:holding_ma200",
            "quality": "A-",
        }

    async def fake_danjuan(*_args, **_kwargs):
        return {"success": False, "error": "unused"}

    monkeypatch.setattr(us_temperature, "_fetch_yahoo_cached", fake_fetch)
    monkeypatch.setattr(us_temperature, "_fetch_vix_fred_cached", fake_vix_fred)
    monkeypatch.setattr(us_temperature, "_fetch_credit_spreads_cached", fake_empty)
    monkeypatch.setattr(us_temperature, "_fetch_safe_asset_fred_cached", fake_empty)
    monkeypatch.setattr(us_temperature, "_fetch_pcr_cached", fake_empty)
    monkeypatch.setattr(us_temperature, "_get_breadth_factor_read_through", fake_breadth)
    monkeypatch.setattr(us_temperature, "_fetch_qqq_pe_proxy_cached", fake_danjuan)
    monkeypatch.setattr(
        us_temperature,
        "_load_mirror_proxy_bars",
        lambda index_key, index_as_of: [
            {"trade_date": "20260928", "close": 400.0},
            {"trade_date": "20261006", "close": 440.0},
        ]
        if index_key == "NDX" and index_as_of == "2026-09-28"
        else [],
    )
    monkeypatch.setattr(us_temperature, "_read_vix_percentile", lambda *_a, **_k: None)
    monkeypatch.setattr(us_temperature, "_write_vix_percentile", lambda *_a, **_k: None)

    response = asyncio.run(us_temperature._assemble_snapshot("NDX"))
    assert not isinstance(response, JSONResponse)
    assert response["date"] == "2026-10-06"
    assert response["indexHistory"]["yahooAsOf"] == "2026-09-28"
    assert response["indexHistory"]["extended"] is True
    assert response["factors"]["trend"]["sourceAsOf"] == "2026-10-06"
    assert "mirror_us_daily:QQQ" in response["factors"]["trend"]["source"]
    assert response["factors"]["drawdown"]["raw"]["current_price"] != 440.0
    expected = last_index * (440.0 / 400.0)
    assert response["level"] == round(expected, 2)
    assert response["sourceAsOfMap"]["yahoo_finance"] == "2026-10-06"
    assert response["sourceAsOfMap"]["mirror_us_daily"] == "2026-10-06"
    assert "yahoo_index_history_stale" in response["indexHistory"]["warnings"]

    monkeypatch.setattr(us_temperature, "_write_temperature_snapshot", lambda payload: written.append(payload))
    monkeypatch.setattr(us_temperature, "_cache_put", lambda *_a, **_k: None)
    monkeypatch.setattr(us_temperature, "temperature_cache_table_counts", lambda: {})
    result = asyncio.run(us_temperature.refresh_temperature_cache(["NDX"], force=True))
    assert result["ok"] is True
    assert result["results"]["NDX"]["date"] == "2026-10-06"
    assert "yahoo_index_history_stale" in result["warnings"]
    assert written[0]["date"] == "2026-10-06"


def test_assemble_stale_yahoo_without_mirror_is_failure_and_not_written(monkeypatch):
    import composite_routes.us_temperature as us_temperature

    history = _bars(date(2026, 9, 28), 30, start_close=4000.0)
    vix_history = _bars(date(2026, 10, 5), 30, start_close=18.0)
    written = []

    async def fake_fetch(symbol, *, range_value, interval="1d", ttl_sec=60, timeout=8.0):
        del interval, ttl_sec, timeout
        if range_value == "10y":
            return {"success": True, "_stale": True, "history": history, "price": history[-1]["close"]}
        if range_value == "5y":
            return {"success": True, "history": vix_history}
        if symbol == "^GSPC":
            return {"success": True, "_stale": True, "price": 1.0, "previous_close": 1.0}
        return {"success": True, "price": vix_history[-1]["close"], "previous_close": vix_history[-2]["close"]}

    async def fake_vix_fred(*, limit=1260, ttl_sec=60, timeout=8.0):
        del limit, ttl_sec, timeout
        return {"success": False, "error": "use_vix_history"}

    async def fake_empty(*_args, **_kwargs):
        return {"success": False, "error": "unused"}

    monkeypatch.setattr(us_temperature, "_fetch_yahoo_cached", fake_fetch)
    monkeypatch.setattr(us_temperature, "_fetch_vix_fred_cached", fake_vix_fred)
    monkeypatch.setattr(us_temperature, "_fetch_credit_spreads_cached", fake_empty)
    monkeypatch.setattr(us_temperature, "_fetch_safe_asset_fred_cached", fake_empty)
    monkeypatch.setattr(us_temperature, "_fetch_pcr_cached", fake_empty)
    monkeypatch.setattr(us_temperature, "_get_breadth_factor_read_through", fake_empty)
    monkeypatch.setattr(us_temperature, "_load_mirror_proxy_bars", lambda *_a, **_k: [])
    monkeypatch.setattr(us_temperature, "_write_temperature_snapshot", lambda payload: written.append(payload))
    monkeypatch.setattr(us_temperature, "_cache_put", lambda *_a, **_k: None)
    monkeypatch.setattr(us_temperature, "temperature_cache_table_counts", lambda: {})

    response = asyncio.run(us_temperature._assemble_snapshot("SPX"))
    assert isinstance(response, JSONResponse)
    assert response.status_code == 503
    body = json.loads(response.body.decode("utf-8"))
    assert body["error"] == "us_temperature_index_history_stale"
    assert body["date"] == "2026-09-28"
    assert "yahoo_index_history_stale_unverified" in body["detail"]

    result = asyncio.run(us_temperature.refresh_temperature_cache(["SPX"], force=True))
    assert result["ok"] is False
    assert result["results"]["SPX"]["ok"] is False
    assert written == []
    assert "yahoo_index_history_stale_unverified" in result["warnings"]


def test_temperature_cron_runs_after_us_daily_and_fails_on_stale():
    from cron.cron_store import BUILTIN_CRON_TASKS, SOURCE_COMMANDS
    from jobs.sync_definitions import SYNC_DEFINITIONS

    task = BUILTIN_CRON_TASKS["us_temperature_daily_snapshot"]
    assert task["cron_expr"] == "30 13 * * 1-5"
    assert task["enabled"] == 1
    command = "\n".join(str(part) for part in SOURCE_COMMANDS["us_temperature_daily_snapshot"])
    assert "-u" in SOURCE_COMMANDS["us_temperature_daily_snapshot"]
    assert "sys.exit(0 if isinstance(result, dict) and result.get('ok') else 1)" in command

    us_daily = next(item for item in SYNC_DEFINITIONS if item.key == "us_daily")
    assert us_daily.cron_expr == "0 10 * * 1-5"
