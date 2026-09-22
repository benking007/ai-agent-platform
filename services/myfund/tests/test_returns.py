# -*- coding: utf-8 -*-
"""公募基金区间收益率公共模块 — 口径全套单测。"""
from __future__ import annotations

import os
import sys
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest.mock import AsyncMock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

_db = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
_db.close()
_prev_db_path = os.environ.get("DB_PATH")
os.environ["DB_ENGINE"] = "sqlite"
os.environ["DB_PATH"] = _db.name
os.environ["MYFUND_ALLOW_LEGACY_REGISTER"] = "1"
os.environ["MYFUND_AGIM_ENABLED"] = "0"
os.environ["MYFUND_SCHEDULER_ENABLED"] = "0"


def tearDownModule():
    if _prev_db_path is None:
        os.environ.pop("DB_PATH", None)
    else:
        os.environ["DB_PATH"] = _prev_db_path


from app import config as _config  # noqa: E402
from app.returns import (  # noqa: E402
    annualized,
    interval_return,
    months_back,
    nav_change,
    period_returns,
    to_nav_points,
)

_config.DB_ENGINE = "sqlite"
_config.DB_PATH = _db.name
_config.ALLOW_LEGACY_REGISTER = True


class ToNavPointsTests(unittest.TestCase):
    def test_normalizes_sorts_and_drops_invalid(self):
        rows = [
            {"nav_date": "20260828", "accum_nav": 3.891},
            {"date": "2026-05-28", "accum_nav": 3.929},
            {"nav_date": "bad", "accum_nav": 1.0},
            {"nav_date": "2026-06-01", "accum_nav": "x"},
            "skip",
            {"nav_date": "2026-07-01", "accum_nav": None},
        ]
        pts = to_nav_points(rows)
        self.assertEqual([p[0] for p in pts], [date(2026, 5, 28), date(2026, 8, 28)])
        self.assertAlmostEqual(pts[0][1], 3.929)
        self.assertAlmostEqual(pts[1][1], 3.891)

    def test_unit_vs_accum_field_choice(self):
        rows = [
            {"nav_date": "2026-05-28", "accum_nav": 3.929, "unit_nav": 1.00},
            {"nav_date": "2026-08-28", "accum_nav": 3.891, "unit_nav": 1.10},
        ]
        acc = to_nav_points(rows, nav_field="accum_nav", fallback=("nav", "unit_nav"))
        unit = to_nav_points(rows, nav_field="unit_nav", fallback=("nav", "accum_nav"))
        self.assertAlmostEqual(acc[0][1], 3.929)
        self.assertAlmostEqual(unit[0][1], 1.00)
        self.assertAlmostEqual(unit[-1][1], 1.10)

    def test_fallback_and_same_day_last_wins(self):
        rows = [
            {"nav_date": "2026-05-28", "nav": 2.0},
            {"nav_date": "2026-05-28", "unit_nav": 2.5},
        ]
        pts = to_nav_points(rows, nav_field="accum_nav", fallback=("nav", "unit_nav"))
        self.assertEqual(len(pts), 1)
        self.assertAlmostEqual(pts[0][1], 2.5)


class MonthsBackTests(unittest.TestCase):
    def test_calendar_month_000001(self):
        self.assertEqual(months_back(date(2026, 8, 28), 3), date(2026, 5, 28))

    def test_cross_year(self):
        self.assertEqual(months_back(date(2026, 2, 15), 3), date(2025, 11, 15))

    def test_month_end_overflow(self):
        self.assertEqual(months_back(date(2026, 3, 31), 1), date(2026, 2, 28))
        self.assertEqual(months_back(date(2024, 3, 31), 1), date(2024, 2, 29))


