#!/usr/bin/env python3
"""Preview or remove Kaipanla records stored more than seven days ago.

Default is dry-run. ``--apply`` runs bounded database cleanup only; this script
does not contact market-data upstreams. Uses the configured MySQL/SQLite Store.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

SERVICE_ROOT = Path(__file__).resolve().parents[1]
if str(SERVICE_ROOT) not in sys.path:
    sys.path.insert(0, str(SERVICE_ROOT))

from kaipanla.store import Store  # noqa: E402


def run_cleanup(store, **kwargs):
    from kaipanla.retention import cleanup
    return cleanup(store, **kwargs)


def _positive_int(text):
    value = int(text)
    if value < 1:
        raise argparse.ArgumentTypeError("must be a positive integer")
    return value


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true", help="实际删除；默认仅预览超过七天的记录")
    parser.add_argument("--batch-size", type=_positive_int, default=500, help="单批删除上限（默认500）")
    parser.add_argument("--max-batches", type=_positive_int, default=200, help="本次最多删除批数（默认200）")
    args = parser.parse_args(argv)
    try:
        report = run_cleanup(Store(), apply=args.apply, retention_days=7,
                             batch_size=args.batch_size, max_batches=args.max_batches)
        status = report.get("status")
        exit_code = 0 if status in {"healthy", "busy", "skipped"} or (status == "partial" and not report.get("errors")) else 1
    except ValueError:
        report, exit_code = {"status": "failed", "reason_code": "invalid_cleanup_parameters", "apply": args.apply}, 2
    except Exception:
        report, exit_code = {"status": "failed", "reason_code": "cleanup_failed", "apply": args.apply}, 1
    json.dump(report, sys.stdout, ensure_ascii=False)
    sys.stdout.write("\n")
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
