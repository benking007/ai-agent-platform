"""Offline silver-factor regressions: frozen SLV flow sample, no DB writes."""

from __future__ import annotations

import json
import sys
import unittest
from datetime import date, timedelta
from pathlib import Path

from fastapi import FastAPI
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from silver_factors.factor_core import (
    BAND_HI,
    FACTOR_KEYS,
    METHOD,
    READ_GUIDE_MAX_LEN,
    READINESS_VALUES,
    band_state,
    build_read_guide,
    catalog_threshold_markers,
    compute_silver_etf_flow,
    flow_frame_from_rows,
    rows_as_of,
)


def _days(n: int, start: date = date(2024, 1, 2)) -> list[str]:
    out = []
    day = start
    while len(out) < n:
        if day.weekday() < 5:
            out.append(day.isoformat())
        day += timedelta(days=1)
    return out


def _flow_rows(dates: list[str], values: list[float | None]) -> list[dict]:
    return [
        {
            "ticker": "SLV",
            "as_of": day,
            "method": METHOD,
            "flow_usd": value,
            "delta_tons": None,
        }
        for day, value in zip(dates, values)
    ]


class SilverFactorCoreTests(unittest.TestCase):
    def test_five_day_sum_then_t1_lag_on_frozen_sample(self):
        dates = _days(10)
        values = [1.0] * 5 + [2.0] * 5
        rows = compute_silver_etf_flow(_flow_rows(dates, values))
        self.assertEqual(len(rows), 10)
        by_date = {row["date"]: row for row in rows}
        # flow5[d5]=5, d6=6, … d10=10；T-1 后 d10=9
        self.assertIsNone(by_date[dates[4]]["value"])
        self.assertAlmostEqual(by_date[dates[5]]["value"], 5.0)
        self.assertAlmostEqual(by_date[dates[9]]["value"], 9.0)
        self.assertEqual(by_date[dates[9]]["state"], "未就绪")
        self.assertIn("吨数代理缺腿不填0", by_date[dates[9]]["note"])
        self.assertIn("shares_nav_proxy", by_date[dates[9]]["note"])
        self.assertIn("T-1", by_date[dates[9]]["note"])

    def test_null_flow_is_not_filled_with_zero(self):
        dates = _days(8)
        values = [1.0, 1.0, 1.0, 1.0, None, 1.0, 1.0, 1.0]
        rows = compute_silver_etf_flow(_flow_rows(dates, values))
        # 窗口含 NaN 时 5 日累计不就绪，不得把缺测当 0 凑满 5 日
        self.assertIsNone(rows[4]["value"])
        self.assertIsNone(rows[5]["value"])
        self.assertTrue(all(row["value"] in (None, 5.0) or row["value"] != 0.0 for row in rows[:6]))

    def test_tonnage_proxy_absence_does_not_inject_zero_leg(self):
        frame = flow_frame_from_rows(
            [
                {
                    "ticker": "SLV",
                    "as_of": "2026-09-10",
                    "method": "tonnage_price_proxy",
                    "flow_usd": 0.0,
                    "delta_tons": None,
                },
                {
                    "ticker": "SLV",
                    "as_of": "2026-09-10",
                    "method": METHOD,
                    "flow_usd": -5221070.0,
                    "delta_tons": None,
                },
            ]
        )
        self.assertEqual(len(frame), 1)
        self.assertAlmostEqual(float(frame.iloc[0]["flow_usd"]), -5221070.0)

    def test_percentile_and_band_on_long_frozen_series(self):
        dates = _days(80)
        values = [0.0] * 70 + [100.0] * 10
        rows = compute_silver_etf_flow(_flow_rows(dates, values), tons_available=False)
        last = rows[-1]
        self.assertIsNotNone(last["value"])
        self.assertGreater(last["value"], 0)
        self.assertIsNotNone(last["percentile"])
        self.assertGreater(last["percentile"], BAND_HI)
        self.assertEqual(last["state"], "偏高")
        self.assertEqual(band_state(12.0), "偏低")
        self.assertEqual(band_state(50.0), "正常")
        self.assertEqual(band_state(None), "未就绪")

    def test_rows_as_of_picks_last_on_or_before(self):
        dates = _days(12)
        values = [1.0] * 12
        history = compute_silver_etf_flow(_flow_rows(dates, values))
        picked = rows_as_of(history, dates[9])
        self.assertEqual(len(picked), 1)
        self.assertEqual(picked[0]["date"], dates[9])
        empty = rows_as_of(history, "2020-01-01")
        self.assertEqual(empty, [])

    def test_read_guide_fields_and_thresholds(self):
        active = build_read_guide(
            "silver_etf_flow",
            {"value": -5221070.1234, "percentile": 42.0, "state": "正常"},
        )
        self.assertEqual(active["readiness"], "active")
        self.assertEqual(set(active["read_guide"]), {"rule", "reading", "caveat"})
        for field in active["read_guide"].values():
            self.assertTrue(0 < len(field) <= READ_GUIDE_MAX_LEN)
        self.assertIn(">80", active["read_guide"]["rule"])
        self.assertIn("<20", active["read_guide"]["rule"])
        self.assertIn("T-1", active["read_guide"]["rule"])
        self.assertIn("正常", active["read_guide"]["reading"])
        self.assertIn("吨数缺腿不填0", active["read_guide"]["caveat"])
        missing = build_read_guide(
            "silver_etf_flow",
            {"value": None, "percentile": None, "state": "未就绪"},
        )
        self.assertEqual(missing["readiness"], "unavailable")
        no_pct = build_read_guide(
            "silver_etf_flow",
            {"value": 1.0, "percentile": None, "state": "未就绪"},
        )
        self.assertEqual(no_pct["readiness"], "active")
        self.assertIn("分位未就绪", no_pct["read_guide"]["reading"])

    def test_catalog_desc_contains_core_thresholds(self):
        catalog_path = ROOT / "factors" / "silver_factor_catalog.json"
        items = json.loads(catalog_path.read_text(encoding="utf-8"))
        by_name = {item["factor_name"]: item["factor_desc"] for item in items}
        markers = catalog_threshold_markers()
        self.assertEqual(set(markers), set(FACTOR_KEYS))
        for key, tokens in markers.items():
            desc = by_name[key]
            missing = [token for token in tokens if token not in desc]
            self.assertFalse(missing, f"{key}: catalog 缺少 {missing}")


