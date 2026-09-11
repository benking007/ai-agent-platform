#!/usr/bin/env python3
"""Count FastAPI Query/Path/Header/Cookie descriptions under routes/.

Empty = no description= kwarg, description="", or description=None.
Does not invent text; this is an audit helper for OpenAPI blanks.
"""

from __future__ import annotations

import argparse
import ast
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PARAM_FUNCS = {"Query", "Path", "Header", "Cookie"}

_DESC_CONSTS: dict[str, str] | None = None


def _desc_consts() -> dict[str, str]:
    global _DESC_CONSTS
    if _DESC_CONSTS is None:
        if str(ROOT) not in sys.path:
            sys.path.insert(0, str(ROOT))
        from routes.param_desc import NAME_TO_TEXT

        _DESC_CONSTS = dict(NAME_TO_TEXT)
    return _DESC_CONSTS


def _const_str(node: ast.AST | None) -> str | None:
    if node is None:
        return None
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.Name):
        return _desc_consts().get(node.id)
    if isinstance(node, ast.Attribute) and isinstance(node.attr, str):
        return _desc_consts().get(node.attr)
    if isinstance(node, ast.JoinedStr):
        parts: list[str] = []
        for value in node.values:
            if isinstance(value, ast.Constant) and isinstance(value.value, str):
                parts.append(value.value)
            else:
                parts.append("*")
        return "".join(parts)
    return None


def _query_from_call(call: ast.Call) -> tuple[str, str | None] | None:
    func = call.func
    name = ""
    if isinstance(func, ast.Name):
        name = func.id
    elif isinstance(func, ast.Attribute):
        name = func.attr
    if name not in PARAM_FUNCS:
        return None
    desc = None
    has_desc = False
    for kw in call.keywords:
        if kw.arg == "description":
            has_desc = True
            desc = _const_str(kw.value)
    if not has_desc:
        return name, ""
    return name, desc or ""


def _annotated_calls(ann: ast.AST | None) -> list[ast.Call]:
    out: list[ast.Call] = []
    if not isinstance(ann, ast.Subscript):
        return out
    value = ann.value
    id_name = value.id if isinstance(value, ast.Name) else ""
    if id_name != "Annotated":
        return out
    sl = ann.slice
    elts = sl.elts if isinstance(sl, ast.Tuple) else [sl]
    for elt in elts:
        if isinstance(elt, ast.Call):
            out.append(elt)
    return out


def scan_file(path: Path) -> list[dict[str, str]]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    rows: list[dict[str, str]] = []
    for node in ast.walk(tree):
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        args = list(node.args.args) + list(node.args.kwonlyargs)
        defaults = [None] * (len(node.args.args) - len(node.args.defaults))
        defaults += list(node.args.defaults)
        kw_defaults = list(node.args.kw_defaults)
        for arg, default in zip(args, defaults + kw_defaults):
            calls: list[ast.Call] = []
            if isinstance(default, ast.Call):
                calls.append(default)
            calls.extend(_annotated_calls(arg.annotation))
            for call in calls:
                parsed = _query_from_call(call)
                if parsed is None:
                    continue
                kind, desc = parsed
                try:
                    rel = str(path.relative_to(ROOT))
                except ValueError:
                    rel = str(path)
                rows.append(
                    {
                        "file": rel,
                        "func": node.name,
                        "param": arg.arg,
                        "kind": kind,
                        "description": desc,
                    }
                )
    return rows


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--root",
        default=str(ROOT / "routes"),
        help="directory to scan (default: services/fin_data/routes)",
    )
    parser.add_argument("--sample", type=int, default=12, help="blank samples to print")
    args = parser.parse_args()
    root = Path(args.root).resolve()
    rows: list[dict[str, str]] = []
    for path in sorted(root.rglob("*.py")):
        if path.name.startswith("test_"):
            continue
        rows.extend(scan_file(path))

    blank = [r for r in rows if not (r["description"] or "").strip()]
    filled = [r for r in rows if (r["description"] or "").strip()]
    ts_all = [r for r in rows if r["param"] == "ts_code"]
    ts_blank = [r for r in ts_all if not (r["description"] or "").strip()]
    ts_filled = [r for r in ts_all if (r["description"] or "").strip()]

    by_file_blank = Counter(r["file"] for r in blank)
    by_param_blank = Counter(r["param"] for r in blank)

    print(f"scanned={root}")
    print(f"params_total={len(rows)}")
    print(f"params_filled={len(filled)}")
    print(f"params_blank={len(blank)}")
    print(f"ts_code_total={len(ts_all)}")
    print(f"ts_code_filled={len(ts_filled)}")
    print(f"ts_code_blank={len(ts_blank)}")
    print("blank_by_file:")
    for name, n in by_file_blank.most_common():
        print(f"  {n:4d}  {name}")
    print("blank_by_param:")
    for name, n in by_param_blank.most_common(20):
        print(f"  {n:4d}  {name}")
    print("blank_samples:")
    for row in blank[: args.sample]:
        print(f"  {row['file']}::{row['func']} {row['kind']} {row['param']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
