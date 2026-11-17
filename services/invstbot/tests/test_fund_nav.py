"""基金净值刷新任务的并发控制 + 当日快照穿透回归测试。"""

from __future__ import annotations

import asyncio
import copy
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

_db = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
_db.close()
os.environ["DB_ENGINE"] = "sqlite"
os.environ["DB_PATH"] = _db.name
os.environ["MYFUND_ALLOW_LEGACY_REGISTER"] = "1"
os.environ["MYFUND_AGIM_ENABLED"] = "0"
os.environ["MYFUND_SCHEDULER_ENABLED"] = "0"

from app import config as _config  # noqa: E402
from app import fund_nav  # noqa: E402
from app.fund_strategy_policy import get_fund_strategy_policy  # noqa: E402

_config.DB_ENGINE = "sqlite"
_config.DB_PATH = _db.name
_config.ALLOW_LEGACY_REGISTER = True


class LiveNavSnapshotTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        fund_nav.clear_nav_live_cache()

    def tearDown(self):
        fund_nav.clear_nav_live_cache()

    def test_snapshot_from_ifund_uses_unit_nav(self):
        payload = {
            "name": "华夏成长混合",
            "items": [
                {"date": "2026-08-27", "unit_nav": 1.00, "nav": 3.00, "accum_nav": 3.00},
                {"date": "2026-08-28", "unit_nav": 1.02, "nav": 3.06, "accum_nav": 3.06},
            ],
        }
        snap = fund_nav.snapshot_from_ifund_payload(payload)
        self.assertEqual(snap["nav_date"], "2026-08-28")
        self.assertAlmostEqual(snap["nav"], 1.02)
        self.assertAlmostEqual(snap["unit_nav"], 1.02)
        self.assertAlmostEqual(snap["accum_nav"], 3.06)
        self.assertAlmostEqual(snap["previous_accum"], 3.00)
        self.assertAlmostEqual(snap["change"], 0.02)
        self.assertAlmostEqual(snap["change_pct"], 2.0)
        self.assertEqual(snap["name"], "华夏成长混合")

    def test_snapshot_picks_latest_two_when_unsorted(self):
        payload = {
            "items": [
                {"date": "2026-08-28", "unit_nav": 1.10},
                {"date": "2026-08-26", "unit_nav": 0.90},
                {"date": "2026-08-27", "unit_nav": 1.00},
            ]
        }
        snap = fund_nav.snapshot_from_ifund_payload(payload)
        self.assertEqual(snap["nav_date"], "2026-08-28")
        self.assertAlmostEqual(snap["change"], 0.10)
        self.assertAlmostEqual(snap["change_pct"], 10.0)

    def test_snapshot_empty_payload_is_none(self):
        self.assertIsNone(fund_nav.snapshot_from_ifund_payload(None))
        self.assertIsNone(fund_nav.snapshot_from_ifund_payload({}))
        self.assertIsNone(fund_nav.snapshot_from_ifund_payload({"items": []}))

    async def test_fetch_uses_60s_memory_cache(self):
        calls = {"n": 0}

        class Fake:
            async def ifund_nav(self, code, limit=2):
                calls["n"] += 1
                return {
                    "items": [
                        {"date": "2026-08-27", "unit_nav": 1.00},
                        {"date": "2026-08-28", "unit_nav": 1.02},
                    ]
                }

        first = await fund_nav.fetch_live_nav_snapshot("000001", client=Fake())
        second = await fund_nav.fetch_live_nav_snapshot("000001", client=Fake())
        self.assertEqual(calls["n"], 1)
        self.assertAlmostEqual(first["nav"], 1.02)
        self.assertEqual(first, second)

    async def test_fetch_ifund_failure_returns_stale_cache_or_none(self):
        class Ok:
            async def ifund_nav(self, code, limit=2):
                return {
                    "items": [
                        {"date": "2026-08-27", "unit_nav": 1.00},
                        {"date": "2026-08-28", "unit_nav": 1.02},
                    ]
                }

        class Boom:
            async def ifund_nav(self, code, limit=2):
                raise RuntimeError("ifund down")

        ok = await fund_nav.fetch_live_nav_snapshot("000001", client=Ok())
        self.assertIsNotNone(ok)
        ts, snap = fund_nav._NAV_LIVE_CACHE["000001"]
        fund_nav._NAV_LIVE_CACHE["000001"] = (ts - 120, snap)
        fallback = await fund_nav.fetch_live_nav_snapshot("000001", client=Boom())
        self.assertAlmostEqual(fallback["nav"], 1.02)
        fund_nav.clear_nav_live_cache()
        none = await fund_nav.fetch_live_nav_snapshot("000001", client=Boom())
        self.assertIsNone(none)

    async def test_stale_cache_reports_age_and_honors_configured_hard_limit(self):
        class Ok:
            async def ifund_nav(self, code, limit=2):
                return {
                    "items": [
                        {"date": "2026-08-27", "unit_nav": 1.00},
                        {"date": "2026-08-28", "unit_nav": 1.02},
                    ]
                }

        class Boom:
            async def ifund_nav(self, code, limit=2):
                raise RuntimeError("ifund down")

        policy = copy.deepcopy(get_fund_strategy_policy(force=True))
        policy["nav_source_policy"]["live_cache_ttl_seconds"] = 60.0
        policy["nav_source_policy"]["live_cache_max_stale_seconds"] = 100.0
        with patch.object(fund_nav, "get_fund_strategy_policy", return_value=policy):
            fresh = await fund_nav.fetch_live_nav_snapshot(
                "000001", client=Ok(), now=1000.0
            )
            stale = await fund_nav.fetch_live_nav_snapshot(
                "000001", client=Boom(), now=1070.0
            )
            expired = await fund_nav.fetch_live_nav_snapshot(
                "000001", client=Boom(), now=1110.0
            )
        self.assertFalse(fresh["cache_stale"])
        self.assertEqual(fresh["cache_age_seconds"], 0)
        self.assertTrue(stale["cache_stale"])
        self.assertEqual(stale["cache_age_seconds"], 70)
        self.assertIsNone(expired)


class RefreshFundRowsTests(unittest.IsolatedAsyncioTestCase):
    async def test_inflight_refresh_is_skipped(self):
        started = asyncio.Event()
        release = asyncio.Event()
        calls = 0

        async def fake_refresh(symbol, name=""):
            nonlocal calls
            calls += 1
            started.set()
            await release.wait()
            return {"nav": {}, "est": {}}

        items = [{"symbol": "000001", "name": "华夏成长"}]
        with patch.object(
            fund_nav, "refresh_fund_row", new=AsyncMock(side_effect=fake_refresh)
        ):
            first_task = asyncio.create_task(fund_nav.refresh_fund_rows(items))
            await asyncio.wait_for(started.wait(), timeout=1)
            skipped = await fund_nav.refresh_fund_rows(items)
            release.set()
            first = await first_task

        self.assertTrue(skipped["skipped"])
        self.assertEqual(skipped["refreshed"], 0)
        self.assertEqual(first["refreshed"], 1)
        self.assertEqual(calls, 1)


if __name__ == "__main__":
    unittest.main()
