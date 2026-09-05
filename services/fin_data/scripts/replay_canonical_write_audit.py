#!/usr/bin/env python3
"""Replay one Phase 1-5 shadow_write_audit payload into the canonical sink."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core.db_config import require_mysql_production
from sync.canonical_sink import replay_audit


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("audit_id", type=int)
    args = parser.parse_args()
    require_mysql_production("replay_canonical_write_audit.py")
    result = replay_audit(args.audit_id)
    print(
        json.dumps(
            {
                "audit_id": args.audit_id,
                "status": result.status,
                "source_key": result.source_key,
                "canonical_table": result.canonical_table,
                "written": result.written,
                "skipped": result.skipped,
                "ingest_run_id": result.ingest_run_id,
                "new_audit_id": result.audit_id,
            },
            ensure_ascii=False,
            sort_keys=True,
        )
    )
    return 0 if result.ok else 2


if __name__ == "__main__":
    raise SystemExit(main())
