#!/usr/bin/env python3
"""Explicit migration/import; no credentials or provider data in source control."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from core.db_connection import get_connection
from core.db_config import is_mysql
from open_products.store import initialize, publish, MAX_ARTIFACT_BYTES


def main():
    parser = argparse.ArgumentParser()
    commands = parser.add_subparsers(dest="action", required=True)
    commands.add_parser("migrate")
    child = commands.add_parser("publish")
    child.add_argument("artifact", type=Path)
    args = parser.parse_args()
    conn = get_connection()
    try:
        if args.action == "migrate":
            initialize(conn, mysql=is_mysql())
        else:
            if args.artifact.stat().st_size > MAX_ARTIFACT_BYTES:
                parser.error("artifact too large")
            print(json.dumps(publish(conn, json.loads(args.artifact.read_text())), ensure_ascii=False))
    finally:
        conn.close()


if __name__ == "__main__":
    main()