class SilverFactorsEndpointTests(unittest.TestCase):
    def _client(self, rows=None, error=None):
        from composite_routes import silver_factors as route

        def fake_collect(as_of, factor_key=None, **_kwargs):
            if error is not None:
                raise error
            return rows_as_of(list(rows or []), as_of, factor_key)

        route.collect_silver_factors = fake_collect
        app = FastAPI()
        app.include_router(route.router)
        return TestClient(app)

    def test_endpoint_payload_and_read_guide(self):
        dates = _days(80)
        values = [0.0] * 70 + [100.0] * 10
        history = compute_silver_etf_flow(_flow_rows(dates, values))
        client = self._client(history)
        response = client.get("/silver-factors")
        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertTrue(body["success"])
        self.assertEqual(body["source"], "db:global_metal_etp_flow+global_metal_etp_holdings")
        self.assertEqual(body["as_of"], dates[-1])
        self.assertEqual(len(body["items"]), 1)
        item = body["items"][0]
        self.assertEqual(item["key"], "silver_etf_flow")
        self.assertIn(item["readiness"], READINESS_VALUES)
        self.assertEqual(set(item["read_guide"]), {"rule", "reading", "caveat"})
        for field in item["read_guide"].values():
            self.assertTrue(0 < len(field) <= READ_GUIDE_MAX_LEN)
        self.assertIsNotNone(item["value"])
        self.assertIsNotNone(item["percentile"])
        self.assertEqual(item["state"], "偏高")

    def test_bad_date_and_factor_and_empty(self):
        client = self._client([])
        bad_date = client.get("/silver-factors", params={"date": "2026-09-10"})
        self.assertEqual(bad_date.status_code, 400)
        bad_factor = client.get("/silver-factors", params={"factor": "gold_gsr"})
        self.assertEqual(bad_factor.status_code, 400)
        missing = client.get("/silver-factors")
        self.assertEqual(missing.status_code, 404)

    def test_db_failure_degrades(self):
        client = self._client(error=RuntimeError("db down"))
        response = client.get("/silver-factors")
        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertFalse(body["success"])
        self.assertTrue(body["degraded"])
        self.assertEqual(body["items"], [])


if __name__ == "__main__":
    unittest.main()
