"""因子工具在自动化链路可用性回归。

背景：2026-09-12 自动化验收发现 worker 工具面缺因子工具，导致
「因子读数与分位排名未能取得」，因子驱动的自动化任务只能产出数据缺口报告。
本模块锁定 factor_reading 分组必须在册且必须挂进 worker 面，防止被静默移除。
"""

from __future__ import annotations

import os
import unittest

os.environ.setdefault("MYFUND_DB_NAME", "myfund_test")
os.environ.setdefault("MYFUND_TEST_RESET", "1")
os.environ.setdefault("MYFUND_ALLOW_DEV_SECRET", "1")
os.environ.setdefault("MYFUND_SCHEDULER_ENABLED", "0")

from app.automation_policy import (
    AUTOMATION_CHILD_DENIED_TOOLS,
    AUTOMATION_CHILD_TOOLS,
    AUTOMATION_PROMPT_FETCH_TOOLS,
    AUTOMATION_TOOL_GROUPS,
    _AUTOMATION_TOOL_GROUP_DESCRIPTIONS,
    child_tools_for,
)

FACTOR_TOOLS = ("factor_insight", "factor_screen")


class AutomationFactorToolSurfaceTests(unittest.TestCase):
    def test_group_registered_with_exact_members(self) -> None:
        self.assertIn("factor_reading", AUTOMATION_TOOL_GROUPS)
        self.assertEqual(AUTOMATION_TOOL_GROUPS["factor_reading"], FACTOR_TOOLS)

    def test_group_has_admin_description(self) -> None:
        desc = _AUTOMATION_TOOL_GROUP_DESCRIPTIONS.get("factor_reading")
        self.assertTrue(desc and desc.strip(), "管理员开关页需要分组说明")

    def test_worker_surface_exposes_factor_tools(self) -> None:
        for tool in FACTOR_TOOLS:
            self.assertIn(tool, AUTOMATION_CHILD_TOOLS, f"{tool} 必须挂在 worker 面")
            self.assertIn(tool, AUTOMATION_PROMPT_FETCH_TOOLS, f"{tool} 必须挂在取数面")

    def test_factor_tools_are_not_denied(self) -> None:
        for tool in FACTOR_TOOLS:
            self.assertNotIn(tool, AUTOMATION_CHILD_DENIED_TOOLS)

    def test_child_tools_respect_group_switch(self) -> None:
        enabled = child_tools_for({name: True for name in AUTOMATION_TOOL_GROUPS})
        for tool in FACTOR_TOOLS:
            self.assertIn(tool, enabled)

        disabled = dict.fromkeys(AUTOMATION_TOOL_GROUPS, True)
        disabled["factor_reading"] = False
        filtered = child_tools_for(disabled)
        for tool in FACTOR_TOOLS:
            self.assertNotIn(tool, filtered)

    def test_no_duplicate_entries(self) -> None:
        self.assertEqual(len(AUTOMATION_CHILD_TOOLS), len(set(AUTOMATION_CHILD_TOOLS)))


if __name__ == "__main__":
    unittest.main()


class AutomationPortfolioSurfaceTests(unittest.TestCase):
    """持仓是自动化最常见的对象；worker 面拿不到持仓时会产出「无标的可查」。"""

    MYFUNDS_TOOLS = ("myfunds_list", "myfunds_summary", "myfunds_quotes")

    def test_worker_surface_exposes_user_portfolio(self) -> None:
        for tool in self.MYFUNDS_TOOLS:
            self.assertIn(tool, AUTOMATION_CHILD_TOOLS, f"{tool} 必须挂在 worker 面")

    def test_portfolio_tools_respect_group_switch(self) -> None:
        disabled = dict.fromkeys(AUTOMATION_TOOL_GROUPS, True)
        disabled["user_myfunds"] = False
        filtered = child_tools_for(disabled)
        for tool in self.MYFUNDS_TOOLS:
            self.assertNotIn(tool, filtered)
