"""领先模块采集：PMI 字段映射 + TE 页面解析（不打网）。"""
from __future__ import annotations

from datetime import date

from core.macro_store import _pmi_rows_to_batch, _row_get, parse_te_pmi_points


def test_row_get_case_insensitive():
    row = {"MONTH": "202607", "PMI020101": 47.0}
    assert _row_get(row, "month") == "202607"
    assert _row_get(row, "pmi020101") == 47.0
    assert _row_get(row, "missing") is None


def test_pmi_never_substitutes_nonmanufacturing_series():
    rows = [
        {
            "MONTH": "202607",
            "PMI010000": 49.2,
            "PMI010400": 49.8,
            "PMI010500": 49.4,
            "PMI020101": 47.0,
            "PMI020301": 48.7,
            "PMI020202": 45.2,
        }
    ]
    batch = _pmi_rows_to_batch(rows)
    by_ind = {ind: (d, v) for ind, d, v, *_ in batch}
    assert by_ind["pmi"] == (date(2026, 7, 1), 49.2)
    assert by_ind["pmi_production"][1] == 49.8
    assert by_ind["pmi_new_orders"][1] == 49.4
    assert all(unit=='指数' and source=='tushare/cn_pmi-v2' for _,_,_,unit,source in batch)


def test_parse_te_description_latest_and_prev():
    html = """
    <meta name="description" content="Manufacturing PMI in the United States decreased to 53.20 points in August from 53.90 points in July of 2026. plus previous releases" />
    <div id="stats"><h2>Manufacturing PMI in the United States decreased to 53.20 points in August from 53.90 points in July of 2026.</h2></div>
    <nav>123 456 789</nav>
    """
    pts = parse_te_pmi_points(html)
    assert pts == [(date(2026, 7, 1), 53.9), (date(2026, 8, 1), 53.2)]


def test_parse_te_empty_on_nav_only():
    html = "<nav>Home 2026 53.2 Contact</nav><footer>Jul 2026 99.9</footer>"
    assert parse_te_pmi_points(html) == []


def test_parse_te_table_inside_table_only():
    html = """
    <meta name="description" content="x" />
    <table>
      <tr><td>Jul 2026</td><td>53.90</td></tr>
      <tr><td>Aug 2026</td><td>53.20</td></tr>
    </table>
    """
    pts = dict(parse_te_pmi_points(html))
    assert pts[date(2026, 7, 1)] == 53.9
    assert pts[date(2026, 8, 1)] == 53.2
