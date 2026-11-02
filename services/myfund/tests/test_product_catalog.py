"""Identity, privacy and bounded text lookup contracts; no live market calls."""

import unittest
from unittest.mock import patch, MagicMock

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app import product_catalog as api
from app.auth import get_current_user


def target(symbol, name, kind="stock", market="CN", exchange="SH"):
    return dict(symbol=symbol, name=name, type=kind, market=market, exchange=exchange)


PRODUCTS = [
    target("600519", "贵州茅台"),
    target("02268", "药明合联", "hk", "HK", "HKEX"),
    target("00700", "腾讯控股", "hk", "HK", "HKEX"),
    target("AAPL", "苹果", "us", "US", ""),
    target("BRK.B", "Berkshire Hathaway Inc.", "us", "US", "NYSE"),
    target("000001", "平安银行", "stock", "CN", "SZ"),
    target("000001", "华夏成长混合", "fund", "CN", "OF"),
    target("XAUUSD", "伦敦金", "metal", "GLOBAL", "SPOT"),
    target("AI", "C3.ai", "us", "US", ""),
]


class ProductCatalogTests(unittest.TestCase):
    def setUp(self):
        self.index = api.ProductIndex(PRODUCTS)

    def test_names_tickers_share_classes_and_qualified_codes(self):
        text = "贵州茅台600519，茅台、02268.HK、hk00700、腾讯、AAPL、BRK.B，现货黄金 XAU/USD。"
        found = {m["text"]: m["targets"] for m in self.index.matches(text)}
        self.assertEqual(found["贵州茅台"][0]["symbol"], "600519")
        self.assertEqual(found["600519"][0]["exchange"], "SH")
        self.assertEqual(found["02268.HK"][0]["market"], "HK")
        self.assertEqual(found["hk00700"][0]["symbol"], "00700")
        self.assertEqual(found["BRK.B"][0]["symbol"], "BRK.B")
        self.assertEqual(found["现货黄金"][0]["type"], "metal")

    def test_ambiguous_stock_fund_code_returns_both_without_guessing(self):
        found = self.index.matches("比较 000001 与 000001.OF")
        bare = next(m for m in found if m["text"] == "000001")
        self.assertEqual({p["type"] for p in bare["targets"]}, {"stock", "fund"})
        specific = next(m for m in found if m["text"] == "000001.OF")
        self.assertEqual(len(specific["targets"]), 1)
        self.assertEqual(specific["targets"][0]["type"], "fund")

    def test_numbers_emails_urls_common_acronyms_and_lowercase_words_are_not_tickers(
        self,
    ):
        found = self.index.matches(
            "AI PE ROE API aapl 16005190 600519.00 600519元 userAAPL@example.com https://test.example/AAPL"
        )
        self.assertEqual(found, [])
        self.assertEqual(self.index.matches("$AI")[0]["targets"][0]["symbol"], "AI")

    def test_types_follow_metadata_and_missing_us_venue_stays_unknown(self):
        self.assertIsNone(
            api.product_target(
                {"code": "00700", "type": "hk", "instrument_type": "index"}
            )
        )
        self.assertIsNone(
            api.product_target(
                {"code": "00700", "type": "hk", "governance_flag": "quarantine"}
            )
        )
        etf = api.product_target(
            {"code": "510300", "type": "fund", "market": "CN", "exchange": "XSHG"}
        )
        self.assertEqual(etf["type"], "etf")
        self.assertEqual(etf["exchange"], "SH")
        self.assertEqual(
            api.product_target({"symbol": "BRK.B", "type": "us"})["exchange"], ""
        )

    def test_fund_rows_keep_off_exchange_identity_and_do_not_accept_unsafe_codes(self):
        funds = api.fund_products(
            {
                "data": {
                    "items": [
                        {"code": "000001", "name": "华夏成长混合"},
                        {"code": "https://evil.test"},
                    ]
                }
            }
        )
        self.assertEqual(funds, [target("000001", "华夏成长混合", "fund", "CN", "OF")])

    def test_batch_endpoint_requires_auth_bounds_requests_and_does_not_return_infrastructure(
        self,
    ):
        app = FastAPI()
        app.include_router(api.router)
        client = TestClient(app)
        self.assertIn(
            client.post(
                "/api/instruments/mentions", json={"texts": ["02268"]}
            ).status_code,
            [401, 403],
        )
        app.dependency_overrides[get_current_user] = lambda: {"id": 1}
        with patch.object(api, "catalogue", return_value=(self.index, False)):
            data = client.post(
                "/api/instruments/mentions", json={"texts": ["药明合联 02268", "AAPL"]}
            )
            self.assertEqual(data.status_code, 200)
            self.assertEqual(len(data.json()["results"]), 2)
            self.assertNotIn("source", str(data.json()))
            for body in (
                {"texts": []},
                {"texts": ["x"] * 41},
                {"texts": ["x" * 100001]},
            ):
                self.assertEqual(
                    client.post("/api/instruments/mentions", json=body).status_code, 422
                )

    def test_fund_failure_keeps_previous_funds_but_refreshes_listed_products(self):
        fresh = target("600570", "恒生电子")
        conn = MagicMock()
        with patch.object(api, "_snapshot", self.index), patch.object(
            api, "get_conn", return_value=conn
        ), patch.object(api, "local_products", return_value=[fresh]), patch.object(
            api,
            "_load_funds",
            side_effect=RuntimeError("private service configuration"),
        ):
            api._refresh_catalogue()
            symbols = {p["symbol"] for p in api._snapshot.products}
            self.assertIn("600570", symbols)
            self.assertIn("000001", symbols)
            self.assertEqual(len(api._snapshot.matches("华夏成长混合")), 1)


if __name__ == "__main__":
    unittest.main()
