# -*- coding: utf-8 -*-
"""fund_lookthrough 穿透/重叠/HHI/加权估算 + compute_alert 防抖。"""
from __future__ import annotations

import os
import sys
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

_db = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
_db.close()
_prev_db = os.environ.get("DB_PATH")
os.environ["DB_PATH"] = _db.name
os.environ["MYFUND_SCHEDULER_ENABLED"] = "0"

from app.db import get_conn, init_db  # noqa: E402
from app.fund_lookthrough import (  # noqa: E402
    concentration,
    decide_alert,
    industry_exposure,
    overlap_matrix,
    port_weighted_estimate,
    stock_exposure,
)


def tearDownModule():
    if _prev_db is None:
        os.environ.pop("DB_PATH", None)
    else:
        os.environ["DB_PATH"] = _prev_db


def _holding(code, name, ratio, industry="电子"):
    return {
        "asset_code": code,
        "name": name,
        "hold_ratio": ratio,
        "sw_l1": industry,
        "sw_l2": "",
        "sw_l3": "",
    }


class LookthroughCalcTests(unittest.TestCase):
    def test_stock_exposure_equal_weight(self):
        profiles = [
            {
                "code": "000001",
                "name": "基金A",
                "top10": [_holding("600519", "茅台", 10, "食品饮料")],
            },
            {
                "code": "000002",
                "name": "基金B",
                "top10": [_holding("600519", "茅台", 10, "食品饮料")],
            },
        ]
        stocks = stock_exposure(profiles)
        self.assertEqual(len(stocks), 1)
        self.assertAlmostEqual(stocks[0]["weight"], 0.10, places=5)
        self.assertEqual(stocks[0]["fund_count"], 2)

    def test_overlap_cosine_identical(self):
        profiles = [
            {"code": "A", "name": "甲", "top10": [_holding("600519", "茅台", 100)]},
            {"code": "B", "name": "乙", "top10": [_holding("600519", "茅台", 100)]},
        ]
        matrix = overlap_matrix(profiles)
        self.assertEqual(len(matrix), 1)
        self.assertAlmostEqual(matrix[0]["cosine"], 1.0, places=5)
        self.assertAlmostEqual(matrix[0]["jaccard"], 1.0, places=5)
        self.assertEqual(matrix[0]["shared"], ["600519"])

    def test_hhi_two_equal_industries(self):
        profiles = [
            {
                "code": "A",
                "name": "均衡",
                "top10": [
                    _holding("000001", "平安", 50, "银行"),
                    _holding("000002", "万科", 50, "电子"),
                ],
            }
        ]
        conc = concentration(profiles)
        self.assertAlmostEqual(conc["port_hhi"], 5000.0, places=1)
        self.assertAlmostEqual(conc["cr5"], 1.0, places=5)
        self.assertAlmostEqual(conc["funds"][0]["top10_ratio"], 1.0, places=5)
        industries = industry_exposure(profiles)
        self.assertEqual(len(industries), 2)
        self.assertAlmostEqual(sum(i["weight"] for i in industries), 1.0, places=5)

    def test_port_weighted_estimate_equal(self):
        profiles = [
            {"code": "A", "est_change_pct": 2.0, "strategy": "equity", "confidence": 0.8},
            {"code": "B", "est_change_pct": 4.0, "strategy": "equity", "confidence": 0.8},
        ]
        out = port_weighted_estimate(profiles)
        self.assertAlmostEqual(out["port_est_pct"], 3.0, places=4)
        self.assertEqual(out["n_usable"], 2)
        self.assertEqual(out["weight_mode"], "equal")


class AlertDebounceTests(unittest.TestCase):
    def setUp(self):
        self.now = datetime(2026, 8, 28, 10, 0, 0)

    def test_first_trigger_notifies(self):
        hit, state = decide_alert(self.now, "up", {}, cooldown_minutes=120)
        self.assertTrue(hit)
        self.assertEqual(state["last_notify_dir"], "up")
        self.assertTrue(state.get("cooling_until"))

    def test_same_direction_cooldown_silent(self):
        _, first = decide_alert(self.now, "up", {}, cooldown_minutes=120)
        later = self.now + timedelta(minutes=30)
        hit, state = decide_alert(later, "up", first, cooldown_minutes=120)
        self.assertFalse(hit)
        self.assertEqual(state["last_notify_dir"], "up")
        self.assertGreaterEqual(int(state.get("streak") or 0), 2)

    def test_reverse_notifies_immediately(self):
        _, first = decide_alert(self.now, "up", {}, cooldown_minutes=120)
        later = self.now + timedelta(minutes=10)
        hit, state = decide_alert(later, "down", first, cooldown_minutes=120)
        self.assertTrue(hit)
        self.assertEqual(state["last_notify_dir"], "down")


class ListUserFundsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        init_db()
        with get_conn() as conn:
            conn.execute(
                "INSERT INTO user (username, password_hash) VALUES (?, ?)",
                ("lookthrough", "x"),
            )
            uid = conn.execute(
                "SELECT id FROM user WHERE username = ?", ("lookthrough",)
            ).fetchone()[0]
            conn.execute(
                "INSERT INTO watchlist_group (user_id, name, is_default) VALUES (?, ?, 1)",
                (uid, "默认"),
            )
            gid = conn.execute(
                "SELECT id FROM watchlist_group WHERE user_id = ?", (uid,)
            ).fetchone()[0]
            conn.execute(
                "INSERT INTO watchlist_item (user_id, type, symbol, name, group_id) "
                "VALUES (?, 'fund', '000051', '华夏沪深300ETF联接A', ?)",
                (uid, gid),
            )
            conn.execute(
                "INSERT INTO watchlist_item "
                "(user_id, type, symbol, name, market, exchange, group_id) "
                "VALUES (?, 'fund', '588200', '嘉实上证科创板芯片ETF', 'CN', 'SH', ?)",
                (uid, gid),
            )
            conn.execute(
                "INSERT INTO watchlist_item "
                "(user_id, type, symbol, name, market, exchange, group_id) "
                "VALUES (?, 'fund', '005827.OF', '易方达蓝筹精选', 'CN', 'OF', ?)",
                (uid, gid),
            )
            cls.uid = uid

    def test_list_user_funds(self):
        from app.fund_lookthrough import list_user_funds

        funds = list_user_funds(self.uid)
        codes = [f["code"] for f in funds]
        self.assertIn("000051", codes)
        self.assertIn("005827", codes)
        self.assertNotIn("588200", codes)


class LoadProfileContractTests(unittest.TestCase):
    def test_load_profile_uses_mocks(self):
        from app.fund_lookthrough import load_profile

        class FakeIfund:
            def detail(self, code):
                return {
                    "name": "测试基金",
                    "fund_type": "股票型",
                    "benchmark": "沪深300",
                    "nav": 1.23,
                    "nav_date": "2026-08-29",
                    "position_stock": 90,
                    "position_bond": 5,
                    "position_cash": 5,
                    "ai": {},
                }

            def holdings(self, code):
                return {
                    "quarter": "2026Q2",
                    "holdings": [
                        {
                            "asset_code": "600519",
                            "name": "贵州茅台",
                            "hold_ratio": 8.5,
                            "sw_l1": "食品饮料",
                        }
                    ],
                }

        class FakeHttp:
            def get(self, path, params=None, *, source=None):
                if "nav" in path:
                    return {"items": [{"unit_nav": 1.23, "nav_date": "20260829"}]}
                if "portfolio" in path:
                    return {"items": []}
                return {"items": []}

        with patch("app.fund_lookthrough.estimate_sync", return_value={
            "est_change_pct": 0.5,
            "est_time": "2026-08-30T09:00:00",
            "strategy": "equity",
            "policy_version": "test-policy.v1",
            "policy_snapshot": {"strategy": "equity"},
            "backtest_status": "not_run",
            "data_as_of": "2026-08-29",
            "calendar_status": "degraded_static_calendar",
        }):
            profile = load_profile(
                "000051",
                full_holdings=False,
                with_estimate=True,
                ifund=FakeIfund(),
                client=FakeHttp(),
            )
        self.assertEqual(profile["code"], "000051")
        self.assertEqual(profile["name"], "测试基金")
        self.assertEqual(profile["top10"][0]["asset_code"], "600519")
        self.assertEqual(profile["holdings_asof"], "2026Q2")
        self.assertEqual(profile["est_change_pct"], 0.5)
        self.assertEqual(profile["policy_version"], "test-policy.v1")
        self.assertEqual(profile["policy_snapshot"]["strategy"], "equity")
        self.assertEqual(profile["backtest_status"], "not_run")


if __name__ == "__main__":
    unittest.main()
