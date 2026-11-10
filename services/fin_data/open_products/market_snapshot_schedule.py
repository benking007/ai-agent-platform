"""Daily market-snapshot collection. Public requests never call this module.

Tushare jobs exit EXIT_SKIPPED_CONFIG when no token is configured, so the
scheduler records skipped_config instead of success. A per-symbol sweep that
runs out of budget, or where more than PARTIAL_FAILURE_RATIO of the symbols
fail, exits EXIT_PARTIAL. A missing mirror table does not fail a_daily,
industry_daily or hk_daily; collection still publishes the snapshot and logs
mirror_skipped.
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import re
import time
from datetime import date, timedelta
from pathlib import Path

from cron.exit_codes import EXIT_PARTIAL, EXIT_SKIPPED_CONFIG

from .market_snapshot_catalog import CATALOG
from .supplementary_schedule import PARTIAL_FAILURE_RATIO

log = logging.getLogger("fin-data.market-snapshot-schedule")
JOBS = {item["dataset"]: item for item in CATALOG}
SWEEP_BUDGET_SECONDS = 3000


def token_ready():
    """True when an existing Tushare token can be resolved. Never log the value."""
    file_name = (os.environ.get("FIN_DATA_TUSHARE_TOKEN_FILE") or os.environ.get("TUSHARE_TOKEN_FILE") or "").strip()
    if file_name:
        path = Path(file_name)
        if not path.is_file():
            return False
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return False
        return bool(re.fullmatch(r"[0-9a-fA-F]{40,80}", text.strip()))
    if (os.environ.get("TUSHARE_TOKEN") or "").strip():
        return True
    try:
        from clients.tushare_client_pool import _read_env_token
        return bool(_read_env_token())
    except Exception:
        return False


def collection_window(spec, today=None):
    """History and indicator lookbacks, or a short incremental market window."""
    today = today or date.today()
    lookback = spec["lookback_days"]
    if lookback is None:
        return date(1900, 1, 1), today
    return today - timedelta(days=int(lookback)), today


def _emit(status, **payload):
    print(json.dumps({"status": status, **payload}, ensure_ascii=False, default=str), flush=True)


def _symbols(kind):
    from scripts.open_market_runtime import universe
    return [member["symbol"] for member in universe(kind)["members"]]


def run_dataset(spec, *, budget_seconds=SWEEP_BUDGET_SECONDS, today=None):
    from scripts.open_market_runtime import collect_market
    start, end = collection_window(spec, today)
    start_s, end_s = start.isoformat(), end.isoformat()
    if spec["universe"] == "global":
        result = collect_market(spec["dataset"], "*", start_s, end_s)
        _emit("ok", dataset=spec["dataset"], rows=(result.get("quality") or {}).get("row_count"),
              start=start_s, end=end_s)
        return 0
    symbols = _symbols(spec["universe"])
    if not symbols:
        _emit("failed", dataset=spec["dataset"], reason="no governed instruments")
        return 1
    started = time.time()
    stats = {"ok": 0, "empty": 0, "failed": 0, "selected": len(symbols), "unfinished": 0}
    for index, symbol in enumerate(symbols):
        if time.time() - started > budget_seconds:
            stats["unfinished"] = len(symbols) - index
            break
        try:
            result = collect_market(spec["dataset"], symbol, start_s, end_s)
            count = (result.get("quality") or {}).get("row_count")
            if count:
                stats["ok"] += 1
            else:
                stats["empty"] += 1
        except Exception as exc:
            stats["failed"] += 1
            if stats["failed"] <= 5:
                log.warning("market snapshot failed dataset=%s error=%s", spec["dataset"], type(exc).__name__)
    if stats["ok"] == 0 and stats["empty"] == 0:
        _emit("failed", dataset=spec["dataset"], **stats)
        return 1
    processed = stats["ok"] + stats["empty"] + stats["failed"]
    if stats["unfinished"] or stats["failed"] / processed > PARTIAL_FAILURE_RATIO:
        _emit("partial", dataset=spec["dataset"], start=start_s, end=end_s, **stats)
        return EXIT_PARTIAL
    _emit("ok", dataset=spec["dataset"], start=start_s, end=end_s, **stats)
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("dataset", choices=sorted(JOBS))
    args = parser.parse_args(argv)
    spec = JOBS[args.dataset]
    if spec["needs_token"] and not token_ready():
        log.warning("market snapshot skipped dataset=%s reason=Tushare token is not configured", spec["dataset"])
        _emit("skipped_config", dataset=spec["dataset"], reason="Tushare token is not configured")
        return EXIT_SKIPPED_CONFIG
    try:
        return run_dataset(spec)
    except Exception as exc:
        log.warning("market snapshot failed dataset=%s error=%s", spec["dataset"], type(exc).__name__)
        _emit("failed", dataset=spec["dataset"], error=type(exc).__name__)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
