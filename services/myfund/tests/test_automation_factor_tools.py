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

from types import SimpleNamespace

from app.automation_orchestrator import (
    _child_assignment_directives,
    _child_tools_for_assignment,
)
from app.automation_policy import (
    FACTOR_GROUP_REF_PREFIX,
    _AUTOMATION_TOOL_GROUP_DESCRIPTIONS,
    AUTOMATION_CHILD_DENIED_TOOLS,
    AUTOMATION_CHILD_TOOLS,
    AUTOMATION_PROMPT_FETCH_TOOLS,
    AUTOMATION_TOOL_GROUPS,
    assignment_factor_group_keys,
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


class ChildFactorToolMountMatrixTests(unittest.TestCase):
    """真闸门是 _child_tools_for_assignment 的关键词表，不是分组白名单本身。"""

    @staticmethod
    def _mounted(objective: str, **extra: object) -> list[str]:
        config = SimpleNamespace(
            tool_groups={name: True for name in AUTOMATION_TOOL_GROUPS}
        )
        assignment = {"objective": objective, **extra}
        return _child_tools_for_assignment(assignment, config)

    def test_healthcheck_assignment_gets_factor_tools(self) -> None:
        for assignment in (
            {"objective": "全面体检：估值、成长"},
            {"objective": "个股诊断，给出能不能拿的判断"},
            {"objective": "审视基本面质量"},
            {
                "objective": "按框架收集材料",
                "public_label": "茅台周度体检",
            },
            {
                "objective": "分域取数",
                "required_dimensions": ["估值", "成长"],
            },
        ):
            with self.subTest(assignment=assignment):
                mounted = self._mounted(**assignment)
                for tool in FACTOR_TOOLS:
                    self.assertIn(tool, mounted, f"{tool} 未挂到 {assignment}")

    def test_factor_screen_keywords_still_mount_factor_tools(self) -> None:
        mounted = self._mounted("按现金流增速排名选股")
        for tool in FACTOR_TOOLS:
            self.assertIn(tool, mounted)

    def test_unrelated_assignments_do_not_get_factor_tools(self) -> None:
        for objective in (
            "追踪今日新闻与公告",
            "查询实时行情报价与涨跌",
            "读取基金净值与持仓",
            "公开网络检索海外发行人",
            "复盘 K 线均线趋势",
            "查看资金流向与主力净流入",
        ):
            with self.subTest(objective=objective):
                mounted = self._mounted(objective)
                for tool in FACTOR_TOOLS:
                    self.assertNotIn(tool, mounted, f"{tool} 误挂到「{objective}」")

    def test_healthcheck_respects_factor_group_switch(self) -> None:
        disabled = dict.fromkeys(AUTOMATION_TOOL_GROUPS, True)
        disabled["factor_reading"] = False
        config = SimpleNamespace(tool_groups=disabled)
        mounted = _child_tools_for_assignment(
            {"objective": "全面体检：估值、成长"},
            config,
        )
        for tool in FACTOR_TOOLS:
            self.assertNotIn(tool, mounted)

    def test_factor_group_ref_mounts_factor_tools_without_relaxing_matrix(self) -> None:
        self.assertEqual(FACTOR_GROUP_REF_PREFIX, "factor_group:")
        self.assertEqual(
            assignment_factor_group_keys(
                {"named_dimensions": ["factor_group:tech"], "objective": "检查组合"}
            ),
            ["tech"],
        )
        mounted = self._mounted("检查组合", named_dimensions=["factor_group:tech"])
        for tool in FACTOR_TOOLS:
            self.assertIn(tool, mounted)
        self.assertNotIn(FACTOR_GROUP_REF_PREFIX + "tech", AUTOMATION_CHILD_TOOLS)

        for objective in (
            "追踪今日新闻与公告",
            "查询实时行情报价与涨跌",
            "读取基金净值与持仓",
            "公开网络检索海外发行人",
            "复盘 K 线均线趋势",
            "查看资金流向与主力净流入",
        ):
            with self.subTest(objective=objective):
                mounted = self._mounted(objective)
                for tool in FACTOR_TOOLS:
                    self.assertNotIn(tool, mounted, f"{tool} 误挂到「{objective}」")

    def test_factor_group_directive_lists_dynamic_members(self) -> None:
        config = SimpleNamespace(
            tool_groups={name: True for name in AUTOMATION_TOOL_GROUPS}
        )
        text = _child_assignment_directives(
            {
                "objective": "检查组合",
                "named_dimensions": ["factor_group:value"],
                "suggested_tools": ["factor_insight"],
            },
            config,
        )
        self.assertIn("factor_group:value", text)
        self.assertIn("earnings_to_price", text)
        self.assertIn("按分类动态解析", text)
