#!/usr/bin/env python3
"""Fill blank FastAPI Query descriptions using routes.param_desc constants.

Never overwrites a non-empty description. Minute-bar start_date/end_date
are not given the YYYYMMDD day template.
"""

from __future__ import annotations

import ast
import importlib.util
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from routes.param_desc import NAME_TO_TEXT

_count_path = Path(__file__).with_name("count_route_param_descriptions.py")
_spec = importlib.util.spec_from_file_location(
    "count_route_param_descriptions", _count_path
)
_count = importlib.util.module_from_spec(_spec)
assert _spec.loader is not None
_spec.loader.exec_module(_count)
_annotated_calls = _count._annotated_calls
_query_from_call = _count._query_from_call

ROUTES = ROOT / "routes"
SKIP_FILES = {"param_desc.py"}
MINUTE_FUNCS = {"etf_min", "hk_quote_mins", "opt_mins"}

# Mechanical names always map to the shared day-frequency / pagination templates
# unless the function is a minute bar (start_date/end_date skipped).
MECHANICAL_CONST = {
    "limit": "DESC_LIMIT",
    "start_date": "DESC_START_DATE",
    "end_date": "DESC_END_DATE",
    "trade_date": "DESC_TRADE_DATE",
    "fields": "DESC_FIELDS",
}

# Per-(file, func, param) official extras. file is basename.
SPECIFIC: dict[tuple[str, str, str], str] = {}

# Tushare fina / hk / us / fund / cb / rate / macro / futopt / index / flow
for func in (
    "fina_balancesheet",
    "fina_cashflow",
    "fina_audit_route",
    "fina_indicator_route",
    "fina_mainbz",
    "fina_express",
    "fina_forecast",
    "hk_fina_indicator",
    "hk_income",
    "hk_balancesheet",
    "hk_cashflow",
    "us_fina_indicator",
    "us_income",
    "us_balancesheet",
    "us_cashflow",
):
    SPECIFIC[("tushare_fina_routes.py", func, "period")] = "DESC_PERIOD"
    SPECIFIC[("tushare_hk_routes.py", func, "period")] = "DESC_PERIOD"
    SPECIFIC[("tushare_us_routes.py", func, "period")] = "DESC_PERIOD"

for func in (
    "fina_balancesheet",
    "fina_cashflow",
    "fina_audit_route",
    "fina_indicator_route",
    "fina_express",
    "fina_forecast",
    "fina_share_float",
    "fina_repurchase",
):
    SPECIFIC[("tushare_fina_routes.py", func, "ann_date")] = "DESC_ANN_DATE"

SPECIFIC[("tushare_fina_routes.py", "fina_cashflow", "f_ann_date")] = "DESC_F_ANN_DATE"
SPECIFIC[("tushare_cbbond_routes.py", "cb_call", "ann_date")] = "DESC_ANN_DATE"
SPECIFIC[("tushare_fund_routes.py", "fund_portfolio", "ann_date")] = "DESC_ANN_DATE"

for func in ("fina_balancesheet", "fina_cashflow"):
    SPECIFIC[("tushare_fina_routes.py", func, "report_type")] = "DESC_REPORT_TYPE"
    SPECIFIC[("tushare_fina_routes.py", func, "comp_type")] = "DESC_COMP_TYPE"

for func in (
    "rate_shibor_quote",
    "rate_libor",
    "rate_hibor",
    "rate_lpr",
    "rate_wenzhou",
    "rate_guangzhou",
    "rate_us_tycr",
    "rate_us_trycr",
    "rate_us_tltr",
    "rate_us_trltr",
    "rate_us_tbr",
):
    SPECIFIC[("tushare_rate_routes.py", func, "date")] = "DESC_DATE"

SPECIFIC[("tushare_fund_routes.py", "fund_manager", "offset")] = "DESC_OFFSET"
SPECIFIC[("tushare_us_routes.py", "us_basic", "offset")] = "DESC_OFFSET"
SPECIFIC[("tushare_us_routes.py", "us_quote_daily_adj", "offset")] = "DESC_OFFSET"

