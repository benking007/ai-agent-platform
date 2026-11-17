"""分析产物检测、命名和 HTML 结构测试。"""

from __future__ import annotations

import os
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

_artifacts = tempfile.mkdtemp(prefix="myfund-analysis-artifacts-")
os.environ["MYFUND_ARTIFACTS_ROOT"] = _artifacts

from app import config
from app.analysis_artifacts import (
    detect_analysis_artifact,
    generate_analysis_artifacts,
    markdown_to_html,
)


class AnalysisArtifactsTests(unittest.TestCase):
    def test_markdown_to_html_renders_thematic_break(self):
        html = markdown_to_html(
            "## 第一节\n\n正文。\n\n---\n\n## 第二节\n\n内容\n\n---\n\n- 列表项\n"
        )
        self.assertIn("<hr>", html)
        self.assertNotIn(">---<", html)
        self.assertNotIn(">—", html)

    def test_detection_requires_guide_tool_event(self):
        answer = "核心结论：测试结论"
        self.assertTrue(
            detect_analysis_artifact(
                answer,
                [
                    {
                        "kind": "op",
                        "label": "mcp_guides_load_analysis_guide",
                        "status": "done",
                    }
                ],
            )
        )
        self.assertFalse(
            detect_analysis_artifact(
                answer, [{"kind": "op", "label": "mcp_fin_data_quote_realtime"}]
            )
        )

    def test_generates_markdown_and_styled_html_and_suffix(self):
        config.ARTIFACTS_ROOT = Path(_artifacts)
        question = "帮我分析下 华夏成长这只公募基金？"
        answer = (
            "# 华夏成长分析\n\n"
            "## 核心结论\n\n"
            "该基金定位清晰，但需要关注回撤与持仓集中度。\n\n"
            "## 产品概览\n\n"
            "| 指标 | 数值 |\n| --- | --- |\n| 风险 | 中高 |\n\n"
            "## 主要公开来源\n\n"
            "- [基金公司官网](https://example.com/fund)\n"
        )
        first = generate_analysis_artifacts(7, 11, question, answer)
        date_prefix = datetime.now(timezone.utc).astimezone().strftime("%Y-%m-%d")
        self.assertEqual(
            first["md_rel"],
            f"analyses/{date_prefix}-帮我分析下-华夏成长这只公募基金.md",
        )
        self.assertTrue(Path(_artifacts, "7", "artifacts", first["md_rel"]).is_file())
        html_path = Path(_artifacts, "7", "artifacts", first["html_rel"])
        self.assertTrue(html_path.is_file())
        html = html_path.read_text(encoding="utf-8")
        self.assertIn("analysis-conclusion-banner", html)
        self.assertIn("analysis-sources", html)
        self.assertIn("<details", html)
        self.assertIn("https://example.com/fund", html)
        self.assertIn("<table", html)
        self.assertNotIn("<script", html.lower())

        second = generate_analysis_artifacts(7, 11, question, answer)
        self.assertEqual(
            second["md_rel"],
            f"analyses/{date_prefix}-帮我分析下-华夏成长这只公募基金_2.md",
        )
        self.assertNotEqual(first["html_rel"], second["html_rel"])

    def test_generate_analysis_artifacts_strips_process_preamble(self):
        config.ARTIFACTS_ROOT = Path(_artifacts)
        question = "黄金趋势动量分析"
        answer = (
            "I have everything needed. Writing the report now.\n\n"
            "# 黄金趋势动量分析\n\n"
            "趋势信号支持持有，溢价偏高不宜追高。\n"
        )
        result = generate_analysis_artifacts(9, 21, question, answer)
        md_path = Path(_artifacts, "9", "artifacts", result["md_rel"])
        md = md_path.read_text(encoding="utf-8")
        first_line = next(line for line in md.splitlines() if line.strip())
        self.assertTrue(first_line.startswith("#"))
        self.assertNotIn("I have everything needed", md)
        self.assertNotIn("Writing the report now", md)
        self.assertIn("趋势信号支持持有", md)

    def test_generate_analysis_artifacts_rejects_process_only_body(self):
        config.ARTIFACTS_ROOT = Path(_artifacts)
        with self.assertRaisesRegex(ValueError, "publishable body"):
            generate_analysis_artifacts(
                9,
                22,
                "黄金趋势动量分析",
                "Let me write the final report.",
            )

    def test_persists_chart_markdown_and_self_contained_html(self):
        config.ARTIFACTS_ROOT = Path(_artifacts)
        for kind in ("line", "bad"):
            answer = (
                "# 对比结论\n\n价格上升。\n\n```chart\n"
                '{"type":"' + kind + '","title":"价格","categories":["甲","乙"],'
                '"series":[{"name":"价格","data":[1,2]}],"source":"公开材料"}\n```'
            )
            result = generate_analysis_artifacts(7, 11, "价格对比", answer)
            root = Path(_artifacts, "7", "artifacts")
            self.assertIn("```chart", (root / result["md_rel"]).read_text())
            document = (root / result["html_rel"]).read_text()
            self.assertIn("价格上升", document)
            if kind == "line":
                self.assertIn('class="mf-chart"', document)
                self.assertIn('id="mf-chart-renderer"', document)
            else:
                self.assertIn("<pre><code>", document)
                self.assertNotIn("<script", document)


if __name__ == "__main__":
    unittest.main()
