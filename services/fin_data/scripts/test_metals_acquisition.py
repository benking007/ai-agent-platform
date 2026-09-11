"""Offline acquisition regressions; never imports DB or runs live fetchers."""

import unittest
from pathlib import Path

from calculate_metals_import_spread import import_cost
from parse_metals_dashboard import parse_html
from probe_global_metals_etf import ishares_history, ishares_snapshot, spdr_history

SAMPLES = Path(__file__).resolve().parents[1] / "docs" / "metals_phase1_samples"


class AcquisitionTest(unittest.TestCase):
    def test_dashboard_preserves_missing_inventory_and_conflicting_views(self):
        result = parse_html((SAMPLES / "dashboard.html").read_text())
        self.assertEqual(len(result["domestic"]), 4)
        self.assertEqual(result["domestic"][1]["contract"], "AU2612")
        self.assertIsNone(result["domestic"][1]["percentile_10y"])
        self.assertTrue(
            all(
                x["status"] == "no_data" and x["as_of"] is None
                for x in result["inventory"]
            )
        )
        self.assertTrue(all(x["view_conflict"] for x in result["research"]))
        self.assertEqual(len(result["curves"]), 12)
        self.assertEqual(result["holdings_raw"][0]["rows"][0]["多单"], "91,047")

    def test_changed_layout_surfaces_missing_sections(self):
        result = parse_html("<html><p>upstream maintenance</p></html>")
        self.assertEqual(result["domestic"], [])
        self.assertIsNone(result["source_updated_at"])
        self.assertGreaterEqual(len(result["warnings"]), 6)

    def test_units_and_tax(self):
        self.assertAlmostEqual(import_cost("AU", 31.1034768, 7), 9)
        self.assertAlmostEqual(import_cost("AG", 31.1034768, 7), 8210)
        with self.assertRaises(ValueError):
            import_cost("AG", -1, 7)

    def test_ishares_snapshot_uses_field_local_date(self):
        snapshot = ishares_snapshot(
            b"<p>Sep 11, 2026</p><p>Tonnes in Trust 1,234.56 as of Sep 10, 2026</p>"
        )
        self.assertEqual(snapshot["tons_date"], "2026-09-10")
        self.assertEqual(snapshot["tons"], 1234.56)
        self.assertIsNone(snapshot["ounces"])

    def test_real_ishares_history_and_flow(self):
        rows = ishares_history((SAMPLES / "etf_raw" / "slv_history.dat").read_bytes())
        self.assertEqual(rows[0]["date"], "2006-04-21")
        self.assertEqual(rows[-1]["shares_change"], -800000)
        self.assertAlmostEqual(rows[-1]["flow_usd_share_proxy"], -47488273.6)

    def test_gldm_own_sheet_and_tonnage_change(self):
        rows = spdr_history((SAMPLES / "etf_raw" / "gldm.xlsx").read_bytes(), "gldm")
        self.assertEqual(rows[0]["date"], "2018-06-26")
        self.assertAlmostEqual(rows[-1]["tons"], 227.68)
        self.assertAlmostEqual(rows[-1]["change_tons"], 1.22)


if __name__ == "__main__":
    unittest.main()
