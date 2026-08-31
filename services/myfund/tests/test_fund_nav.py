"""基金净值刷新任务的并发控制回归测试。"""

from __future__ import annotations

import asyncio
import sys
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app import fund_nav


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