SPECIFIC[("tushare_futopt_routes.py", "fut_holding", "symbol")] = "DESC_SYMBOL_FUT"
for func in (
    "fut_daily",
    "fut_weekly_monthly",
    "fut_limit",
    "fut_wsr",
    "fut_holding",
    "fut_settle",
):
    SPECIFIC[("tushare_futopt_routes.py", func, "exchange")] = "DESC_EXCHANGE"
SPECIFIC[("tushare_futopt_routes.py", "opt_daily", "exchange")] = "DESC_EXCHANGE_OPT"

for func in ("macro_sf", "macro_m", "macro_pmi"):
    SPECIFIC[("tushare_macro_routes.py", func, "start_m")] = "DESC_START_M"
    SPECIFIC[("tushare_macro_routes.py", func, "end_m")] = "DESC_END_M"
SPECIFIC[("tushare_macro_routes.py", "macro_gdp", "start_q")] = "DESC_START_Q"
SPECIFIC[("tushare_macro_routes.py", "macro_gdp", "end_q")] = "DESC_END_Q"

SPECIFIC[("tushare_us_routes.py", "us_balancesheet", "ind_name")] = "DESC_IND_NAME"
SPECIFIC[("tushare_us_routes.py", "us_cashflow", "ind_name")] = "DESC_IND_NAME"
SPECIFIC[("tushare_flow_routes.py", "flow_ccass_stat", "hk_code")] = "DESC_HK_CODE"
SPECIFIC[("tushare_fund_routes.py", "fund_sales_vol", "year")] = "DESC_YEAR"
SPECIFIC[("tushare_futopt_routes.py", "fut_weekly_detail", "start_week")] = (
    "DESC_START_WEEK"
)
SPECIFIC[("tushare_futopt_routes.py", "fut_weekly_detail", "end_week")] = (
    "DESC_END_WEEK"
)
SPECIFIC[("tushare_index_routes.py", "index_member_ci", "l1_code")] = "DESC_L1_CODE"
SPECIFIC[("tushare_index_routes.py", "index_member_ci", "l2_code")] = "DESC_L2_CODE"
SPECIFIC[("tushare_index_routes.py", "index_member_ci", "l3_code")] = "DESC_L3_CODE"
SPECIFIC[("tushare_index_routes.py", "index_member_ci", "is_new")] = "DESC_IS_NEW"


def _offset(src: str, lineno: int, col: int) -> int:
    lines = src.splitlines(keepends=True)
    return sum(len(line) for line in lines[: lineno - 1]) + col


def _choose_const(file_name: str, func: str, param: str) -> str | None:
    if func in MINUTE_FUNCS and param in {"start_date", "end_date"}:
        return None
    if param in MECHANICAL_CONST:
        return MECHANICAL_CONST[param]
    return SPECIFIC.get((file_name, func, param))


def _insert_kw(src: str, call: ast.Call, const_name: str) -> str:
    start = _offset(src, call.lineno, call.col_offset)
    end = _offset(src, call.end_lineno, call.end_col_offset)
    if end <= start or src[end - 1] != ")":
        raise RuntimeError(f"cannot locate Query close paren at {call.lineno}")
    before = src[: end - 1]
    after = src[end - 1 :]
    segment = src[start:end]
    if "\n" not in segment:
        return before + f", description={const_name}" + after

    close_indent = before[before.rfind("\n") + 1 :]
    if close_indent.strip() == "":
        arg_indent = close_indent + "    "
        head = before[: before.rfind("\n")]
        if not head.rstrip().endswith(","):
            head = head.rstrip() + ","
        return (
            head
            + "\n"
            + arg_indent
            + f"description={const_name},\n"
            + close_indent
            + after
        )
    if not before.rstrip().endswith(","):
        return before + f", description={const_name}" + after
    return before + f" description={const_name}" + after


def _replace_empty_desc(src: str, desc_node: ast.AST, const_name: str) -> str:
    start = _offset(src, desc_node.lineno, desc_node.col_offset)
    end = _offset(src, desc_node.end_lineno, desc_node.end_col_offset)
    return src[:start] + const_name + src[end:]


