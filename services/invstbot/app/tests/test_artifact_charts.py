"""Chart contract boundaries, safe fallbacks, persistence and writer compatibility."""

import html
import json
import unittest
from unittest.mock import patch

from app.analysis_artifacts import markdown_to_html
from app.artifact_charts import (
    CHART_OUTPUT_INSTRUCTIONS,
    MAX_CHART_CHARS,
    inject_chart_assets,
    markdown_charts_to_html,
    parse_chart,
    render_chart_block,
)
from app.html_report import prepare_persisted_report, render_html_report
from app.workflow_runner import (
    WORKFLOW_INTERNAL_LEAK_RE,
    _output_instructions,
    validate_workflow_report,
)


def chart_payload(kind="line", **changes):
    value = {
        "type": kind,
        "title": "收盘价变化",
        "unit": "元",
        "categories": ["2026-08-20", "2026-08-21"],
        "series": [{"name": "收盘价", "data": [1275.16, 1285.13]}],
        "source": "公开收盘记录",
    }
    if kind == "candlestick":
        value["series"][0]["data"] = [[10, 12, 9, 13], [12, 11, 10, 14]]
    value.update(changes)
    return value


def chart_markdown(kind="line", **changes):
    return (
        "```chart\n"
        + json.dumps(chart_payload(kind, **changes), ensure_ascii=False)
        + "\n```"
    )


