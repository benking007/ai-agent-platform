#!/usr/bin/env python3
"""Explicit local operator commands. No public bootstrap or admin endpoint."""
import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from compat.config import Settings
from compat.store import Store


def main():
    parser = argparse.ArgumentParser()
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("migrate", help="Create the platform's own schema using configured DB credentials")
    account = commands.add_parser("account", help="Set quota and account availability by stable principal ID")
    account.add_argument("principal_id")
    account.add_argument("--daily-limit", type=int)
    account.add_argument("--enabled", choices=("0", "1"))
    commands.add_parser("export", help="Export the active public OpenAPI and catalog to stdout")
    args = parser.parse_args()
    settings = Settings.from_env()
    if args.command == "export":
        from compat.main import create_app
        from compat.registry import catalog
        app = create_app(settings)
        print(json.dumps({"openapi": app.openapi(), "catalog": catalog()}, ensure_ascii=False, indent=2))
        return
    store = Store(settings)
    if args.command == "migrate":
        store.initialize()
        print("Platform schema is ready")
        return
    if args.daily_limit is not None and args.daily_limit < 1:
        parser.error("daily limit must be positive")
    if args.daily_limit is None and args.enabled is None:
        parser.error("provide --daily-limit or --enabled")
    with store.transaction() as conn:
        row = conn.execute("SELECT id FROM principals WHERE id=?", (args.principal_id,)).fetchone()
        if row is None:
            parser.error("principal does not exist")
        if args.daily_limit is not None:
            conn.execute("UPDATE principals SET daily_limit=? WHERE id=?", (args.daily_limit, args.principal_id))
        if args.enabled is not None:
            conn.execute("UPDATE principals SET enabled=? WHERE id=?", (int(args.enabled), args.principal_id))
    print("Account policy updated")


if __name__ == "__main__":
    main()
