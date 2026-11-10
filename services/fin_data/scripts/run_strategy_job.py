#!/usr/bin/env python3
"""Run one strategy / agent job from the system crontab (cron/strategy_crontab.txt).

Kind: job
Reads: whatever the job reads (fin-data HTTP, MySQL)
Writes: whatever the job writes (paper_* tables, agents/stock-tracker/data)
Target-Layer: strategy
Network: as the job
Default-Mode: write

These jobs are not data collection, so they are not cron_tasks rows. A second
start while the previous run holds the lock exits 0 without running. The child
runs in its own process group and is killed with it on timeout.

  python scripts/run_strategy_job.py reversal_pick_v2
  python scripts/run_strategy_job.py --list
"""
from __future__ import annotations

import argparse
import fcntl
import json
import os
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from cron.child_process import run_child  # noqa: E402

_PYTHON = sys.executable
_STOCK_TRACKER = "../../agents/stock-tracker/scripts"

STRATEGY_COMMANDS: dict[str, list[str]] = {
    "industry_leaders_daily": [
        _PYTHON, "-c",
        "import json,datetime;"
        "from industry_leaders import importer;"
        "d=datetime.date.today().isoformat();"
        "print(json.dumps(importer.import_all(d), ensure_ascii=False))",
    ],
    # Dry-run: prints promote / retire suggestions, changes nothing.
    "industry_leaders_weekly": [
        _PYTHON, "-c",
        "import json;"
        "from industry_leaders import store;"
        "from industry_leaders.importer import (RETIRE_SOFT_BELOW, DEMOTE_TIER1_BELOW, DEMOTE_TIER2_BELOW);"
        "leads=store.list_leaders(active=True, limit=20000);"
        "p=[r for r in leads if (float(r.get('score') or 0) >= DEMOTE_TIER1_BELOW and r['tier']>1) "
        "or (float(r.get('score') or 0) >= DEMOTE_TIER2_BELOW and r['tier']>2)];"
        "q=[r for r in leads if r['tier']==3 and float(r.get('score') or 0) < RETIRE_SOFT_BELOW];"
        "print(json.dumps({'suggest_promote':len(p),'suggest_retire':len(q),"
        "'sample_promote':[{'code':x['stock_code'],'name':x['stock_name'],'score':x['score']} for x in p[:10]],"
        "'sample_retire':[{'code':x['stock_code'],'name':x['stock_name'],'score':x['score']} for x in q[:10]]}, ensure_ascii=False))",
    ],
    "paper_trade_weekly_buy": [
        _PYTHON, "-c", "from services.paper_trade_scheduler import weekly_buy_job; print(weekly_buy_job())",
    ],
    "paper_trade_daily_sell": [
        _PYTHON, "-c", "from services.paper_trade_scheduler import daily_sell_job; print(daily_sell_job())",
    ],
    "paper_trade_weekly_snapshot": [
        _PYTHON, "-c", "from services.paper_trade_scheduler import weekly_snapshot_job; print(weekly_snapshot_job())",
    ],
    # Without --date the script uses today (Beijing) and does nothing on a non-trading day.
    "reversal_pick_v2": [_PYTHON, f"{_STOCK_TRACKER}/reversal_pick_v2.py", "--max-mcap", "1000000"],
    "stock_tracker_portfolio_view": [
        _PYTHON, f"{_STOCK_TRACKER}/portfolio_view.py",
        "--strategy", "reversal", "--version", "v2.0",
        "--capital", "100000", "--snapshot", "--out", "both",
    ],
    # Needs DINGTALK_WEBHOOK_URL / IMHUB_SMTP_PASS from /root/.agim/env and the
    # claude / codex CLIs on a login PATH.
    "stock_tracker_morning_brief": [
        "/bin/bash", "-lc",
        "set -a; [ -f /root/.agim/env ] && . /root/.agim/env; set +a; "
        f"{_PYTHON} {_STOCK_TRACKER}/morning_brief_v2.py",
    ],
}

DEFAULT_TIMEOUT_SECONDS = 1800
LOCK_DIR_ENV = "FIN_DATA_STRATEGY_LOCK_DIR"


def _lock_dir() -> Path:
    return Path(os.environ.get(LOCK_DIR_ENV) or ROOT / "data" / "locks")


def run(job: str, *, timeout: int = DEFAULT_TIMEOUT_SECONDS) -> int:
    command = STRATEGY_COMMANDS[job]
    lock_dir = _lock_dir()
    lock_dir.mkdir(parents=True, exist_ok=True)
    started = time.time()
    with open(lock_dir / f"strategy-{job}.lock", "w") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            print(json.dumps({"job": job, "status": "skipped", "reason": "previous run still active"}))
            return 0
        try:
            result = run_child(command, cwd=str(ROOT), timeout=timeout)
        except subprocess.TimeoutExpired as exc:
            sys.stdout.write(str(exc.output or ""))
            sys.stderr.write(str(exc.stderr or ""))
            print(json.dumps({"job": job, "status": "timeout", "timeout_seconds": timeout}))
            return 124
    sys.stdout.write(result.stdout or "")
    sys.stderr.write(result.stderr or "")
    print(json.dumps({
        "job": job,
        "status": "success" if result.returncode == 0 else "failed",
        "exit_code": result.returncode,
        "seconds": round(time.time() - started, 1),
    }))
    return result.returncode


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("job", nargs="?", choices=sorted(STRATEGY_COMMANDS))
    parser.add_argument("--timeout", type=int, default=DEFAULT_TIMEOUT_SECONDS)
    parser.add_argument("--list", action="store_true")
    args = parser.parse_args(argv)
    if args.list or not args.job:
        print("\n".join(sorted(STRATEGY_COMMANDS)))
        return 0
    return run(args.job, timeout=args.timeout)


if __name__ == "__main__":
    raise SystemExit(main())