class ArtifactChartTests(unittest.TestCase):
    def parse(self, value, **kwargs):
        return parse_chart(json.dumps(value, ensure_ascii=False), **kwargs)

    def test_all_four_types(self):
        for kind in ("line", "bar", "pie", "candlestick"):
            with self.subTest(kind=kind):
                value = chart_payload(kind)
                self.assertEqual(self.parse(value), value)

    def test_pie_defaults_and_uses_first_series(self):
        value = chart_payload("pie")
        value.pop("categories")
        value["series"].append({"name": "忽略", "data": [1, 2]})
        parsed = self.parse(value)
        self.assertEqual(parsed["categories"], ["1", "2"])
        self.assertEqual(len(parsed["series"]), 1)

    def test_unknown_fields_are_not_echarts_options(self):
        value = chart_payload(tooltip={"formatter": "bad"}, onclick="bad")
        self.assertNotIn("tooltip", self.parse(value))
        self.assertNotIn("onclick", self.parse(value))

    def test_optional_metadata_defaults(self):
        value = chart_payload()
        for key in ("title", "unit", "source"):
            value.pop(key)
        parsed = self.parse(value)
        self.assertEqual(parsed["title"], "")
        self.assertEqual(parsed["source"], "")
        self.assertNotIn("note", parsed)

    def test_invalid_json_and_structure(self):
        for payload in (
            "",
            "{",
            "[]",
            "null",
            "1",
            "[" * 2000,
            "x" * (MAX_CHART_CHARS + 1),
        ):
            with self.subTest(payload=payload[:30]):
                self.assertIsNone(parse_chart(payload))
        for changes in (
            {"type": "scatter"},
            {"type": None},
            {"type": []},
            {"series": []},
            {"series": {}},
            {"series": [None]},
            {"categories": None},
            {"categories": []},
            {"categories": [1, 2]},
            {"title": 1},
            {"note": None},
        ):
            with self.subTest(changes=changes):
                self.assertIsNone(self.parse(chart_payload(**changes)))
        value = chart_payload()
        value.pop("type")
        self.assertIsNone(self.parse(value))

    def test_limits_at_boundary_and_above(self):
        value = chart_payload(
            title="字" * 60,
            note="字" * 200,
            categories=[str(i) for i in range(120)],
            series=[{"name": "字" * 30, "data": [1] * 120} for _ in range(6)],
        )
        self.assertIsNotNone(self.parse(value))
        for key, invalid in (
            ("title", "字" * 61),
            ("note", "字" * 201),
            ("series", value["series"] * 2),
            ("categories", ["日"] * 121),
        ):
            with self.subTest(key=key):
                self.assertIsNone(self.parse({**value, key: invalid}))
        value["series"][0]["name"] += "字"
        self.assertIsNone(self.parse(value))

    def test_data_length_and_names(self):
        for data in ([], [1], [1, 2, 3], [1] * 121, "12"):
            with self.subTest(data=str(data)[:20]):
                self.assertIsNone(
                    self.parse(chart_payload(series=[{"name": "价", "data": data}]))
                )
        self.assertIsNone(self.parse(chart_payload(series=[{"data": [1, 2]}])))
        self.assertIsNone(
            self.parse(chart_payload(series=[{"name": 1, "data": [1, 2]}]))
        )

    def test_only_finite_numbers_no_coercion(self):
        for number in (
            float("nan"),
            float("inf"),
            -float("inf"),
            True,
            None,
            "2",
            {},
            10**400,
        ):
            with self.subTest(number=str(number)[:20]):
                self.assertIsNone(
                    self.parse(
                        chart_payload(series=[{"name": "价", "data": [1, number]}])
                    )
                )
        self.assertIsNotNone(
            self.parse(chart_payload(series=[{"name": "收益", "data": [-2, 0]}]))
        )

    def test_candle_shape_and_price_range(self):
        for point in ([1, 2, 3], [1, 2, 3, 4], [1, 2, 0, 1], [1, True, 0, 3], 1):
            with self.subTest(point=point):
                self.assertIsNone(
                    self.parse(
                        chart_payload(
                            "candlestick",
                            series=[{"name": "价", "data": [point, point]}],
                        )
                    )
                )
        value = chart_payload("candlestick")
        value["series"].append({"name": "均价", "data": [11, 12]})
        self.assertEqual(self.parse(value), value)

    def test_pie_rejects_negative_zero_and_mismatched_categories(self):
        for data in ([-1, 2], [0, 0], [1]):
            self.assertIsNone(
                self.parse(
                    chart_payload("pie", series=[{"name": "构成", "data": data}])
                )
            )
        self.assertIsNone(self.parse(chart_payload("pie", categories=None)))

    def test_material_hook_false_or_exception_degrades(self):
        value = chart_payload()
        self.assertIsNone(self.parse(value, material_validator=lambda _: False))

        def unavailable(_):
            raise RuntimeError("material lookup failed")

        self.assertIsNone(self.parse(value, material_validator=unavailable))
        with patch(
            "app.artifact_charts.validate_material_values", side_effect=RuntimeError
        ):
            self.assertIn("<pre><code>", render_chart_block(json.dumps(value)))

    def test_xss_strings_remain_escaped_data_and_text(self):
        attack = '</script><img src=x onerror="alert(1)"> &'
        document = markdown_to_html(chart_markdown(title=attack, source=attack))
        self.assertIn('class="mf-chart"', document)
        self.assertNotIn("<img", document)
        self.assertNotIn("</script>", document)
        self.assertIn("&lt;/script&gt;", document)

    def test_invalid_block_exact_escaped_fallback(self):
        for raw in (
            '{"type":"bad","title":"<img>"}',
            "<script>bad</script>",
            "x" * (MAX_CHART_CHARS + 1),
        ):
            expected = f"<pre><code>{html.escape(raw)}</code></pre>"
            self.assertEqual(markdown_to_html("```chart\n" + raw + "\n```"), expected)

    def test_unclosed_valid_chart_stays_code(self):
        raw = json.dumps(chart_payload())
        self.assertEqual(
            markdown_to_html("```chart\n" + raw),
            f"<pre><code>{html.escape(raw)}</code></pre>",
        )

    def test_escaped_lone_surrogate_cannot_break_utf8_persistence(self):
        raw = json.dumps(chart_payload(title="\ud800"))
        self.assertIsNone(parse_chart(raw))
        document = prepare_persisted_report(
            "# 结论\n```chart\n" + raw + "\n```", {"format": "html"}
        )
        self.assertIn("<pre><code>", document)
        self.assertTrue(document.encode("utf-8"))

    def test_fences_adjacent_to_prose_and_nested_examples(self):
        block = chart_markdown()
        result = markdown_to_html("结论文字\n" + block + "\n后续文字")
        self.assertIn("<p>结论文字</p>", result)
        self.assertIn('class="mf-chart"', result)
        self.assertIn("<p>后续文字</p>", result)
        self.assertNotIn(
            'class="mf-chart"', markdown_to_html("````markdown\n" + block + "\n````")
        )
        self.assertIn(
            'class="mf-chart"', markdown_to_html(block.replace("```", "~~~~"))
        )

    def test_table_and_ordinary_code_escaping_unchanged(self):
        text = '| 名称 | 数值 |\n| --- | --- |\n| <img> | **2** |\n\n```json\n{"x":"<script>"}\n```'
        result = markdown_to_html(text + "\n" + chart_markdown())
        self.assertIn('<div class="analysis-table-wrap"><table>', result)
        self.assertIn("<td>&lt;img&gt;</td>", result)
        self.assertIn("<td><strong>2</strong></td>", result)
        self.assertIn(
            "<pre><code>{&quot;x&quot;:&quot;&lt;script&gt;&quot;}</code></pre>", result
        )

    def test_mixed_html_conversion(self):
        text = "<h1>结论</h1>\n" + chart_markdown() + "\n<p>解释</p>"
        body = markdown_charts_to_html(text)
        self.assertIn("<h1>结论</h1>", body)
        self.assertIn('class="mf-chart"', body)
        self.assertNotIn("```chart", body)
        self.assertIn(
            'id="mf-chart-renderer"', prepare_persisted_report(text, {"format": "html"})
        )

    def test_json_html_string_cannot_bypass_markdown_escape(self):
        document = render_html_report(
            "# 正文\n" + chart_markdown(title="<div>标题</div>")
        )
        self.assertIn("<h1>正文</h1>", document)
        self.assertNotIn("<div>标题</div>", document)
        self.assertIn('class="mf-chart"', document)

    def test_asset_injection_idempotent_and_no_external_scripts(self):
        document = render_html_report("# 结论\n" + chart_markdown())
        self.assertEqual(inject_chart_assets(document), document)
        self.assertEqual(document.count('id="mf-echarts-runtime"'), 1)
        self.assertEqual(document.count('id="mf-chart-renderer"'), 1)
        self.assertNotIn("<script src=", document)
        self.assertIn("<noscript>", document)
        again = render_html_report(document)
        self.assertEqual(again.count('id="mf-chart-renderer"'), 1)

    def test_missing_assets_do_not_block_persistence(self):
        text = "# 结论\n\n正文照常显示。\n" + chart_markdown()
        with patch("app.artifact_charts.chart_scripts", side_effect=OSError):
            document = prepare_persisted_report(text, {"format": "html"})
        self.assertIn("正文照常显示", document)
        self.assertIn("图表暂未显示", document)
        self.assertNotIn("<script", document)
        self.assertEqual(prepare_persisted_report(text, {"format": "markdown"}), text)

    def test_writer_prompt_and_leak_gate_are_compatible(self):
        self.assertIsNone(WORKFLOW_INTERNAL_LEAK_RE.search(CHART_OUTPUT_INSTRUCTIONS))
        for fmt in ("markdown", "html"):
            prompt = _output_instructions({"format": fmt, "instructions": ""})
            self.assertIn("图表输出规范", prompt)
            self.assertIn("不用代码围栏包裹整篇", prompt)
            text = (
                ("# 结论" if fmt == "markdown" else "<h1>结论</h1>")
                + "\n"
                + chart_markdown()
            )
            self.assertEqual(validate_workflow_report(text, {"format": fmt}), text)
            with self.assertRaises(ValueError):
                validate_workflow_report(
                    text.replace("公开收盘记录", "checkpoint.json"), {"format": fmt}
                )
