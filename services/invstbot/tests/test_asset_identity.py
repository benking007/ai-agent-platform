"""Unified security identity resolution contracts."""

from __future__ import annotations

import unittest

from app.asset_identity import (
    get_asset_identity_resolver,
    resolve_asset_identity,
    validate_symbols,
)
from app.chat_schemas import ChatIn


class AssetIdentityRuleTests(unittest.TestCase):
    def test_global_metals_and_conflicting_equity_declarations(self):
        for code in ("XAUUSD", "XAGUSD"):
            result = resolve_asset_identity(f" {code.lower()} ")
            self.assertTrue(result.resolved)
            self.assertEqual(result.normalized_code, code)
            self.assertEqual(result.market, "GLOBAL")
            self.assertEqual(result.exchange, "")
            self.assertEqual(result.asset_kind, "metal")
            self.assertEqual(result.output("ts_code"), code)
            for hints in (
                {"market": "US"},
                {"asset_kind": "equity"},
                {"exchange": "NASDAQ"},
            ):
                self.assertTrue(resolve_asset_identity(code, **hints).ambiguous)
        self.assertFalse(resolve_asset_identity("AAPL", asset_kind="metal").resolved)

    def test_validate_symbols_keeps_supported_formats_in_order(self) -> None:
        symbols = validate_symbols(
            [
                " 600519 ",
                "000001.sz",
                "430047.BJ",
                "000001.of",
                "00700.HK",
                "aapl",
                "$brk.b",
                "510300",
                "000300.CSI",
                "801010.si",
                "sh688981",
                "HK00700",
            ]
        )

        self.assertEqual(
            symbols,
            [
                "600519",
                "000001.SZ",
                "430047.BJ",
                "000001.OF",
                "00700.HK",
                "AAPL",
                "$BRK.B",
                "510300",
                "000300.CSI",
                "801010.SI",
                "SH688981",
                "HK00700",
            ],
        )

    def test_validate_symbols_drops_invalid_with_warning_and_deduplicates(self) -> None:
        with self.assertLogs("app.asset_identity", level="WARNING") as captured:
            symbols = validate_symbols(
                [
                    " aapl ",
                    "AAPL",
                    "600519.sh",
                    "600519.SH",
                    "bad symbol!",
                    "600519.X",
                    "代码：【600519】",
                    "1234",
                    "",
                ]
            )

        self.assertEqual(symbols, ["AAPL", "600519.SH"])
        self.assertEqual(len(captured.records), 5)
        self.assertTrue(
            all("invalid symbol dropped" in row.message for row in captured.records)
        )

    def test_chat_body_exposes_only_normalized_symbols(self) -> None:
        with self.assertLogs("app.asset_identity", level="WARNING"):
            body = ChatIn(
                message="分析标的",
                symbols=[
                    " 600519.sh ",
                    "600519.SH",
                    "bad symbol!",
                    "aapl",
                    600519,
                    None,
                ],
            )

        self.assertEqual(body.symbols, ["600519.SH", "AAPL"])

    def test_a_share_exchange_segments(self) -> None:
        cases = {
            "569001": "XSHG",
            "600519": "XSHG",
            "688981": "XSHG",
            "430047": "BSE",
            "832876": "BSE",
            "000001": "XSHE",
            "300750": "XSHE",
        }
        for symbol, exchange in cases.items():
            with self.subTest(symbol=symbol):
                result = resolve_asset_identity(symbol, asset_kind="equity")
                self.assertTrue(result.resolved)
                self.assertEqual(result.market, "CN")
                self.assertEqual(result.exchange, exchange)

    def test_hk_us_index_and_etf(self) -> None:
        hk = resolve_asset_identity("00700")
        us = resolve_asset_identity("$brk.b")
        sh_index = resolve_asset_identity("000300.SH")
        sz_index = resolve_asset_identity("399006.SZ")
        sh_etf = resolve_asset_identity("510300")
        sz_etf = resolve_asset_identity("159915")

        self.assertTrue(hk.ambiguous)
        self.assertEqual({item.market for item in hk.candidates}, {"HK"})
        self.assertEqual({item.normalized_code for item in hk.candidates}, {"00700"})
        self.assertGreater(len({item.asset_kind for item in hk.candidates}), 1)
        self.assertTrue(us.ambiguous)
        self.assertEqual({item.normalized_code for item in us.candidates}, {"BRK.B"})
        self.assertTrue(all(item.exchange == "" for item in us.candidates))
        nyse = resolve_asset_identity("NYSE:BRK.B")
        self.assertTrue(all(item.exchange == "NYSE" for item in nyse.candidates))
        self.assertEqual(sh_index.asset_kind, "index")
        self.assertEqual(sz_index.asset_kind, "index")
        self.assertEqual((sh_etf.asset_kind, sh_etf.exchange), ("etf", "XSHG"))
        self.assertEqual((sz_etf.asset_kind, sz_etf.exchange), ("etf", "XSHE"))

    def test_us_without_venue_is_ambiguous_and_not_nasdaq(self) -> None:
        bare = resolve_asset_identity("AAPL")
        prefixed = resolve_asset_identity("US:AAPL")

        for result in (bare, prefixed):
            self.assertTrue(result.ambiguous)
            self.assertFalse(result.resolved)
            self.assertIsNone(result.exchange)
            self.assertTrue(result.candidates)
            self.assertTrue(all(item.market == "US" for item in result.candidates))
            self.assertTrue(all(item.exchange == "" for item in result.candidates))
            self.assertNotIn("NASDAQ", {item.exchange for item in result.candidates})
            self.assertGreater(len({item.asset_kind for item in result.candidates}), 1)
        hinted = resolve_asset_identity("AAPL", exchange="NYSE", asset_kind="equity")
        self.assertTrue(hinted.resolved)
        self.assertEqual(hinted.exchange, "NYSE")

    def test_hk_type_comes_from_master_not_equity_default(self) -> None:
        bare = resolve_asset_identity("02800")
        self.assertTrue(bare.ambiguous)
        self.assertNotEqual(bare.asset_kind, "equity")
        self.assertIn("etf", {item.asset_kind for item in bare.candidates})
        self.assertIn("index", {item.asset_kind for item in bare.candidates})

        tracker = resolve_asset_identity(
            "02800.HK",
            records=[
                {
                    "code": "02800",
                    "name": "盈富基金",
                    "type": "hk",
                    "market": "HK",
                    "exchange": "HKEX",
                    "instrument_type": "etf",
                }
            ],
        )
        self.assertTrue(tracker.resolved)
        self.assertEqual(tracker.asset_kind, "etf")
        self.assertEqual(tracker.exchange, "HKEX")
        self.assertNotEqual(tracker.asset_kind, "equity")

        unnamed = resolve_asset_identity("恒生ETF")
        self.assertFalse(unnamed.resolved)
        self.assertEqual(unnamed.candidates, ())

    def test_us_venue_comes_from_master_including_blank(self) -> None:
        listed = resolve_asset_identity(
            "AAPL",
            records=[
                {
                    "code": "AAPL",
                    "name": "Apple",
                    "type": "us",
                    "market": "US",
                    "exchange": "NYSE",
                    "instrument_type": "equity",
                }
            ],
        )
        blank = resolve_asset_identity(
            "AAPL",
            records=[
                {
                    "code": "AAPL",
                    "name": "Apple",
                    "type": "us",
                    "market": "US",
                    "exchange": "",
                    "instrument_type": "equity",
                }
            ],
        )

        self.assertTrue(listed.resolved)
        self.assertEqual((listed.exchange, listed.asset_kind), ("NYSE", "equity"))
        self.assertTrue(blank.resolved)
        self.assertEqual(blank.exchange, "")
        self.assertNotEqual(blank.exchange, "NASDAQ")

    def test_search_row_without_exchange_keeps_exchange_suffix(self) -> None:
        """A ts_code-only row is not a stated blank venue."""
        sh = resolve_asset_identity(
            "600519.SH",
            asset_kind="equity",
            records=[{"ts_code": "600519.SH", "name": "贵州茅台"}],
        )
        hk = resolve_asset_identity(
            "00700.HK",
            asset_kind="equity",
            records=[{"ts_code": "00700.HK", "name": "腾讯控股"}],
        )

        self.assertTrue(sh.resolved)
        self.assertEqual(sh.exchange, "XSHG")
        self.assertEqual(sh.output("ts_code"), "600519.SH")
        self.assertTrue(hk.resolved)
        self.assertEqual(hk.exchange, "HKEX")
        self.assertEqual(hk.output("ts_code"), "00700.HK")

    def test_fund_listing_rules_keep_legacy_routing(self) -> None:
        cases = {
            "510300": ("etf", "XSHG", "510300.SH"),
            "600000": ("etf", "XSHG", "600000.SH"),
            "159915": ("etf", "XSHE", "159915.SZ"),
            "005827": ("fund", "OF", "005827.OF"),
        }
        for symbol, expected in cases.items():
            with self.subTest(symbol=symbol):
                result = resolve_asset_identity(symbol, asset_kind="fund")
                self.assertEqual(
                    (result.asset_kind, result.exchange, result.output("ts_code")),
                    expected,
                )
        explicit = resolve_asset_identity("000001.OF", asset_kind="fund")
        self.assertEqual(explicit.listing_type, "off_exchange")

    def test_noisy_input_and_declaration_override_fallback(self) -> None:
        noisy = resolve_asset_identity("代码：【600519】", asset_kind="equity")
        declared = resolve_asset_identity(
            "600519", asset_kind="equity", market="CN", exchange="XSHE"
        )

        self.assertEqual(noisy.normalized_code, "600519")
        self.assertEqual(noisy.output("realtime"), "sh600519")
        self.assertTrue(declared.resolved)
        self.assertEqual(declared.exchange, "XSHE")
        self.assertEqual(declared.output("realtime"), "sz600519")

    def test_directory_precedes_fallback_and_reports_cross_market_duplicate(
        self,
    ) -> None:
        records = [
            {
                "code": "00700",
                "name": "CN duplicate",
                "type": "stock",
                "market": "CN",
                "exchange": "XSHE",
            },
            {
                "code": "00700",
                "name": "Tencent",
                "type": "hk",
                "market": "HK",
                "exchange": "HKEX",
            },
        ]
        ambiguous = get_asset_identity_resolver().resolve("00700", records=records)

        self.assertTrue(ambiguous.ambiguous)
        self.assertFalse(ambiguous.resolved)
        self.assertEqual({item.market for item in ambiguous.candidates}, {"CN", "HK"})
        declared = get_asset_identity_resolver().resolve(
            "00700", market="HK", asset_kind="equity", records=records
        )
        self.assertTrue(declared.resolved)
        self.assertEqual(declared.identity.name, "Tencent")

    def test_explicit_suffix_conflict_is_not_silently_selected(self) -> None:
        result = resolve_asset_identity(
            "600519.SH", asset_kind="equity", exchange="XSHE"
        )
        self.assertTrue(result.ambiguous)
        self.assertEqual(result.reason, "declaration_conflict")
        self.assertIsNone(result.identity)

    def test_venue_market_aliases_map_to_cn_without_conflict(self) -> None:
        for market in ("SH", "SZ", "BJ"):
            result = resolve_asset_identity("600519", market=market, asset_kind="equity")
            self.assertTrue(result.resolved, market)
            self.assertEqual(result.identity.market, "CN")
            self.assertEqual(result.reason, "fallback")


if __name__ == "__main__":
    unittest.main()
