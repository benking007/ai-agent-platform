"""Unified security identity resolution contracts."""

from __future__ import annotations

import unittest

from app.asset_identity import get_asset_identity_resolver, resolve_asset_identity


class AssetIdentityRuleTests(unittest.TestCase):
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

        self.assertEqual((hk.market, hk.normalized_code), ("HK", "00700"))
        self.assertEqual((us.market, us.normalized_code), ("US", "BRK.B"))
        self.assertEqual(resolve_asset_identity("NYSE:BRK.B").exchange, "NYSE")
        self.assertEqual(sh_index.asset_kind, "index")
        self.assertEqual(sz_index.asset_kind, "index")
        self.assertEqual((sh_etf.asset_kind, sh_etf.exchange), ("etf", "XSHG"))
        self.assertEqual((sz_etf.asset_kind, sz_etf.exchange), ("etf", "XSHE"))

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

    def test_directory_precedes_fallback_and_reports_cross_market_duplicate(self) -> None:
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


if __name__ == "__main__":
    unittest.main()