class IntervalReturnTests(unittest.TestCase):
    def test_calendar_month_000001_not_natural_days(self):
        # 8/28 3.891 vs 5/28 3.929 → -0.97%；不得用 90 自然日取到 5/29
        points = [
            (date(2026, 5, 28), 3.929),
            (date(2026, 5, 29), 3.881),
            (date(2026, 8, 28), 3.891),
        ]
        ret = interval_return(points, as_of=date(2026, 8, 28), months=3)
        self.assertAlmostEqual(ret, (3.891 / 3.929 - 1) * 100, places=3)
        self.assertAlmostEqual(ret, -0.9672, places=4)
        days90 = interval_return(points, as_of=date(2026, 8, 28), days=90)
        self.assertAlmostEqual(days90, (3.891 / 3.881 - 1) * 100, places=3)
        self.assertNotAlmostEqual(ret, days90, places=3)

    def test_cross_year(self):
        points = [
            (date(2025, 11, 15), 1.00),
            (date(2026, 2, 15), 1.05),
        ]
        ret = interval_return(points, as_of=date(2026, 2, 15), months=3)
        self.assertAlmostEqual(ret, 5.0, places=3)

    def test_month_end_overflow(self):
        points = [
            (date(2026, 2, 28), 1.00),
            (date(2026, 3, 31), 1.10),
        ]
        ret = interval_return(points, as_of=date(2026, 3, 31), months=1)
        self.assertAlmostEqual(ret, 10.0, places=3)

    def test_non_trading_day_uses_prior(self):
        # 目标 5/28 无点，取 5/27
        points = [
            (date(2026, 5, 27), 2.00),
            (date(2026, 8, 28), 2.20),
        ]
        ret = interval_return(points, as_of=date(2026, 8, 28), months=3)
        self.assertAlmostEqual(ret, 10.0, places=3)

    def test_insufficient_history_is_none(self):
        points = [
            (date(2026, 8, 20), 1.00),
            (date(2026, 8, 28), 1.02),
        ]
        self.assertIsNone(interval_return(points, as_of=date(2026, 8, 28), months=3))
        self.assertIsNone(interval_return([], months=3))
        self.assertIsNone(interval_return(points[:1], months=3))

    def test_explicit_start_end(self):
        points = [
            (date(2026, 1, 5), 1.00),
            (date(2026, 4, 1), 1.20),
            (date(2026, 8, 28), 1.10),
        ]
        ret = interval_return(
            points, start=date(2026, 1, 5), end=date(2026, 4, 1)
        )
        self.assertAlmostEqual(ret, 20.0, places=3)

    def test_ytd_via_explicit_start(self):
        # 1/1 非交易日 → 取 <= 1/1 最近点（上年 12/31），不是年內第一点
        points = [
            (date(2025, 12, 31), 1.00),
            (date(2026, 1, 5), 1.02),
            (date(2026, 8, 28), 1.10),
        ]
        ret = interval_return(
            points, as_of=date(2026, 8, 28), start=date(2026, 1, 1)
        )
        self.assertAlmostEqual(ret, 10.0, places=3)


class PeriodReturnsTests(unittest.TestCase):
    def test_named_keys_and_windows(self):
        points = [
            (date(2025, 8, 1), 1.00),
            (date(2026, 2, 1), 1.10),
            (date(2026, 5, 1), 1.15),
            (date(2026, 8, 28), 1.20),
        ]
        out = period_returns(points, as_of=date(2026, 8, 28))
        self.assertAlmostEqual(out["ret_3m"], (1.20 / 1.15 - 1) * 100, places=3)
        self.assertAlmostEqual(out["ret_6m"], (1.20 / 1.10 - 1) * 100, places=3)
        self.assertAlmostEqual(out["ret_12m"], (1.20 / 1.00 - 1) * 100, places=3)

    def test_empty_and_short_history(self):
        self.assertEqual(
            period_returns([]),
            {"ret_3m": None, "ret_6m": None, "ret_12m": None},
        )
        short = [(date(2026, 8, 20), 1.0), (date(2026, 8, 28), 1.02)]
        out = period_returns(short, as_of=date(2026, 8, 28))
        self.assertIsNone(out["ret_3m"])
        self.assertIsNone(out["ret_6m"])
        self.assertIsNone(out["ret_12m"])


class NavChangeTests(unittest.TestCase):
    def test_shape_and_adjacent_change(self):
        points = [
            (date(2026, 8, 27), 1.00),
            (date(2026, 8, 28), 1.02),
        ]
        out = nav_change(points)
        self.assertEqual(
            set(out),
            {
                "nav",
                "nav_date",
                "unit_nav",
                "accum_nav",
                "change",
                "change_pct",
                "nav_prev",
                "nav_current",
                "previous_nav",
                "nav_prev_deprecated",
            },
        )
        self.assertAlmostEqual(out["nav"], 1.02)
        self.assertEqual(out["nav_date"], "2026-08-28")
        self.assertAlmostEqual(out["change"], 0.02)
        self.assertAlmostEqual(out["change_pct"], 2.0)
        self.assertAlmostEqual(out["nav_prev"], 1.02)
        self.assertAlmostEqual(out["nav_current"], 1.02)
        self.assertAlmostEqual(out["previous_nav"], 1.00)
        self.assertTrue(out["nav_prev_deprecated"])

    def test_empty_and_single(self):
        empty = nav_change([])
        self.assertIsNone(empty["change"])
        self.assertIsNone(empty["nav"])
        single = nav_change([(date(2026, 8, 28), 1.1)])
        self.assertIsNone(single["change"])
        self.assertIsNone(single["change_pct"])
        self.assertAlmostEqual(single["nav"], 1.1)

    def test_as_of_before_all_points_is_empty(self):
        points = [
            (date(2026, 8, 27), 1.00),
            (date(2026, 8, 28), 1.02),
        ]
        out = nav_change(points, as_of=date(2026, 8, 1))
        self.assertIsNone(out["nav"])
        self.assertIsNone(out["change"])
        self.assertIsNone(out["nav_date"])

    def test_as_of_picks_on_or_before(self):
        points = [
            (date(2026, 8, 27), 1.00),
            (date(2026, 8, 28), 1.02),
            (date(2026, 8, 29), 1.05),
        ]
        out = nav_change(points, as_of=date(2026, 8, 28))
        self.assertAlmostEqual(out["nav"], 1.02)
        self.assertAlmostEqual(out["previous_nav"], 1.00)


