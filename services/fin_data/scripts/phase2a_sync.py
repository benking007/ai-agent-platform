#!/usr/bin/env python3
"""Register, inspect, and safely dry-run Phase 2a definitions."""

from __future__ import annotations

import argparse
import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from jobs.sync_definitions import list_sync_definitions, seed_sync_definitions
from jobs.sync_runtime import execute_manual_definition


def main() -> int:
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("register")
    sub.add_parser("list")
    validate = sub.add_parser("validate")
    validate.add_argument("--definition", action="append")
    validate.add_argument("--all", action="store_true")
    validate.add_argument(
        "--execute", action="store_true", help="allow real upstream/write adapter"
    )
    args = parser.parse_args()
    if args.command == "register":
        print(json.dumps(seed_sync_definitions(), ensure_ascii=False, indent=2))
        return 0
    if args.command == "list":
        print(
            json.dumps(
                list_sync_definitions(), ensure_ascii=False, indent=2, default=str
            )
        )
        return 0
    definitions = list_sync_definitions()
    selected = {value for value in (args.definition or []) if value}
    if not args.all and not selected:
        parser.error("validate requires --all or --definition")
    rows = []
    for item in definitions:
        key = str(item["definition_key"])
        if selected and key not in selected:
            continue
        rows.append(execute_manual_definition(key, dry_run=not args.execute))
    print(json.dumps(rows, ensure_ascii=False, indent=2, default=str))
    return 1 if any(row.get("status") in {"failed", "partial"} for row in rows) else 0


if __name__ == "__main__":
    raise SystemExit(main())
