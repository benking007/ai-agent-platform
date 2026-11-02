"""Provider normalization and field mapping without installing/calling yfinance."""

import sys
import types
import unittest
from pathlib import Path
from unittest.mock import patch, AsyncMock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from clients import web_quote_yf as client


class DetailProviderContractTests(unittest.TestCase):
    def test_share_classes_survive_provider_normalization(self):
        self.assertEqual(client.normalize_symbol("BRK.B", "US"), "BRK-B")
        self.assertEqual(client.normalize_symbol("BRK.B.US", "US"), "BRK-B")
        self.assertEqual(client.normalize_symbol("BF.B.NYSE", "US"), "BF-B")
        self.assertEqual(client.normalize_symbol("AAPL.NASDAQ", "US"), "AAPL")
        self.assertEqual(client.normalize_symbol("00700.HK", "HK"), "0700.HK")

    def test_financial_currency_and_ratios_are_exposed_without_implicit_units(self):
        provider = types.SimpleNamespace(
            Ticker=lambda _: types.SimpleNamespace(
                info={
                    "currentPrice": 10,
                    "currency": "HKD",
                    "financialCurrency": "CNY",
                    "priceToBook": 1.5,
                    "returnOnEquity": 0.13,
                    "grossMargins": 0.25,
                    "profitMargins": 0,
                    "regularMarketTime": 1793601000,
                    "numberOfAnalystOpinions": 9,
                }
            )
        )
        with patch.dict(sys.modules, {"yfinance": provider}):
            value = client._fetch_from_yfinance("0700.HK")
        self.assertEqual(value["financial_currency"], "CNY")
        self.assertEqual(value["roe_ratio"], 0.13)
        self.assertEqual(value["net_margin_ratio"], 0)
        self.assertEqual(value["price_to_book"], 1.5)
        self.assertEqual(value["quote_time_epoch"], 1793601000)
        self.assertEqual(value["n_analysts"], 9)
        self.assertNotIn("eps_coverage", value)

    def test_three_year_history_is_accepted_and_request_is_bounded(self):
        from routes import web_quote_routes as routes
        from fastapi import FastAPI
        from fastapi.testclient import TestClient

        app = FastAPI()
        app.include_router(routes.router)
        with patch.object(routes, "_hist_cache_get", return_value=None), patch.object(
            routes, "_hist_cache_put"
        ), patch.object(
            routes,
            "_throttled_yf_call",
            new=AsyncMock(
                return_value={
                    "success": True,
                    "points": [{"date": "2026-01-01", "close": 10}],
                }
            ),
        ) as fetch:
            browser = TestClient(app)
            self.assertEqual(
                browser.get(
                    "/api/v1/web/history",
                    params={"symbol": "BRK.B", "market": "US", "days": 1096},
                ).status_code,
                200,
            )
            self.assertEqual(fetch.call_args.args[3], 1096)
            self.assertEqual(
                browser.get(
                    "/api/v1/web/history", params={"symbol": "AAPL", "days": 1101}
                ).status_code,
                422,
            )
        self.assertEqual(routes._period_for_days(1096), "5y")

    def test_persisted_cache_has_original_fetch_time(self):
        stored = {}
        with patch.object(client, "_cache_get", return_value=None), patch.object(
            client, "_cache_put", side_effect=lambda key, data: stored.update(data)
        ), patch.object(
            client, "_fetch_from_yfinance", return_value={"price": 10, "success": True}
        ), patch.object(
            client, "THROTTLE_SEC", 0
        ), patch.object(
            client, "_cooldown_until_ts", 0
        ):
            result = client.fetch_web_quote("AAPL", "US")
        self.assertEqual(stored["_fetched_at"], result["_fetched_at"])


if __name__ == "__main__":
    unittest.main()