def _needed_import_names(used: set[str], src: str) -> list[str]:
    tree = ast.parse(src)
    already: set[str] = set()
    for node in tree.body:
        if not isinstance(node, ast.ImportFrom):
            continue
        if node.module != "routes.param_desc":
            continue
        for alias in node.names:
            already.add(alias.asname or alias.name)
    return sorted(used - already)


def _insert_import(src: str, names: list[str]) -> str:
    if not names:
        return src
    tree = ast.parse(src)
    insert_at = 0
    for node in tree.body:
        if isinstance(node, ast.ImportFrom) and node.module == "fastapi":
            insert_at = _offset(src, node.end_lineno, node.end_col_offset)
            break
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            insert_at = _offset(src, node.end_lineno, node.end_col_offset)
    line = "from routes.param_desc import " + ", ".join(names)
    if len(line) > 100:
        line = "from routes.param_desc import (\n    " + ",\n    ".join(names) + ",\n)"
    prefix = src[:insert_at]
    suffix = src[insert_at:]
    if not prefix.endswith("\n"):
        prefix += "\n"
    return (
        prefix + line + "\n" + suffix.lstrip("\n")
        if suffix.startswith("\n")
        else prefix + line + "\n" + suffix
    )


def _iter_param_calls(func: ast.FunctionDef | ast.AsyncFunctionDef):
    args = list(func.args.args) + list(func.args.kwonlyargs)
    defaults = [None] * (len(func.args.args) - len(func.args.defaults))
    defaults += list(func.args.defaults)
    kw_defaults = list(func.args.kw_defaults)
    for arg, default in zip(args, defaults + kw_defaults):
        calls: list[ast.Call] = []
        if isinstance(default, ast.Call):
            calls.append(default)
        calls.extend(_annotated_calls(arg.annotation))
        for call in calls:
            parsed = _query_from_call(call)
            if parsed is None:
                continue
            yield arg.arg, call, parsed


def process_file(path: Path) -> tuple[int, list[str]]:
    src = path.read_text(encoding="utf-8")
    tree = ast.parse(src)
    jobs: list[tuple[int, ast.Call, str, bool, ast.AST | None]] = []
    used: set[str] = set()
    for node in ast.walk(tree):
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        for param, call, parsed in _iter_param_calls(node):
            _kind, desc = parsed
            if (desc or "").strip():
                continue
            const_name = _choose_const(path.name, node.name, param)
            if const_name is None:
                continue
            used.add(const_name)
            desc_node = None
            has_empty = False
            for kw in call.keywords:
                if kw.arg == "description":
                    has_empty = True
                    desc_node = kw.value
            jobs.append(
                (call.end_lineno or call.lineno, call, const_name, has_empty, desc_node)
            )

    if not jobs:
        return 0, []

    jobs.sort(
        key=lambda item: _offset(src, item[1].end_lineno, item[1].end_col_offset),
        reverse=True,
    )
    for _line, call, const_name, has_empty, desc_node in jobs:
        if has_empty and desc_node is not None:
            src = _replace_empty_desc(src, desc_node, const_name)
        else:
            src = _insert_kw(src, call, const_name)

    missing = _needed_import_names(used, src)
    src = _insert_import(src, missing)
    ast.parse(src)  # syntax check
    path.write_text(src, encoding="utf-8")
    return len(jobs), sorted(used)


def main() -> int:
    filled = 0
    files = 0
    for path in sorted(ROUTES.rglob("*.py")):
        if path.name.startswith("test_") or path.name in SKIP_FILES:
            continue
        n, _used = process_file(path)
        if n:
            files += 1
            filled += n
            print(f"{n:3d}  {path.relative_to(ROOT)}")
    print(f"filled={filled} files={files}")
    unknown = [name for name in MECHANICAL_CONST.values() if name not in NAME_TO_TEXT]
    if unknown:
        raise SystemExit(f"unknown constants: {unknown}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
