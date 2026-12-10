"""Market contract tests: no network, no production account or model calls."""

import unittest
from datetime import date, timedelta
from unittest.mock import AsyncMock, patch, MagicMock

from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from app import instrument_detail as api
from app.auth import get_current_user


class InstrumentDetailTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.app = FastAPI()
        self.app.include_router(api.router)
        self.app.dependency_overrides[get_current_user] = lambda: {"id": 123}
        self.client = TestClient(self.app)

    def get(self, section, symbol="600036", **params):
        return self.client.get(
            "/api/instruments/" + section, params={"symbol": symbol, **params}
        )

    def test_all_sections_require_auth_and_invalid_identifiers_never_reach_upstream(
        self,
    ):
        with patch.object(api, "_proxy_get", new_callable=AsyncMock) as fetch:
            for symbol in [
                "../../config",
                "https://example.com",
                "AAPL;echo",
                "600036,600519",
            ]:
                self.assertEqual(self.get("detail", symbol).status_code, 422)
            self.assertEqual(self.get("detail", "AAPL", type="script").status_code, 422)
            fetch.assert_not_called()
        app = FastAPI()
        app.include_router(api.router)
        client = TestClient(app)
        for section in ["detail", "quote", "history", "membership"]:
            self.assertIn(
                client.get(
                    "/api/instruments/" + section, params={"symbol": "600036"}
                ).status_code,
                [401, 403],
            )

    def test_identity_retains_class_and_does_not_guess_us_venue(self):
        us = api.identity("BRK.B", "us", "", "")
        self.assertEqual(us.normalized_code, "BRK.B")
        self.assertEqual(us.exchange, "")
        self.assertEqual(
            api.identity("000001", "fund", "", "").listing_type, "off_exchange"
        )
        self.assertEqual(api.identity("510300", "fund", "CN", "SH").asset_kind, "etf")
        sh_stock = api.identity("600519", "stock", "SH", "")
        self.assertEqual(sh_stock.market, "CN")
        self.assertEqual(sh_stock.exchange, "XSHG")
        self.assertEqual(
            api.subject(api.identity("XAUUSD", "metal", "", ""))["currency"], "USD"
        )
        with self.assertRaises(HTTPException):
            api.identity("XAGUSD", "metal", "", "")

    def test_market_sh_sz_bj_accepted_on_instrument_routes(self):
        with patch.object(api, "_proxy_get", new_callable=AsyncMock) as fetch:
            fetch.return_value = {"items": []}
            for symbol, type_, market in (
                ("600519", "stock", "SH"),
                ("510300", "etf", "SH"),
            ):
                for section in ("detail", "quote", "history"):
                    res = self.get(section, symbol, type=type_, market=market)
                    self.assertEqual(res.status_code, 200, res.text)
            self.assertGreater(fetch.await_count, 0)

    async def test_zero_move_and_source_time_are_preserved(self):
        payload = {
            "items": [
                {
                    "last": 15,
                    "prev_close": 15,
                    "change_percent": 0,
                    "open": 0,
                    "time": "20261102113000",
                }
            ],
            "fetched_at": "not-a-quote-time",
        }
        with patch.object(api, "_proxy_get", new=AsyncMock(return_value=payload)):
            result = await api.instrument_quote(api.identity("00700", "hk", "", ""))
        self.assertEqual(result["quote"]["change_pct"], 0)
        self.assertEqual(result["quote"]["open"], 0)
        self.assertEqual(result["quote"]["as_of"], "2026-11-02T11:30:00+08:00")
        self.assertEqual(result["quote"]["delay_minutes"], 15)
        with patch.object(
            api,
            "_proxy_get",
            new=AsyncMock(return_value={"items": [{"last": 1}], "fetched_at": "today"}),
        ):
            self.assertEqual(
                (await api.instrument_quote(api.identity("AAPL", "us", "", "")))[
                    "quote"
                ]["as_of"],
                "today",
            )

    async def test_fund_nav_is_ifund_authoritative_and_no_mirror_fallback(self):
        mock = MagicMock()
        mock.get.return_value = {
            "items": [
                {"trade_date": "20261101", "nav": 1.2345},
                {"trade_date": "20261031", "nav": 1.2},
            ]
        }
        with patch.object(api, "IfundClient", return_value=mock), patch.object(
            api, "_proxy_get", new_callable=AsyncMock
        ) as fetch:
            result = await api.instrument_quote(api.identity("000001", "fund", "", ""))
            fetch.assert_not_called()
        self.assertEqual(result["quote"]["price"], 1.2345)
        self.assertEqual(result["quote"]["as_of"], "2026-11-01")
        self.assertAlmostEqual(result["quote"]["change_pct"], (1.2345 / 1.2 - 1) * 100)
        mock.get.side_effect = RuntimeError("private credentials: secret")
        with patch.object(api, "IfundClient", return_value=mock), patch.object(
            api, "_proxy_get", new_callable=AsyncMock
        ) as fetch:
            result = await api.instrument_quote(api.identity("000001", "fund", "", ""))
            fetch.assert_not_called()
        self.assertFalse(result["quote"]["available"])
        self.assertNotIn("secret", str(result))

    async def test_canonical_503_is_partial_failure_not_replaced_by_raw(self):
        fetch = AsyncMock(
            side_effect=HTTPException(
                502, {"upstream_status": 503, "message": "internal secret"}
            )
        )
        with patch.object(api, "_proxy_get", new=fetch):
            result = await api.instrument_history(
                api.identity("600036", "stock", "", ""), "1y"
            )
        self.assertFalse(result["available"])
        self.assertEqual(result["errors"][0]["status"], 503)
        self.assertEqual(fetch.await_count, 1)
        path, params = fetch.await_args_list[0].args
        self.assertEqual(path, "/api/v1/findata/stock/quote/daily")
        self.assertEqual(params["ts_code"], "600036.SH")
        self.assertNotIn("trade_date", params)
        self.assertNotIn("secret", str(result))

    async def test_daily_history_is_sorted_deduplicated_and_not_a_fabricated_intraday(
        self,
    ):
        day = date.today()
        raw = {
            "points": [
                {"date": str(day), "close": 12},
                {"date": str(day - timedelta(days=1)), "close": 10},
                {"date": str(day), "close": 13},
                {"date": "not-date", "close": 999},
                {"date": str(day - timedelta(days=2)), "close": None},
            ]
        }
        calls = []

        async def fake(path, params=None, **kwargs):
            calls.append((path, params))
            if path.endswith("adj-factor"):
                return {
                    "rows": [
                        {"trade_date": str(day), "cum_adjfactor": "1"},
                        {"trade_date": str(day - timedelta(days=1)), "cum_adjfactor": "1"},
                    ]
                }
            if path in {"/api/v1/realtime/quotes", "/api/v1/web/history"}:
                raise AssertionError(path)
            return raw

        with patch.object(api, "_proxy_get", new=fake):
            result = await api.instrument_history(
                api.identity("BRK.B", "us", "", ""), "3y"
            )
        self.assertEqual([p["value"] for p in result["points"]], ["10", "13"])
        self.assertEqual(result["basis"], "qfq")
        self.assertEqual(result["style"], "line")
        self.assertFalse(result["live"])
        self.assertEqual(calls[0][0], "/api/v1/findata/us/quote/daily")
        self.assertEqual(calls[0][1]["ts_code"], "BRK.B")
        self.assertNotIn("days", calls[0][1])
        self.assertEqual(calls[1][0], "/api/v1/findata/us/quote/adj-factor")

    async def test_us_index_quote_and_history_do_not_read_us_daily(self):
        calls = []

        async def fake(path, params=None, **kwargs):
            calls.append((path, params))
            return {"items": []}

        from app.open_financedb import OpenFinanceDbError

        with (
            patch.object(api, "_proxy_get", new=fake),
            patch(
                "app.quotes.OpenFinanceDbClient.get_realtime",
                side_effect=OpenFinanceDbError("missing_api_key"),
            ),
            patch(
                "app.quotes.OpenFinanceDbClient.get_rows",
                side_effect=OpenFinanceDbError("missing_api_key"),
            ),
        ):
            quote = await api.instrument_quote(api.identity("NDX", "us", "", ""))
            quote_paths = [path for path, _ in calls]
            calls.clear()
            history = await api.instrument_history(api.identity("SPX", "us", "", ""), "1y")
            dji = await api.instrument_history(api.identity("DJI", "us", "", ""), "1y")
        self.assertEqual(quote_paths, [])
        self.assertEqual(quote["quote"]["source"], "open_financedb:rt_global_idx")
        self.assertNotIn("/api/v1/findata/us/quote/daily", [path for path, _ in calls])
        self.assertNotIn("/api/v1/realtime/quotes", [path for path, _ in calls])
        self.assertNotIn("/api/v1/web/history", [path for path, _ in calls])
        self.assertEqual(history["points"], [])
        self.assertEqual(history["source"], "/api/v1/findata/index/quote/global")
        self.assertEqual(dji["source"], "/api/v1/findata/index/quote/global")
        self.assertEqual(dji["points"], [])

    async def test_hk_history_uses_maintained_local_daily_without_yahoo(self):
        today = date.today()
        yesterday = today - timedelta(days=1)
        raw = {
            "source": "market_daily_kline",
            "rows": [
                {"trade_date": str(today), "close": 67.4},
                {"trade_date": yesterday.strftime("%Y%m%d"), "close": 66.5},
                {"trade_date": str(today), "close": 67.2},
                {"trade_date": "invalid", "close": 100},
                {"trade_date": str(today - timedelta(days=2)), "close": 0},
                {"trade_date": str(today - timedelta(days=3)), "close": "NaN"},
                {"trade_date": str(today - timedelta(days=1200)), "close": 1},
                {"trade_date": str(today + timedelta(days=1)), "close": 999},
            ],
        }
        for symbol in ("02268", "02268.HK", "00700"):
            for window in ("1m", "1y", "3y"):
                calls = []

                async def fake(path, params=None, **kwargs):
                    calls.append((path, params))
                    if "realtime" in path:
                        return {"items": []}
                    if path.endswith("adj-factor"):
                        return {
                            "rows": [
                                {"trade_date": str(today), "cum_adjfactor": "2"},
                                {
                                    "trade_date": yesterday.strftime("%Y%m%d"),
                                    "cum_adjfactor": "1",
                                },
                            ]
                        }
                    return raw

                with self.subTest(symbol=symbol, window=window), patch.object(
                    api, "_proxy_get", new=fake
                ):
                    result = await api.instrument_history(
                        api.identity(symbol, "hk", "", ""), window
                    )
                    self.assertEqual(
                        [path for path, _ in calls],
                        [
                            "/api/v1/findata/hk/quote/daily",
                            "/api/v1/findata/hk/quote/adj-factor",
                            "/api/v1/findata/hk/quote/realtime",
                        ],
                    )
                    path, params = calls[0]
                    self.assertEqual(path, "/api/v1/findata/hk/quote/daily")
                    self.assertEqual(
                        params["ts_code"], symbol.removesuffix(".HK") + ".HK"
                    )
                    self.assertEqual(params["limit"], 1000)
                    self.assertEqual(
                        params["start_date"],
                        (today - timedelta(days=api.RANGES[window])).strftime("%Y%m%d"),
                    )
                    self.assertEqual(params["end_date"], today.strftime("%Y%m%d"))
                    self.assertEqual(
                        [p["value"] for p in result["points"]], ["33.25", "67.2"]
                    )
                    self.assertTrue(result["available"])
                    self.assertEqual(result["basis"], "qfq")
                    self.assertEqual(result["source"], path)
                    self.assertEqual(result["style"], "line")
                    self.assertEqual(result["as_of"], str(today))
                    self.assertEqual(result["errors"], [])

    async def test_hk_short_or_failed_history_does_not_read_web_history(self):
        today = date.today()
        for local in (
            {"rows": []},
            {"rows": [{"trade_date": str(today), "close": "67.2", "cum_adjfactor": "1"}]},
            HTTPException(502, {"upstream_status": 503, "message": "private secret"}),
        ):
            calls = []

            async def fake(path, params=None, **kwargs):
                calls.append(path)
                if isinstance(local, Exception):
                    raise local
                return local

            with self.subTest(local=type(local).__name__), patch.object(
                api, "_proxy_get", new=fake
            ):
                result = await api.instrument_history(
                    api.identity("02268", "hk", "", ""), "1y"
                )
                self.assertFalse(result["available"])
                self.assertEqual(result["points"], [])
                self.assertNotIn("/api/v1/web/history", calls)
                self.assertNotIn("private secret", str(result))

    async def test_hk_history_failure_is_distinct_from_a_valid_empty_window(self):
        empty = {"rows": []}
        failures = [
            HTTPException(502, {"upstream_status": 503, "message": "private secret"}),
            {"success": False, "error": "yf_rate_limited: private token"},
        ]
        with patch.object(api, "_proxy_get", new=AsyncMock(side_effect=failures)):
            failed = await api.instrument_history(
                api.identity("02268", "hk", "", ""), "1y"
            )
        self.assertFalse(failed["available"])
        self.assertEqual(len(failed["errors"]), 2)
        self.assertEqual(failed["errors"][0]["status"], 503)
        self.assertNotIn("private", str(failed))
        with patch.object(api, "_proxy_get", new=AsyncMock(return_value=empty)):
            no_history = await api.instrument_history(
                api.identity("02268", "hk", "", ""), "1y"
            )
        self.assertFalse(no_history["available"])
        self.assertEqual(no_history["points"], [])
        self.assertEqual(no_history["errors"], [])

    def test_missing_pe_does_not_mean_loss_and_forecast_years_are_not_ntm(self):
        page = {
            "snapshot": {"price": 40, "pe_ttm": None, "pb": 0},
            "cards": {
                "price": {
                    "metrics": [
                        {
                            "key": "forward_pe",
                            "fallback_static_pe": True,
                            "forecast_forward_pe": [
                                {
                                    "year": 2028,
                                    "eps_avg": 4,
                                    "n_institutions": 2,
                                    "low_coverage": True,
                                },
                                {"year": 2027, "eps_avg": 2},
                            ],
                        }
                    ]
                }
            },
        }
        metrics, profitability = api.stock_metrics(page, {}, {})
        values = {m.get("period") or m["key"]: m for m in metrics}
        self.assertEqual(profitability, "unknown")
        self.assertEqual(values["2028E"]["value"], 10)
        self.assertEqual(values["2027E"]["value"], 20)
        self.assertTrue(values["2028E"]["low_coverage"])
        self.assertEqual(values["pb"]["value"], 0)
        self.assertFalse(any(m.get("period") == "NTM" for m in metrics))
        self.assertFalse(next(m for m in metrics if m["key"] == "nim")["available"])
        loss, status = api.stock_metrics(
            {"statements": {"income": [{"n_income_attr_p": -1}]}}, {}, {}
        )
        self.assertEqual(status, "loss")
        self.assertEqual(
            next(m for m in loss if m["key"] == "pe")["missing_reason"], "loss_making"
        )

    def test_cross_currency_ratios_are_not_silently_combined(self):
        web = {
            "currency": "HKD",
            "financial_currency": "CNY",
            "enterprise_value": 100,
            "total_revenue": 10,
            "market_cap": 50,
            "free_cashflow": 5,
            "roe_ratio": 0.12,
        }
        metrics, _ = api.stock_metrics({}, {}, web)
        self.assertFalse(any(m["key"] == "ev_sales" for m in metrics))
        self.assertFalse(
            next(m for m in metrics if m["key"] == "fcf_yield")["available"]
        )
        self.assertEqual(next(m for m in metrics if m["key"] == "roe")["value"], 12)
        metrics, _ = api.stock_metrics({}, {}, {**web, "financial_currency": "HKD"})
        self.assertEqual(
            next(m for m in metrics if m["key"] == "ev_sales")["value"], 10
        )

    async def test_fund_holding_period_not_nav_date_and_returns_not_derived_from_accumulated_nav(
        self,
    ):
        async def fake(path, *args, **kwargs):
            if path.endswith("holdings"):
                return {
                    "holdings": [
                        {"asset_name": "Old", "quarter": "2026Q2", "hold_ratio": 40},
                        {"asset_name": "A", "quarter": "2026Q3", "hold_ratio": 2},
                        {"asset_name": "B", "quarter": "2026Q3", "hold_ratio": 5},
                    ]
                }, None
            return {
                "fund": {
                    "name": "Test",
                    "type": "QDII",
                    "detail": {
                        "return_1y": 0,
                        "sharpe_1y": 1.2,
                        "trade_date": "20261101",
                    },
                }
            }, None

        with patch.object(api, "read", side_effect=fake):
            result = await api.fund_detail(api.identity("000001", "fund", "", ""))
        self.assertEqual([h["name"] for h in result["holdings"]], ["B", "A"])
        self.assertEqual(result["holdings"][0]["period"], "2026-09-30")
        self.assertEqual(
            next(m for m in result["metrics"] if m["key"] == "return_1y")["value"], 0
        )
        self.assertFalse(
            next(m for m in result["metrics"] if m["key"] == "return_3y")["available"]
        )

    async def test_listed_etf_detail_fills_name_metrics_and_benchmark(self):
        async def fake(path, *args, **kwargs):
            if path.endswith("etf/basic"):
                return {
                    "items": [
                        {
                            "ts_code": "510300.SH",
                            "name": "华泰柏瑞沪深300ETF",
                            "track_index": "000300.SH",
                            "list_date": "20120528",
                        }
                    ]
                }, None
            if "/instruments/" in path:
                return {
                    "item": {"name": "华泰柏瑞沪深300ETF", "list_date": "2012-05-28"}
                }, None
            if path.endswith("/510300"):
                return {
                    "fund": {
                        "name": "510300",
                        "detail": {
                            "return_1m": -8.08,
                            "return_1y": -13.61,
                            "sharpe_1y": -0.86,
                            "volatility_1y": 17.59,
                            "max_drawdown_1y": 20.18,
                            "trade_date": "20261030",
                        },
                    }
                }, None
            return {"items": []}, None

        with patch.object(api, "read", side_effect=fake):
            result = await api.fund_detail(
                api.identity("510300", "etf", "SH", "")
            )
        self.assertEqual(result["instrument"]["name"], "华泰柏瑞沪深300ETF")
        self.assertEqual(result["facts"]["benchmark"], "沪深300（000300.SH）")
        self.assertEqual(result["facts"]["list_date"], "2012-05-28")
        available = [m for m in result["metrics"] if m["available"]]
        self.assertGreaterEqual(len(available), 4)
        self.assertEqual(result["as_of"], "20261030")
        def fake_rt(self, dataset_id, codes):
            return {
                "rows": [
                    {
                        "ts_code": "XAUUSD",
                        "current_price": "2500",
                        "last_close": "2400",
                        "change_percent": "4.1667",
                        "date": "2026-11-02",
                        "update_time": "10:01:00",
                        "stale": False,
                    }
                ],
                "missing_codes": [],
            }

        with (
            patch.dict("os.environ", {"FINANCEDB_API_KEY": "fixture-open-key"}),
            patch("app.quotes.OpenFinanceDbClient.get_realtime", new=fake_rt),
            patch.object(api, "_proxy_get", new_callable=AsyncMock) as fin,
        ):
            result = await api.instrument_quote(api.identity("XAUUSD", "metal", "", ""))
        self.assertEqual(result["quote"]["unit"], "USD/oz")
        self.assertEqual(result["quote"]["price"], 2500)
        self.assertEqual(result["quote"]["prev_close"], 2400)
        self.assertEqual(result["quote"]["change_pct"], 4.1667)
        self.assertEqual(result["quote"]["as_of"], "2026-11-02T10:01:00+08:00")
        fin.assert_not_awaited()
        def fake_autd(self, dataset_id, codes):
            if dataset_id != "rt_precious" or list(codes) != ["AUTD"]:
                raise AssertionError((dataset_id, list(codes)))
            return {
                "rows": [
                    {
                        "ts_code": "AUTD",
                        "current_price": "500",
                        "last_close": "490",
                        "change_percent": "2.0408",
                        "date": "2026-11-02",
                        "update_time": "15:30:00",
                        "stale": False,
                    }
                ],
                "missing_codes": [],
            }

        with (
            patch.dict("os.environ", {"FINANCEDB_API_KEY": "fixture-open-key"}),
            patch("app.quotes.OpenFinanceDbClient.get_realtime", new=fake_autd),
            patch.object(api, "_proxy_get", new_callable=AsyncMock) as fin,
        ):
            result = await api.instrument_quote(api.identity("AUTD", "metal", "", ""))
        self.assertEqual(result["quote"]["price"], 500)
        self.assertEqual(result["quote"]["prev_close"], 490)
        self.assertEqual(result["quote"]["change_pct"], 2.0408)
        self.assertEqual(result["quote"]["source"], "open_financedb:rt_precious")
        fin.assert_not_awaited()
        async def fake_read(path, params=None, **kwargs):
            if str(path).endswith("gold-snapshot"):
                raise AssertionError(path)
            if str(path).endswith("us-trycr"):
                return {"rows": [{"date": "2026-10-30", "y10": "1.80"}]}, None
            if "cftc_comex_gold" in str(path):
                return {"rows": [{"report_date": "2026-10-28", "noncomm_net": "120"}]}, None
            if "issuer_bullion_holding" in str(path):
                return {"rows": [{"as_of": "2026-10-30", "tons": "850.5"}]}, None
            return {"rows": []}, None

        def fake_open_rows(self, dataset_id, **kwargs):
            from types import SimpleNamespace

            if dataset_id == "metal_indicator_daily":
                return SimpleNamespace(
                    rows=[{"trade_date": "2026-10-29", "gsr": "80"}],
                    next_cursor=None,
                    fields=[],
                )
            if dataset_id == "bullion_holding_change":
                return SimpleNamespace(
                    rows=[{"as_of": "2026-10-30", "change_tons": "1.2"}],
                    next_cursor=None,
                    fields=[],
                )
            if dataset_id == "usd_index_daily":
                return SimpleNamespace(rows=[], next_cursor=None, fields=[])
            raise AssertionError(dataset_id)

        def fake_pair(self, dataset_id, codes):
            return {
                "rows": [
                    {
                        "ts_code": "XAUUSD",
                        "current_price": "2400",
                        "last_close": "2300",
                        "change_percent": "4",
                    },
                    {
                        "ts_code": "XAGUSD",
                        "current_price": "30",
                        "last_close": "29",
                        "change_percent": "3",
                    },
                ],
                "missing_codes": [],
            }

        with (
            patch.dict("os.environ", {"FINANCEDB_API_KEY": "fixture-open-key"}),
            patch.object(api, "read", new=fake_read),
            patch("app.quotes.OpenFinanceDbClient.get_rows", new=fake_open_rows),
            patch("app.quotes.OpenFinanceDbClient.get_realtime", new=fake_pair),
        ):
            result = await api.gold_detail(api.identity("XAUUSD", "metal", "", ""))
        metrics = {item["key"]: item for item in result["metrics"]}
        self.assertEqual(metrics["tips"]["value"], "1.8")
        self.assertEqual(metrics["tips"]["as_of"], "2026-10-30")
        self.assertIsNone(metrics["dxy"]["value"])
        self.assertFalse(metrics["dxy"]["available"])
        self.assertEqual(metrics["gold_silver"]["value"], "80")
        self.assertEqual(metrics["gold_silver"]["source"], "open_financedb:rt_precious")
        self.assertEqual(metrics["cot"]["value"], "120")
        self.assertEqual(metrics["gld_tons"]["value"], "850.5")
        self.assertEqual(metrics["gld_change"]["value"], "1.2")
        self.assertNotIn("MACRO_BULLISH", str(result))

    async def test_hk_partial_error_and_reporting_currency_are_preserved(self):
        async def fake(path, params, **kwargs):
            if str(path).endswith("/basic"):
                return {"rows": [{"name": "Master name", "curr_type": "HKD"}]}
            if str(path).endswith("/income"):
                return {
                    "rows": [
                        {
                            "end_date": "20260630",
                            "operate_income": "123",
                            "currency": "USD",
                        }
                    ]
                }
            if "dossier" in path:
                return {"_meta": {"failed_fields": ["quote_5d"]}}
            if "/fina/" in path:
                raise HTTPException(503, "private")
            if "/web/quote" in path or "/instruments/" in path:
                raise AssertionError(path)
            return {"rows": []}

        from app.open_financedb import OpenFinanceDbError

        with (
            patch.object(api, "_proxy_get", side_effect=fake),
            patch(
                "app.open_financedb.OpenFinanceDbClient.get_rows",
                side_effect=OpenFinanceDbError("missing_api_key"),
            ),
        ):
            result = await api.stock_detail(api.identity("00700", "hk", "", ""))
        self.assertEqual(result["instrument"]["name"], "Master name")
        self.assertEqual(result["financials"][0]["values"][0]["currency"], "USD")
        self.assertTrue(result["errors"])
        self.assertNotIn("private", str(result))

    def test_missing_financial_period_does_not_become_today_quote_date(self):
        metrics, _ = api.stock_metrics(
            {
                "snapshot": {"trade_date": "20261102", "pb": 1},
                "fundamental": {"roe": 13},
            },
            {},
            {},
        )
        values = {m["key"]: m for m in metrics}
        self.assertIsNone(values["roe"]["period"])
        self.assertIsNone(values["roe"]["as_of"])
        self.assertEqual(values["pb"]["as_of"], "20261102")

    def test_risk_fractions_are_percentages_and_peer_percentiles_keep_sample_size(self):
        metrics, _ = api.stock_metrics(
            {
                "snapshot": {"trade_date": "20261102", "turnover_rate": 0},
                "valuation": {"pe_percentile": 35, "sample_count": {"pe": 220}},
                "risk": {"maximum_drawdown": -0.2, "volatility_250d_annualized": 0.3},
            },
            {},
            {},
        )
        values = {m["key"]: m for m in metrics}
        self.assertEqual(values["max_drawdown_250d"]["value"], -20)
        self.assertEqual(values["volatility_250d"]["value"], 30)
        self.assertEqual(values["pe_percentile"]["sample_count"], 220)
        self.assertEqual(values["turnover_rate"]["value"], 0)

    async def test_gold_three_year_history_reads_metal_indicator_daily(self):
        from types import SimpleNamespace

        calls = []

        def fake_rows(self, dataset_id, **kwargs):
            calls.append((dataset_id, kwargs))
            return SimpleNamespace(
                rows=[
                    {"trade_date": kwargs.get("start"), "xau_usd": "2000.5"},
                    {"trade_date": kwargs.get("end"), "xau_usd": "2100.25"},
                ],
                next_cursor=None,
                fields=["trade_date", "xau_usd"],
            )

        with (
            patch.dict("os.environ", {"FINANCEDB_API_KEY": "fixture-open-key"}),
            patch("app.open_financedb.OpenFinanceDbClient.get_rows", new=fake_rows),
        ):
            value = await api.instrument_history(
                api.identity("XAUUSD", "metal", "", ""), "3y"
            )
        self.assertEqual(calls[0][0], "metal_indicator_daily")
        self.assertEqual(len(calls), 1)
        self.assertLessEqual(calls[0][1].get("limit") or 0, 1000)
        self.assertIsNone(calls[0][1].get("code"))
        self.assertIn("xau_usd", calls[0][1].get("fields") or "")
        self.assertEqual(
            value["points"][0]["date"], str(date.today() - timedelta(days=1096))
        )
        self.assertEqual(value["points"][-1]["date"], str(date.today()))
        self.assertEqual(value["points"][0]["value"], "2000.5")
        self.assertEqual(value["style"], "line")
        self.assertFalse(value["live"])

    def test_bank_card_metrics_include_cet1(self):
        metrics, _ = api.stock_metrics(
            {
                "cards": {
                    "business": {
                        "metrics": [
                            {"key": "nim", "value": 1.82, "period": "2026-09-30"},
                            {"key": "npl_ratio", "value": 0.94, "period": "2026-09-30"},
                            {"key": "provision_coverage", "value": 389.39, "period": "2026-09-30"},
                            {"key": "cet1", "value": 14.39, "period": "2026-09-30"},
                        ]
                    }
                }
            },
            {},
            {},
        )
        values = {m["key"]: m for m in metrics}
        self.assertEqual(values["nim"]["value"], 1.82)
        self.assertEqual(values["npl_ratio"]["value"], 0.94)
        self.assertEqual(values["provision_coverage"]["value"], 389.39)
        self.assertTrue(values["cet1"]["available"])
        self.assertEqual(values["cet1"]["value"], 14.39)
        self.assertEqual(values["cet1"]["period"], "2026-09-30")

    async def test_us_sparse_statement_rows_fill_financials(self):
        async def fake(path, params=None, **kwargs):
            if "us-stock-dossier" in path:
                return {"fundamentals": {"error": "no_fundamentals"}}, None
            if str(path).endswith("/income"):
                return {
                    "items": [{
                        "end_date": "20251231",
                        "currency": "USD",
                        "operate_income": 371444000000,
                        "n_income": 66968000000,
                    }],
                    "_source": "sec/companyfacts",
                }, None
            if str(path).endswith("/balancesheet"):
                return {
                    "items": [{
                        "end_date": "20251231",
                        "currency": "USD",
                        "total_assets": 1222176000000,
                        "total_liab": 502473000000,
                    }]
                }, None
            if str(path).endswith("/cashflow"):
                return {"items": []}, None
            if str(path).endswith("/basic"):
                return {"rows": [{"name": "Berkshire Hathaway", "enname": "Berkshire Hathaway"}]}, None
            if path == "/api/v1/web/quote" or "/instruments/" in str(path):
                raise AssertionError(path)
            return {}, None

        with patch.object(api, "read", side_effect=fake):
            result = await api.stock_detail(api.identity("BRK.B", "us", "", ""))
        keys = {row["key"]: row for row in result["financials"]}
        self.assertEqual(keys["revenue"]["values"][0]["value"], 371444000000)
        self.assertEqual(keys["net_profit"]["values"][0]["value"], 66968000000)
        self.assertEqual(keys["total_assets"]["values"][0]["currency"], "USD")
        self.assertEqual(result["instrument"]["name"], "Berkshire Hathaway")

    async def test_empty_ifund_holdings_fall_back_to_fund_portfolio(self):
        calls = []

        async def fake(path, params=None, **kwargs):
            calls.append(path)
            if str(path).endswith("/holdings"):
                return {"holdings": []}, None
            if str(path).endswith("/portfolio"):
                return {
                    "items": [{
                        "symbol": "518880",
                        "name": "黄金ETF华安",
                        "stk_mkv_ratio": 92.53,
                        "period": "2026Q3",
                        "end_date": "20260930",
                    }]
                }, None
            return {
                "fund": {
                    "name": "华安黄金ETF联接A",
                    "type": "指数型-其他",
                    "fund_type": "non_stock",
                    "detail": {"trade_date": "20261030", "scale": 104.24},
                }
            }, None

        with patch.object(api, "read", side_effect=fake):
            result = await api.fund_detail(api.identity("000216", "fund", "", ""))
        self.assertEqual(result["holdings"][0]["symbol"], "518880")
        self.assertEqual(result["holdings"][0]["name"], "黄金ETF华安")
        self.assertEqual(result["holdings"][0]["weight"], 92.53)
        self.assertEqual(result["holdings"][0]["period"], "2026-09-30")
        self.assertEqual(result["instrument"]["fund_type"], "指数型-其他")
        self.assertEqual(result["facts"]["scale"], "104.24 亿元")
        self.assertTrue(any(str(path).endswith("/portfolio") for path in calls))

    def test_statement_rows_collapse_to_one_period_and_prefer_consolidated(self):
        rows = api.financial_rows(
            {},
            {
                "income": {
                    "items": [
                        {
                            "end_date": "20260930",
                            "report_type": "1",
                            "ann_date": "20261028",
                            "operate_income": 100,
                            "n_income": 40,
                        },
                        {
                            "end_date": "20260930",
                            "report_type": "1",
                            "ann_date": "20261030",
                            "update_flag": "1",
                            "operate_income": 120,
                            "n_income": 48,
                        },
                        {
                            "end_date": "20260930",
                            "report_type": "6",
                            "ann_date": "20261031",
                            "operate_income": 90,
                            "n_income": 30,
                        },
                        {
                            "end_date": "20260630",
                            "report_type": "1",
                            "operate_income": 80,
                            "n_income": 20,
                        },
                    ]
                }
            },
            {},
            "CNY",
        )
        revenue = next(row for row in rows if row["key"] == "revenue")
        self.assertEqual(
            [(item["period"], item["value"]) for item in revenue["values"]],
            [("20260930", 120), ("20260630", 80)],
        )

    def test_fund_labels_scale_and_session_candle_helpers(self):
        self.assertEqual(api.present_fund_type("指数型", "non_stock"), "指数型")
        self.assertEqual(api.present_fund_type("non_stock"), "non_stock")
        self.assertEqual(api.present_benchmark("000300.SH"), "沪深300（000300.SH）")
        self.assertEqual(api.present_benchmark("沪深300（000300.SH）"), "沪深300（000300.SH）")
        self.assertEqual(api.present_scale(104.24), "104.24 亿元")
        self.assertIsNone(api.present_scale(None))
        self.assertEqual(api.holding_period({"quarter": "2026Q3"}), "2026-09-30")
        self.assertEqual(
            api.holding_period({"period": "2026Q3", "end_date": "20260930"}),
            "2026-09-30",
        )
        self.assertEqual(
            api.session_day("2026-11-03T04:00:00+08:00", "US"), "2026-11-02"
        )
        self.assertEqual(
            api.session_day("2026-11-03T04:00:00+08:00", "HK"), "2026-11-03"
        )
        self.assertEqual(api.session_day("20261102", "US"), "2026-11-02")
        prior = [
            {
                "date": "2026-11-01",
                "value": 10,
                "open": 9,
                "high": 11,
                "low": 8,
                "close": 10,
            }
        ]
        appended, stamp = api.merge_live_candle(
            prior,
            {
                "available": True,
                "price": 12,
                "open": 0,
                "high": 13,
                "low": 11,
                "as_of": "2026-11-03T04:00:00+08:00",
            },
            "US",
            "2020-01-01",
        )
        self.assertEqual(stamp, "2026-11-03T04:00:00+08:00")
        self.assertEqual(appended[-1]["date"], "2026-11-02")
        self.assertEqual(appended[-1]["open"], 12)
        self.assertTrue(appended[-1]["live"])
        same_day = [
            {
                "date": "2026-11-02",
                "value": 10,
                "open": 9,
                "high": 11,
                "low": 8,
                "close": 10,
            }
        ]
        updated, _ = api.merge_live_candle(
            same_day,
            {
                "available": True,
                "price": 12,
                "open": 0,
                "high": 13,
                "low": 7,
                "as_of": "2026-11-03T04:00:00+08:00",
            },
            "US",
            "2020-01-01",
        )
        self.assertEqual(updated[-1]["open"], 9)
        self.assertEqual(updated[-1]["high"], 13)
        self.assertEqual(updated[-1]["low"], 7)
        self.assertEqual(updated[-1]["close"], 12)
        self.assertTrue(api.candle_series([*prior, updated[-1]]))
        self.assertFalse(api.candle_series([{"date": "2026-11-01", "value": 10}]))

    async def test_us_ohlc_history_appends_the_live_session_candle(self):
        yesterday = date.today() - timedelta(days=1)
        prior = yesterday - timedelta(days=1)
        older = prior - timedelta(days=1)

        async def fake(path, params=None, **kwargs):
            if path == "/api/v1/findata/us/quote/daily":
                self.assertEqual(params["ts_code"], "AAPL")
                self.assertLessEqual(params["limit"], 1000)
                return {
                    "items": [
                        {
                            "trade_date": older.strftime("%Y%m%d"),
                            "open": "8",
                            "high": "10",
                            "low": "7",
                            "close": "8",
                        },
                        {
                            "trade_date": prior.strftime("%Y%m%d"),
                            "open": "8",
                            "high": "10",
                            "low": "7",
                            "close": "9",
                        },
                        {
                            "trade_date": yesterday.strftime("%Y%m%d"),
                            "open": "10",
                            "high": "12",
                            "low": "9",
                            "close": "11",
                        },
                    ]
                }
            if path.endswith("adj-factor"):
                return {
                    "rows": [
                        {"trade_date": older.strftime("%Y%m%d"), "cum_adjfactor": "1"},
                        {"trade_date": prior.strftime("%Y%m%d"), "cum_adjfactor": "1"},
                        {"trade_date": yesterday.strftime("%Y%m%d"), "cum_adjfactor": "1"},
                        {
                            "trade_date": yesterday.strftime("%Y%m%d"),
                            "cum_adjfactor": "2",
                            "exchange": "NASDAQ",
                        },
                    ]
                }
            if path == "/api/v1/realtime/quotes" or path == "/api/v1/web/history":
                raise AssertionError(path)
            raise AssertionError(path)

        from app.open_financedb import OpenFinanceDbError

        with (
            patch.object(api, "_proxy_get", new=fake),
            patch(
                "app.quotes.OpenFinanceDbClient.get_realtime",
                side_effect=OpenFinanceDbError("missing_api_key"),
            ),
        ):
            result = await api.instrument_history(
                api.identity("AAPL", "us", "", ""), "1y"
            )
        self.assertEqual(result["basis"], "qfq")
        self.assertEqual(result["style"], "candle")
        self.assertFalse(result["live"])
        self.assertIsNone(result["live_source"])
        self.assertEqual(
            [point["date"] for point in result["points"]],
            [str(older), str(prior)],
        )
        self.assertEqual([point["value"] for point in result["points"]], ["8", "9"])

    async def test_us_history_falls_back_to_adjusted_close_without_splicing(self):
        today = date.today()

        async def fake(path, params=None, **kwargs):
            if path == "/api/v1/findata/us/quote/daily":
                return {"success": False, "error": "yf_rate_limited: private token"}
            if path.endswith("adj-factor"):
                return {"rows": []}
            if path in {"/api/v1/web/history", "/api/v1/realtime/quotes"}:
                raise AssertionError(path)
            raise AssertionError(path)

        with patch.object(api, "_proxy_get", new=fake):
            result = await api.instrument_history(
                api.identity("AAPL", "us", "", ""), "1y"
            )
        self.assertEqual(result["points"], [])
        self.assertFalse(result["available"])
        self.assertFalse(result["live"])
        self.assertNotIn("private", str(result))
        self.assertNotIn("yfinance", result["source"])

    async def test_otc_nav_stays_a_line_and_skips_the_live_candle(self):
        today = date.today()

        async def fake(path, *args, **kwargs):
            self.assertNotIn("realtime/quotes", path)
            return {
                "items": [
                    {"nav_date": str(today - timedelta(days=1)), "unit_nav": 1.1},
                    {"nav_date": str(today), "unit_nav": 1.2},
                ]
            }, None

        with patch.object(api, "read", side_effect=fake):
            result = await api.instrument_history(
                api.identity("000216", "fund", "", ""), "1m"
            )
        self.assertEqual(result["basis"], "unit_nav")
        self.assertEqual(result["style"], "line")
        self.assertFalse(result["live"])
        self.assertEqual([point["value"] for point in result["points"]], [1.1, 1.2])

    async def test_empty_consensus_and_ggt_stay_blank_without_fin_data(self):
        async def fake(path, params=None, **kwargs):
            if any(name in str(path) for name in ("onepage", "dossier", "gold-snapshot")):
                raise AssertionError(path)
            if str(path).endswith("/basic"):
                return {"rows": [{"name": "贵州茅台"}]}, None
            return {"rows": []}, None

        from app.open_financedb import OpenFinanceDbError

        with (
            patch.object(api, "read", side_effect=fake),
            patch(
                "app.open_financedb.OpenFinanceDbClient.get_rows",
                side_effect=OpenFinanceDbError("missing_api_key"),
            ),
        ):
            a_share = await api.stock_detail(api.identity("600519", "stock", "SH", ""))
            hk = await api.stock_detail(api.identity("00700", "hk", "", ""))
        self.assertEqual(a_share["peers"], [])
        self.assertIsNone(a_share["peers_basis"])
        self.assertNotIn("southbound_top10_net", {item["key"] for item in hk["metrics"]})

    async def test_detail_read_does_not_fall_back_to_fin_data(self):
        with patch(
            "app.proxy._fin_data_get",
            new=AsyncMock(side_effect=AssertionError("fin-data")),
        ):
            payload, error = await api.read(
                "/api/v1/composite/onepage", {"code": "600519"}
            )
        self.assertIsNone(error)
        self.assertEqual(payload.get("rows"), [])
        self.assertTrue(payload.get("dataset_missing"))

    async def test_consensus_and_peers_read_open_tables_without_fin_data(self):
        from types import SimpleNamespace

        def page(rows):
            return SimpleNamespace(rows=rows, next_cursor=None, fields=[])

        def fake_rows(self, dataset_id, **kwargs):
            if (kwargs.get("limit") or 1) > 1000:
                raise AssertionError(kwargs.get("limit"))
            code = kwargs.get("code")
            if dataset_id == "eps_consensus" and not code:
                return page([{"ts_code": "600519.SH"}])
            if dataset_id == "eps_consensus":
                return page(
                    [
                        {
                            "ts_code": code,
                            "year": "2026",
                            "calc_date": "20261201",
                            "eps_avg": "50",
                            "n_institutions": "8",
                        }
                    ]
                )
            if dataset_id == "industry_peer_valuation" and not code:
                return page([{"ind_code": "801125.SI"}])
            if dataset_id == "industry_peer_valuation":
                return page(
                    [
                        {
                            "trade_date": "20261208",
                            "level": "L2",
                            "ind_code": code,
                            "ind_name": "白酒",
                            "pe_min": "10.5",
                            "pe_max": "40",
                            "pe_min_code": "000568.SZ",
                            "pe_max_code": "600519.SH",
                        }
                    ]
                )
            raise AssertionError(dataset_id)

        async def fake(path, params=None, **kwargs):
            if "onepage" in str(path) or "report_rc" in str(path) or "dossier" in str(path):
                raise AssertionError(path)
            if str(path).endswith("/member/sw"):
                return {
                    "rows": [
                        {
                            "is_new": "Y",
                            "l2_code": "801125.SI",
                            "l2_name": "白酒",
                            "l1_name": "食品饮料",
                        }
                    ]
                }, None
            if str(path).endswith("/quote/daily"):
                return {"rows": [{"trade_date": "20261208", "close": "1500"}]}, None
            return {"rows": [{"name": "贵州茅台", "trade_date": "20261208"}]}, None

        with (
            patch.dict("os.environ", {"FINANCEDB_API_KEY": "fixture-open-key"}),
            patch("app.open_financedb.OpenFinanceDbClient.get_rows", new=fake_rows),
            patch.object(api, "read", side_effect=fake),
        ):
            result = await api.stock_detail(api.identity("600519", "stock", "SH", ""))
        metrics = {item["key"]: item for item in result["metrics"]}
        self.assertEqual(metrics["pe_2026"]["value"], 30)
        self.assertEqual(metrics["pe_2026"]["source"], "open_financedb:eps_consensus")
        self.assertEqual(metrics["pe_2026"]["coverage"], 8)
        self.assertEqual(result["peers"][0]["symbol"], "000568.SZ")
        self.assertEqual(result["peers"][0]["pe"], "10.5")
        self.assertIsNone(result["peers"][0]["pb"])
        self.assertEqual(result["peers"][1]["symbol"], "600519.SH")
        self.assertEqual(result["peers_basis"], "industry_valuation_extremes")
        self.assertEqual(result["peers_level"], "L2")

    async def test_ggt_top10_sums_distinct_net_and_skips_dossier(self):
        from types import SimpleNamespace

        def page(rows):
            return SimpleNamespace(rows=rows, next_cursor=None, fields=[])

        def fake_rows(self, dataset_id, **kwargs):
            if (kwargs.get("limit") or 1) > 1000:
                raise AssertionError(kwargs.get("limit"))
            if dataset_id != "ggt_top10":
                raise AssertionError(dataset_id)
            if not kwargs.get("code"):
                return page([{"trade_date": "20261208"}])
            return page(
                [
                    {
                        "trade_date": "20261208",
                        "market_type": "2",
                        "ts_code": kwargs.get("code"),
                        "net_amount": "100.5",
                    },
                    {
                        "trade_date": "20261208",
                        "market_type": "4",
                        "ts_code": kwargs.get("code"),
                        "net_amount": "100.5",
                    },
                ]
            )

        async def fake(path, params=None, **kwargs):
            if "dossier" in str(path):
                raise AssertionError(path)
            if str(path).endswith("/basic"):
                return {"rows": [{"name": "腾讯", "curr_type": "HKD"}]}, None
            return {"rows": []}, None

        with (
            patch.dict("os.environ", {"FINANCEDB_API_KEY": "fixture-open-key"}),
            patch("app.open_financedb.OpenFinanceDbClient.get_rows", new=fake_rows),
            patch.object(api, "read", side_effect=fake),
        ):
            result = await api.stock_detail(api.identity("00700", "hk", "", ""))
        metrics = {item["key"]: item for item in result["metrics"]}
        self.assertEqual(metrics["southbound_top10_net"]["value"], 100.5)
        self.assertEqual(metrics["southbound_top10_net"]["currency"], "CNY")
        self.assertEqual(
            metrics["southbound_top10_net"]["source"], "open_financedb:ggt_top10"
        )

    async def test_dxy_uses_usd_index_daily_when_two_rows_exist(self):
        from types import SimpleNamespace

        async def fake_read(path, params=None, **kwargs):
            if str(path).endswith("gold-snapshot"):
                raise AssertionError(path)
            if str(path).endswith("us-trycr"):
                return {"rows": [{"date": "2026-10-30", "y10": "1.80"}]}, None
            return {"rows": []}, None

        def fake_open_rows(self, dataset_id, **kwargs):
            if (kwargs.get("limit") or 1) > 1000:
                raise AssertionError(kwargs.get("limit"))
            if dataset_id == "usd_index_daily":
                if (kwargs.get("limit") or 0) < 2:
                    raise AssertionError(kwargs.get("limit"))
                return SimpleNamespace(
                    rows=[
                        {"trade_date": "20261029", "dxy": "103.1"},
                        {"trade_date": "20261030", "dxy": "104.8"},
                    ],
                    next_cursor=None,
                    fields=[],
                )
            if dataset_id == "metal_indicator_daily":
                return SimpleNamespace(rows=[], next_cursor=None, fields=[])
            if dataset_id == "bullion_holding_change":
                return SimpleNamespace(rows=[], next_cursor=None, fields=[])
            raise AssertionError(dataset_id)

        def fake_pair(self, dataset_id, codes):
            return {"rows": [], "missing_codes": list(codes)}

        with (
            patch.dict("os.environ", {"FINANCEDB_API_KEY": "fixture-open-key"}),
            patch.object(api, "read", new=fake_read),
            patch("app.quotes.OpenFinanceDbClient.get_rows", new=fake_open_rows),
            patch("app.open_financedb.OpenFinanceDbClient.get_rows", new=fake_open_rows),
            patch("app.quotes.OpenFinanceDbClient.get_realtime", new=fake_pair),
        ):
            result = await api.gold_detail(api.identity("XAUUSD", "metal", "", ""))
        metrics = {item["key"]: item for item in result["metrics"]}
        self.assertEqual(metrics["dxy"]["value"], 104.8)
        self.assertEqual(metrics["dxy"]["source"], "open_financedb:usd_index_daily")

    async def test_us_history_appends_rt_us_k_candle_without_fin_data_quotes(self):
        from datetime import datetime
        from zoneinfo import ZoneInfo

        yesterday = date.today() - timedelta(days=1)
        prior = yesterday - timedelta(days=1)
        older = prior - timedelta(days=1)
        stamp = datetime.now(ZoneInfo("America/New_York")).isoformat()

        async def fake(path, params=None, **kwargs):
            if path == "/api/v1/findata/us/quote/daily":
                return {
                    "items": [
                        {
                            "trade_date": older.strftime("%Y%m%d"),
                            "open": "8",
                            "high": "10",
                            "low": "7",
                            "close": "8",
                        },
                        {
                            "trade_date": prior.strftime("%Y%m%d"),
                            "open": "8",
                            "high": "10",
                            "low": "7",
                            "close": "9",
                        },
                    ]
                }
            if path.endswith("adj-factor"):
                return {
                    "rows": [
                        {"trade_date": older.strftime("%Y%m%d"), "cum_adjfactor": "1"},
                        {"trade_date": prior.strftime("%Y%m%d"), "cum_adjfactor": "1"},
                    ]
                }
            if path == "/api/v1/realtime/quotes":
                raise AssertionError(path)
            raise AssertionError(path)

        def fake_rt(self, dataset_id, codes):
            if dataset_id != "rt_us_k":
                raise AssertionError(dataset_id)
            return {
                "rows": [
                    {
                        "ts_code": "AAPL",
                        "close": "12",
                        "pre_close": "11",
                        "open": "11.5",
                        "high": "12.4",
                        "low": "11.2",
                        "source_time": stamp,
                        "stale": False,
                    }
                ],
                "missing_codes": [],
            }

        with (
            patch.dict("os.environ", {"FINANCEDB_API_KEY": "fixture-open-key"}),
            patch.object(api, "_proxy_get", new=fake),
            patch("app.quotes.OpenFinanceDbClient.get_realtime", new=fake_rt),
        ):
            result = await api.instrument_history(
                api.identity("AAPL", "us", "", ""), "1y"
            )
        self.assertTrue(result["live"])
        self.assertEqual(result["points"][-1]["close"], 12)
        self.assertEqual(result["points"][-1]["open"], 11.5)

    async def test_cb_quote_reads_rt_cb_k_and_sector_stays_blank(self):
        calls = []

        def fake_rt(self, dataset_id, codes):
            calls.append((dataset_id, list(codes)))
            return {
                "rows": [
                    {
                        "ts_code": "113001.SH",
                        "close": "120.5",
                        "pre_close": "118",
                        "stale": False,
                    }
                ],
                "missing_codes": [],
            }

        with (
            patch.dict("os.environ", {"FINANCEDB_API_KEY": "fixture-open-key"}),
            patch("app.quotes.OpenFinanceDbClient.get_realtime", new=fake_rt),
            patch.object(api, "_proxy_get", new=AsyncMock(side_effect=AssertionError("fin-data"))),
        ):
            quoted = await api.instrument_quote(api.identity("113001", "stock", "SH", ""))
            blank = await api.instrument_quote(api.identity("880001", "stock", "SH", ""))
        self.assertEqual(calls, [("rt_cb_k", ["113001.SH"])])
        self.assertEqual(quoted["quote"]["price"], 120.5)
        self.assertEqual(quoted["quote"]["source"], "open_financedb:rt_cb_k")
        self.assertFalse(blank["quote"]["available"])
        self.assertEqual(api._equity_quote_request("sh900901"), ("", {}))
        self.assertEqual(api._equity_quote_request("sz131810"), ("", {}))

    async def test_precious_quote_reads_rt_precious_without_fin_data(self):
        calls = []

        def fake_rt(self, dataset_id, codes):
            calls.append((dataset_id, list(codes)))
            return {
                "rows": [
                    {
                        "ts_code": "XAUUSD",
                        "current_price": "2300.50",
                        "last_close": "2290.00",
                        "change_percent": "0.46",
                        "stale": False,
                    }
                ],
                "missing_codes": [],
            }

        with (
            patch.dict("os.environ", {"FINANCEDB_API_KEY": "fixture-open-key"}),
            patch("app.quotes.OpenFinanceDbClient.get_realtime", new=fake_rt),
            patch.object(api, "_proxy_get", new_callable=AsyncMock) as fin,
        ):
            result = await api.instrument_quote(api.identity("XAUUSD", "metal", "", ""))
        self.assertEqual(calls, [("rt_precious", ["XAUUSD"])])
        self.assertEqual(result["quote"]["price"], 2300.50)
        self.assertEqual(result["quote"]["change_pct"], 0.46)
        self.assertEqual(result["quote"]["source"], "open_financedb:rt_precious")
        fin.assert_not_awaited()

    async def test_a_share_000426_detail_quote_extracts_source_time_and_decimal_change_pct(self):
        calls = []

        def fake_rt(_client, dataset_id, codes):
            calls.append((dataset_id, list(codes)))
            return {
                "rows": [
                    {
                        "ts_code": "000426.SZ",
                        "name": "兴业银锡",
                        "close": "21.53",
                        "pre_close": "22.09",
                        "open": "21.89",
                        "high": "21.99",
                        "low": "21.28",
                        "vol": "123456",
                        "source_time": "2026-12-09T07:00:00.000000Z",
                        "collected_at": "2026-12-09T07:00:05.000000Z",
                        "stale": False,
                    }
                ],
                "missing_codes": [],
            }

        with (
            patch.dict("os.environ", {"FINANCEDB_API_KEY": "fixture-open-key"}),
            patch("app.open_financedb.OpenFinanceDbClient.get_realtime", new=fake_rt),
            patch("app.proxy._fin_data_get", new=AsyncMock(side_effect=AssertionError("fin-data"))),
        ):
            result = await api.instrument_quote(api.identity("000426", "stock", "CN", "XSHE"))

        self.assertEqual(calls, [("rt_k", ["000426.SZ"])])
        quote = result["quote"]
        self.assertTrue(quote["available"])
        self.assertEqual(quote["price"], 21.53)
        self.assertEqual(quote["prev_close"], 22.09)
        self.assertAlmostEqual(quote["change_pct"], -2.5350837483, places=6)
        self.assertEqual(quote["open"], 21.89)
        self.assertEqual(quote["high"], 21.99)
        self.assertEqual(quote["low"], 21.28)
        self.assertEqual(quote["volume"], 123456.0)
        self.assertEqual(quote["as_of"], "2026-12-09T15:00:00+08:00")
        self.assertEqual(quote["market_timezone"], "Asia/Shanghai")

    def test_quote_row_timestamp_fallbacks_for_open_realtime_and_daily(self):
        asset_cn = api.identity("000426", "stock", "CN", "XSHE")
        from_collected = api.quote_row(
            {"close": "21.53", "pre_close": "22.09", "collected_at": "2026-12-09T13:31:00.000000Z"},
            asset_cn,
            "open_financedb:rt_k",
        )
        self.assertEqual(from_collected["as_of"], "2026-12-09T21:31:00+08:00")

        from_trade_time = api.quote_row(
            {"close": "2060", "pre_close": "2000", "trade_time": "2026-12-09 15:00:00"},
            asset_cn,
            "open_financedb:rt_sw_k",
        )
        self.assertEqual(from_trade_time["as_of"], "2026-12-09T15:00:00+08:00")

        asset_us = api.identity("AAPL", "us", "US", "")
        from_trade_date = api.quote_row(
            {"close": "204", "pre_close": "200", "pct_chg": "2", "trade_date": "20261209"},
            asset_us,
            "open_financedb:us_daily",
        )
        self.assertEqual(from_trade_date["as_of"], "2026-12-09")
        self.assertEqual(from_trade_date["market_timezone"], "America/New_York")
        self.assertEqual(from_trade_date["change_pct"], 2.0)

    def test_membership_is_account_scoped_and_not_selected_group_scoped(self):
        cursor = MagicMock()
        cursor.fetchone.return_value = {
            "id": 7,
            "group_id": 9,
            "group_name": "Other group",
        }
        conn = MagicMock()
        conn.execute.return_value = cursor
        manager = MagicMock()
        manager.__enter__.return_value = conn
        with patch.object(api, "get_conn", return_value=manager):
            response = self.get("membership", "BRK.B", type="us")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["item"]["group_id"], 9)
        self.assertEqual(conn.execute.call_args.args[1], (123, "BRK.B"))

    async def test_us_descending_history_sorts_ascending_before_adjust_and_live_candle(self):
        today = date.today()
        d3 = today - timedelta(days=2)
        d2 = today - timedelta(days=180)
        d1 = today - timedelta(days=340)
        out_of_window = today - timedelta(days=500)
        live_day = today - timedelta(days=1)
        live_stamp = f"{live_day.isoformat()}T15:30:00-05:00"

        async def fake(path, params=None, **kwargs):
            if path == "/api/v1/findata/us/quote/daily":
                # Open Finance DB returns newest first (descending).
                return {
                    "rows": [
                        {
                            "trade_date": d3.strftime("%Y%m%d"),
                            "open": "349",
                            "high": "352",
                            "low": "348",
                            "close": "350",
                        },
                        {
                            "trade_date": d2.strftime("%Y%m%d"),
                            "open": "300",
                            "high": "306",
                            "low": "298",
                            "close": "304",
                        },
                        {
                            "trade_date": d1.strftime("%Y%m%d"),
                            "open": "550",
                            "high": "560",
                            "low": "548",
                            "close": "554",
                        },
                        {
                            "trade_date": out_of_window.strftime("%Y%m%d"),
                            "open": "400",
                            "high": "410",
                            "low": "395",
                            "close": "405",
                        },
                    ]
                }
            if path == "/api/v1/findata/us/quote/adj-factor":
                return {
                    "rows": [
                        {"trade_date": d3.strftime("%Y%m%d"), "cum_adjfactor": "2"},
                        {"trade_date": d2.strftime("%Y%m%d"), "cum_adjfactor": "2"},
                        {"trade_date": d1.strftime("%Y%m%d"), "cum_adjfactor": "1"},
                        {
                            "trade_date": out_of_window.strftime("%Y%m%d"),
                            "cum_adjfactor": "1",
                        },
                    ]
                }
            raise AssertionError(path)

        def fake_rt_append(_client, dataset_id, codes):
            self.assertEqual(dataset_id, "rt_us_k")
            return {
                "rows": [
                    {
                        "ts_code": "AAPL",
                        "open": "350.63",
                        "high": "354.70",
                        "low": "348.16",
                        "close": "354.05",
                        "pre_close": "350",
                        "source_time": live_stamp,
                        "stale": False,
                    }
                ],
                "missing_codes": [],
            }

        with (
            patch.dict("os.environ", {"FINANCEDB_API_KEY": "fixture-open-key"}),
            patch.object(api, "_proxy_get", new=fake),
            patch("app.quotes.OpenFinanceDbClient.get_realtime", new=fake_rt_append),
        ):
            appended = await api.instrument_history(
                api.identity("AAPL", "us", "", ""), "1y"
            )
        self.assertEqual(
            [p["date"] for p in appended["points"]],
            [str(d1), str(d2), str(d3), str(live_day)],
        )
        self.assertEqual(
            [p["value"] for p in appended["points"][:3]],
            ["277", "304", "350"],
        )
        self.assertEqual(appended["points"][-1]["close"], 354.05)
        self.assertTrue(appended["points"][-1]["live"])
        self.assertEqual(appended["as_of"], str(live_day))
        self.assertEqual(appended["basis"], "qfq")
        self.assertEqual(appended["style"], "candle")

        # Same-day live quote merges into the latest historical bar instead of duplicating.
        same_day_stamp = f"{d3.isoformat()}T15:45:00-05:00"

        def fake_rt_merge(self, dataset_id, codes):
            return {
                "rows": [
                    {
                        "ts_code": "AAPL",
                        "open": "350",
                        "high": "356",
                        "low": "347",
                        "close": "355",
                        "pre_close": "304",
                        "source_time": same_day_stamp,
                        "stale": False,
                    }
                ],
                "missing_codes": [],
            }

        with (
            patch.dict("os.environ", {"FINANCEDB_API_KEY": "fixture-open-key"}),
            patch.object(api, "_proxy_get", new=fake),
            patch("app.quotes.OpenFinanceDbClient.get_realtime", new=fake_rt_merge),
        ):
            merged = await api.instrument_history(
                api.identity("AAPL", "us", "", ""), "1y"
            )
        self.assertEqual(
            [p["date"] for p in merged["points"]],
            [str(d1), str(d2), str(d3)],
        )
        self.assertEqual(merged["points"][-1]["close"], 355)
        self.assertEqual(merged["points"][-1]["high"], 356)
        self.assertEqual(merged["points"][-1]["low"], 347)
        self.assertTrue(merged["points"][-1]["live"])

        # Stale live quote older than latest daily bar must never append to the right.
        stale_stamp = f"{d2.isoformat()}T15:00:00-05:00"

        def fake_rt_stale(self, dataset_id, codes):
            return {
                "rows": [
                    {
                        "ts_code": "AAPL",
                        "open": "300",
                        "high": "305",
                        "low": "299",
                        "close": "303",
                        "source_time": stale_stamp,
                        "stale": False,
                    }
                ],
                "missing_codes": [],
            }

        with (
            patch.dict("os.environ", {"FINANCEDB_API_KEY": "fixture-open-key"}),
            patch.object(api, "_proxy_get", new=fake),
            patch("app.quotes.OpenFinanceDbClient.get_realtime", new=fake_rt_stale),
        ):
            stale_res = await api.instrument_history(
                api.identity("AAPL", "us", "", ""), "1y"
            )
        self.assertEqual(
            [p["date"] for p in stale_res["points"]],
            [str(d1), str(d2), str(d3)],
        )
        self.assertFalse(stale_res["live"])

    async def test_hk_descending_history_window_and_rt_hk_k_source_time(self):
        today = date.today()
        d3 = today - timedelta(days=1)
        d2 = today - timedelta(days=90)
        d1 = today - timedelta(days=170)
        older_1y = today - timedelta(days=300)

        async def fake(path, params=None, **kwargs):
            if path == "/api/v1/findata/hk/quote/daily":
                return {
                    "rows": [
                        {
                            "trade_date": d3.strftime("%Y%m%d"),
                            "open": "602",
                            "high": "610",
                            "low": "598",
                            "close": "605",
                        },
                        {
                            "trade_date": d2.strftime("%Y%m%d"),
                            "open": "560",
                            "high": "570",
                            "low": "555",
                            "close": "565",
                        },
                        {
                            "trade_date": d1.strftime("%Y%m%d"),
                            "open": "525",
                            "high": "528.5",
                            "low": "490",
                            "close": "508",
                        },
                        {
                            "trade_date": older_1y.strftime("%Y%m%d"),
                            "open": "450",
                            "high": "460",
                            "low": "445",
                            "close": "455",
                        },
                    ]
                }
            if path == "/api/v1/findata/hk/quote/adj-factor":
                return {
                    "rows": [
                        {"trade_date": d3.strftime("%Y%m%d"), "cum_adjfactor": "2"},
                        {"trade_date": d2.strftime("%Y%m%d"), "cum_adjfactor": "2"},
                        {"trade_date": d1.strftime("%Y%m%d"), "cum_adjfactor": "2"},
                        {
                            "trade_date": older_1y.strftime("%Y%m%d"),
                            "cum_adjfactor": "1",
                        },
                    ]
                }
            if path == "/api/v1/findata/hk/quote/realtime":
                return {
                    "rows": [
                        {
                            "ts_code": "00700.HK",
                            "open": "606",
                            "high": "615",
                            "low": "604",
                            "close": "612",
                            "pre_close": "605",
                            "source_time": f"{today.isoformat()} 15:30:00",
                            "stale": False,
                        }
                    ]
                }
            raise AssertionError(path)

        with patch.object(api, "_proxy_get", new=fake):
            res_6m = await api.instrument_history(
                api.identity("00700", "hk", "", ""), "6m"
            )
            res_1y = await api.instrument_history(
                api.identity("00700", "hk", "", ""), "1y"
            )
        self.assertEqual(
            [p["date"] for p in res_6m["points"]],
            [str(d1), str(d2), str(d3), str(today)],
        )
        self.assertEqual([p["value"] for p in res_6m["points"][:3]], ["508", "565", "605"])
        self.assertTrue(res_6m["live"])
        self.assertEqual(res_6m["points"][-1]["close"], 612)
        self.assertEqual(res_6m["as_of"], str(today))
        self.assertEqual(
            [p["date"] for p in res_1y["points"]],
            [str(older_1y), str(d1), str(d2), str(d3), str(today)],
        )
        self.assertEqual(res_1y["points"][0]["value"], "227.5")

    async def test_all_asset_classes_descending_open_daily_are_strictly_ascending(self):
        today = date.today()
        d3 = today - timedelta(days=1)
        d2 = today - timedelta(days=5)
        d1 = today - timedelta(days=10)
        desc_ohlc = [
            {
                "trade_date": d3.strftime("%Y%m%d"),
                "open": "109",
                "high": "112",
                "low": "108",
                "close": "110",
            },
            {
                "trade_date": d2.strftime("%Y%m%d"),
                "open": "104",
                "high": "106",
                "low": "103",
                "close": "105",
            },
            {
                "trade_date": d1.strftime("%Y%m%d"),
                "open": "99",
                "high": "101",
                "low": "98",
                "close": "100",
            },
        ]
        seen_paths: dict[str, str] = {}

        async def fake(path, params=None, **kwargs):
            if "realtime" in path:
                if path in {"/api/v1/aspd/quote/realtime", "/api/v1/findata/etf/realtime"}:
                    return {
                        "rows": [
                            {
                                "ts_code": (params or {}).get("symbols"),
                                "open": "111",
                                "high": "115",
                                "low": "110",
                                "close": "114",
                                "source_time": f"{today.isoformat()} 14:30:00",
                            }
                        ]
                    }
                return {"rows": []}
            seen_paths[str((params or {}).get("ts_code") or path)] = path
            return {"rows": desc_ohlc}

        from types import SimpleNamespace

        def fake_open_rows(self, dataset_id, **kwargs):
            if dataset_id == "metal_indicator_daily":
                return SimpleNamespace(
                    rows=[
                        {"trade_date": d3.strftime("%Y%m%d"), "xau_usd": "2650"},
                        {"trade_date": d2.strftime("%Y%m%d"), "xau_usd": "2620"},
                        {"trade_date": d1.strftime("%Y%m%d"), "xau_usd": "2600"},
                    ],
                    next_cursor=None,
                    fields=["trade_date", "xau_usd"],
                )
            raise AssertionError(dataset_id)

        def fake_rt_empty(self, dataset_id, codes):
            return {"rows": [], "missing_codes": list(codes)}

        cases = [
            ("a_share", api.identity("600519", "stock", "SH", ""), "/api/v1/findata/stock/quote/daily", True),
            ("etf", api.identity("510300", "etf", "SH", ""), "/api/v1/findata/etf/daily", True),
            ("cn_index", api.resolve_asset_identity("000300.SH").identity, "/api/v1/findata/index/quote/daily", False),
            ("sw_index", api.resolve_asset_identity("801010.SI").identity, "/api/v1/findata/index/sector/sw", False),
            ("cb", api.identity("113001", "stock", "SH", ""), "/api/v1/findata/cb/daily", False),
            ("repo", api.identity("204001", "stock", "SH", ""), "/api/v1/findata/bond/repo", False),
            ("sge_gold", api.identity("AU9999", "metal", "", ""), "/api/v1/findata/spot/gold/daily", False),
            ("hk_index", api.AssetIdentity("HK", "HKEX", "index", "on_exchange", "HSI", "test", "explicit"), "/api/v1/findata/index/quote/global", False),
            ("us_index", api.identity("SPX", "us", "", ""), "/api/v1/findata/index/quote/global", False),
        ]
        with (
            patch.dict("os.environ", {"FINANCEDB_API_KEY": "fixture-open-key"}),
            patch.object(api, "_proxy_get", new=fake),
            patch("app.open_financedb.OpenFinanceDbClient.get_rows", new=fake_open_rows),
            patch("app.quotes.OpenFinanceDbClient.get_realtime", new=fake_rt_empty),
        ):
            for label, asset, expected_source, expect_live in cases:
                with self.subTest(case=label):
                    res = await api.instrument_history(asset, "1m")
                    self.assertEqual(res["source"], expected_source)
                    dates = [p["date"] for p in res["points"]]
                    expected_dates = (
                        [str(d1), str(d2), str(d3), str(today)]
                        if expect_live
                        else [str(d1), str(d2), str(d3)]
                    )
                    self.assertEqual(dates, expected_dates)
                    self.assertEqual(res["live"], expect_live)
                    self.assertEqual(res["as_of"], expected_dates[-1])

            xau = await api.instrument_history(api.identity("XAUUSD", "metal", "", ""), "1m")
            self.assertEqual([p["date"] for p in xau["points"]], [str(d1), str(d2), str(d3)])
            self.assertEqual([p["value"] for p in xau["points"]], ["2600", "2620", "2650"])

    async def test_stock_detail_risk_metrics_handle_descending_and_duplicate_daily_rows(self):
        # Ascending closes: 100 -> 120 -> 90 -> 108 -> max drawdown is (120-90)/120 = 25%.
        # If evaluated in descending order (108 -> 90 -> 120 -> 100), drawdown would be 16.67%.
        async def fake_read(path, params=None, **kwargs):
            if str(path).endswith("/daily-basic"):
                return {
                    "rows": [
                        {
                            "trade_date": "20261204",
                            "pe_ttm": "20",
                            "pb": "5",
                        }
                    ]
                }, None
            if str(path).endswith("/quote/daily"):
                return {
                    "rows": [
                        {"trade_date": "20261204", "close": "108"},
                        {"trade_date": "20261203", "close": "90"},
                        {"trade_date": "20261203", "close": "90"},
                        {"trade_date": "20261202", "close": "120"},
                        {"trade_date": "20261201", "close": "100"},
                    ]
                }, None
            if str(path).endswith("/quote/adj-factor"):
                return {
                    "rows": [
                        {"trade_date": "20261204", "adj_factor": "2"},
                        {"trade_date": "20261203", "adj_factor": "2"},
                        {"trade_date": "20261202", "adj_factor": "2"},
                        {"trade_date": "20261201", "adj_factor": "2"},
                    ]
                }, None
            if str(path).endswith("/basic"):
                return {"rows": [{"name": "贵州茅台"}]}, None
            return {"rows": []}, None

        from app.open_financedb import OpenFinanceDbError

        with (
            patch.object(api, "read", side_effect=fake_read),
            patch(
                "app.open_financedb.OpenFinanceDbClient.get_rows",
                side_effect=OpenFinanceDbError("missing_api_key"),
            ),
        ):
            detail = await api.stock_detail(api.identity("600519", "stock", "SH", ""))
        metrics = {item["key"]: item for item in detail["metrics"]}
        self.assertEqual(metrics["max_drawdown_250d"]["value"], "25")
        self.assertIsNotNone(metrics["volatility_250d"]["value"])


if __name__ == "__main__":
    unittest.main()