class AnnualizedTests(unittest.TestCase):
    def test_simple(self):
        # 10% in 365 days → 10%
        self.assertAlmostEqual(annualized(10.0, 365), 10.0, places=3)
        # 0% → 0
        self.assertAlmostEqual(annualized(0.0, 90), 0.0, places=3)

    def test_invalid_is_none(self):
        self.assertIsNone(annualized(None, 90))
        self.assertIsNone(annualized(10.0, 0))
        self.assertIsNone(annualized(10.0, -1))
        self.assertIsNone(annualized(10.0, None))


class ApiReturnsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from fastapi.testclient import TestClient

        from app.db import init_db
        from app.main import app

        init_db()
        cls.client = TestClient(app)
        res = cls.client.post(
            "/api/auth/register",
            json={"username": "ret_owner", "password": "pass1234"},
        )
        if res.status_code >= 400:
            res = cls.client.post(
                "/api/auth/login",
                json={"username": "ret_owner", "password": "pass1234"},
            )
        cls.headers = {"Authorization": f"Bearer {res.json()['token']}"}

    def test_unauth_401(self):
        res = self.client.get("/api/fund/000001/returns")
        self.assertEqual(res.status_code, 401)

    def test_returns_payload_shape(self):
        hist = {
            "code": "000001",
            "source": "ifund",
            "rows": [
                {"nav_date": "2026-05-28", "accum_nav": 3.929, "unit_nav": 1.00},
                {"nav_date": "2026-05-29", "accum_nav": 3.881, "unit_nav": 0.99},
                {"nav_date": "2026-08-28", "accum_nav": 3.891, "unit_nav": 1.01},
            ],
        }
        with patch(
            "app.fund_nav.load_nav_history", new_callable=AsyncMock, return_value=hist
        ):
            res = self.client.get(
                "/api/fund/000001/returns?period=3m,6m,12m,1y,ytd&as_of=2026-08-28",
                headers=self.headers,
            )
        self.assertEqual(res.status_code, 200, res.text)
        data = res.json()
        self.assertEqual(data["code"], "000001")
        self.assertEqual(data["source"], "ifund")
        self.assertEqual(data["as_of"], "2026-08-28")
        self.assertAlmostEqual(data["returns"]["3m"], -0.9672, places=4)
        self.assertIn("1y", data["returns"])
        self.assertIn("ytd", data["returns"])

    def test_nav_type_unit(self):
        hist = {
            "code": "000001",
            "source": "ifund",
            "rows": [
                {"nav_date": "2026-05-28", "accum_nav": 3.929, "unit_nav": 1.00},
                {"nav_date": "2026-08-28", "accum_nav": 3.891, "unit_nav": 1.10},
            ],
        }
        with patch(
            "app.fund_nav.load_nav_history", new_callable=AsyncMock, return_value=hist
        ):
            res = self.client.get(
                "/api/fund/000001/returns?period=3m&nav_type=unit&as_of=2026-08-28",
                headers=self.headers,
            )
        self.assertEqual(res.status_code, 200, res.text)
        self.assertAlmostEqual(res.json()["returns"]["3m"], 10.0, places=3)

    def test_nav_type_fq_platform_align(self):
        # 平台口径（前复权单位净值）：fq 直接用 iFund 复权净值 adj_nav
        # 1 年前前复权 = 1.054 → 1.318/1.054-1 = +25.05%（蚂蚁/天天显示 25.01%）
        hist = {
            "code": "000001",
            "source": "ifund",
            "rows": [
                {"nav_date": "2025-08-28", "adj_nav": 1.054, "accum_nav": 3.627},
                {"nav_date": "2026-08-28", "adj_nav": 1.318, "accum_nav": 3.891},
            ],
        }
        with patch(
            "app.fund_nav.load_nav_history", new_callable=AsyncMock, return_value=hist
        ):
            res = self.client.get(
                "/api/fund/000001/returns?period=12m&nav_type=fq&as_of=2026-08-28",
                headers=self.headers,
            )
        self.assertEqual(res.status_code, 200, res.text)
        self.assertAlmostEqual(res.json()["returns"]["12m"], 25.05, places=2)

    def test_bad_period_400(self):
        res = self.client.get(
            "/api/fund/000001/returns?period=2w",
            headers=self.headers,
        )
        self.assertEqual(res.status_code, 400)


if __name__ == "__main__":
    unittest.main()
