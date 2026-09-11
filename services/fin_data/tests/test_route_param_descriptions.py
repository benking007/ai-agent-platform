"""Contract: blank OpenAPI Query descriptions stay filled via shared templates."""

from __future__ import annotations

import ast
from pathlib import Path

from routes.param_desc import MECHANICAL, NAME_TO_TEXT

ROOT = Path(__file__).resolve().parents[1]


def _load_count():
    import importlib.util

    path = ROOT / "scripts" / "count_route_param_descriptions.py"
    spec = importlib.util.spec_from_file_location(
        "count_route_param_descriptions", path
    )
    mod = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(mod)
    return mod


def test_mechanical_templates_are_non_empty():
    for name, text in MECHANICAL.items():
        assert text.strip(), name
        assert "YYYYMMDD" in text or name in {"limit", "fields"}


def test_tushare_routes_have_no_blank_query_descriptions():
    count = _load_count()
    rows = []
    for path in sorted((ROOT / "routes").glob("tushare_*.py")):
        rows.extend(count.scan_file(path))
    blank = [r for r in rows if not (r["description"] or "").strip()]
    assert blank == []


def test_mechanical_param_names_have_no_blanks_in_routes():
    count = _load_count()
    rows = []
    for path in sorted((ROOT / "routes").rglob("*.py")):
        if path.name.startswith("test_") or path.name == "param_desc.py":
            continue
        rows.extend(count.scan_file(path))
    blank = [
        r
        for r in rows
        if r["param"] in MECHANICAL and not (r["description"] or "").strip()
    ]
    assert blank == []


def test_minute_bar_dates_are_not_day_templates():
    count = _load_count()
    minute_funcs = {"etf_min", "hk_quote_mins", "opt_mins"}
    for path in sorted((ROOT / "routes").glob("tushare_*.py")):
        for row in count.scan_file(path):
            if row["func"] not in minute_funcs:
                continue
            if row["param"] not in {"start_date", "end_date"}:
                continue
            desc = row["description"]
            assert desc.strip()
            assert desc not in {
                MECHANICAL["start_date"],
                MECHANICAL["end_date"],
            }
            assert "YYYYMMDD" not in desc


def test_existing_literal_descriptions_are_not_rewritten_to_constants():
    """Income already had period/report_type/comp_type literals; keep them."""
    path = ROOT / "routes" / "tushare_fina_routes.py"
    tree = ast.parse(path.read_text(encoding="utf-8"))
    found = {}
    for node in ast.walk(tree):
        if not isinstance(node, ast.FunctionDef) or node.name != "fina_income":
            continue
        for arg, default in zip(
            node.args.args,
            [None] * (len(node.args.args) - len(node.args.defaults))
            + list(node.args.defaults),
        ):
            if not isinstance(default, ast.Call):
                continue
            for kw in default.keywords:
                if kw.arg != "description":
                    continue
                if isinstance(kw.value, ast.Constant) and isinstance(
                    kw.value.value, str
                ):
                    found[arg.arg] = kw.value.value
    assert found["period"] == "报告期 e.g. 20251231"
    assert found["report_type"] == "参考 Tushare 文档"
    assert found["comp_type"] == "1工商业 2银行 3保险 4证券"


def test_count_tool_resolves_desc_constants(tmp_path):
    assert NAME_TO_TEXT["DESC_LIMIT"] == MECHANICAL["limit"]
    count = _load_count()
    path = tmp_path / "probe.py"
    path.write_text(
        "from fastapi import Query\n"
        "from routes.param_desc import DESC_LIMIT\n"
        "def foo(limit: int = Query(10, description=DESC_LIMIT)):\n"
        "    return limit\n",
        encoding="utf-8",
    )
    rows = count.scan_file(path)
    assert rows[0]["description"] == MECHANICAL["limit"]
