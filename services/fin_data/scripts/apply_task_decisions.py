#!/usr/bin/env python3
"""Bring production cron_tasks / ops_sync_definitions in line with cron/task_decisions.py.

Kind: migration
Reads: cron_tasks, cron_logs, ops_sync_definitions, cron/strategy_crontab.txt,
       data/cron-locks (FIN_DATA_CRON_LOCK_DIR)
Writes: cron_tasks.enabled, cron_tasks / cron_logs rows (cleanup), ops_sync_definitions
        enabled + activation_state; only with --apply. Each --apply also writes a record
        of the prior values to data/task-decisions/ (FIN_DATA_TASK_DECISIONS_DIR)
Target-Layer: ops
Network: none
Default-Mode: dry-run

Seeding never changes ``enabled`` on an existing row, so the decisions reach
production only through this script. Phases, in deployment order:

  disable   cron_tasks rows owned by the collector (D1), by a sync definition (D4)
            or superseded (D5) -> enabled=0; retired definitions (D5) -> registered, 0
  activate  D4 definitions -> active, 1. Skipped per definition while its builtin
            row is still enabled or an instance still runs (source lock / running log)
  cleanup   delete rows whose command was removed (XTick, retired strategies);
            with --include-migrated also the strategy rows now in strategy_crontab.txt
  rollback  restore the prior values saved in a disable / activate record
            (--record PATH); cleanup deletes are not reversible, back up first

The fin-data process registers schedules at start-up: restart it after
"disable" and again after "activate". A disabled cron_tasks row already stops
at its next fire without a restart.

  python scripts/apply_task_decisions.py                      # plan for every phase
  python scripts/apply_task_decisions.py --apply --phase disable
  python scripts/apply_task_decisions.py --apply --phase activate
  python scripts/apply_task_decisions.py --apply --phase cleanup --include-migrated
  python scripts/apply_task_decisions.py --apply --phase rollback --record data/task-decisions/<file>.json
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from cron import cron_store  # noqa: E402
from cron.task_decisions import (  # noqa: E402
    MIGRATED_STRATEGY_SOURCES,
    REMOVED_SOURCES,
    RETIRED_SYNC_DEFINITIONS,
    SYNC_DEFINITION_OWNED_BUILTINS,
    disabled_builtin_reason,
)

STRATEGY_CRONTAB = ROOT / "cron" / "strategy_crontab.txt"
PHASES = ("disable", "activate", "cleanup", "rollback")
RECORD_DIR_ENV = "FIN_DATA_TASK_DECISIONS_DIR"
DEFAULT_RECORD_DIR = ROOT / "data" / "task-decisions"
RUNNING_LOG_WINDOW = timedelta(hours=3)


def aps_to_vixie(expr: str) -> str:
    """APScheduler counts weekdays from Monday=0; vixie cron from Sunday=0 (7 is Sunday too)."""
    fields = expr.split()
    if len(fields) != 5:
        return expr

    def shift(match: re.Match[str]) -> str:
        return str(int(match.group(0)) + 1)

    dow = fields[4]
    if dow != "*" and "/" not in dow:
        dow = re.sub(r"\d+", shift, dow)
    return " ".join([*fields[:4], dow])


def strategy_crontab_schedule(path: Path = STRATEGY_CRONTAB) -> dict[str, str]:
    schedule: dict[str, str] = {}
    if not path.exists():
        return schedule
    for line in path.read_text(encoding="utf-8").splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        match = re.search(r"run_strategy_job\.py\s+(\w+)", stripped)
        fields = stripped.split(None, 5)
        if match and len(fields) == 6:
            schedule[match.group(1)] = " ".join(fields[:5])
    return schedule


def _rows(conn: Any, sql: str, params: tuple = ()) -> list[dict[str, Any]]:
    cur = conn.execute(sql, params)
    names = [col[0] for col in cur.description]
    return [
        dict(row) if isinstance(row, dict) else dict(zip(names, tuple(row)))
        for row in cur.fetchall()
    ]


def _source_busy(conn: Any, source_id: str, task_ids: list[int], now: datetime) -> str | None:
    try:
        fd = cron_store._acquire_source_lock(source_id)
    except cron_store._SourceLockBusy:
        return "source lock held"
    if fd is not None:
        os.close(fd)
    if not task_ids:
        return None
    since = (now - RUNNING_LOG_WINDOW).strftime("%Y-%m-%dT%H:%M:%S+08:00")
    marks = ",".join("?" for _ in task_ids)
    running = _rows(
        conn,
        f"SELECT id FROM cron_logs WHERE status = 'running' AND started_at >= ? AND task_id IN ({marks})",
        (since, *task_ids),
    )
    return f"running cron_logs {[r['id'] for r in running]}" if running else None


def build_plan(conn: Any, *, now: datetime | None = None) -> dict[str, Any]:
    now = now or datetime.now(cron_store.BEIJING_TZ)
    tasks = _rows(conn, "SELECT id, source_id, label, cron_expr, enabled FROM cron_tasks ORDER BY id")
    definitions = _rows(
        conn,
        "SELECT id, definition_key, version, activation_state, enabled FROM ops_sync_definitions "
        "WHERE is_current = 1 ORDER BY definition_key",
    )
    by_source: dict[str, list[dict[str, Any]]] = {}
    for task in tasks:
        by_source.setdefault(str(task["source_id"]), []).append(task)

    disable = [
        {**task, "reason": disabled_builtin_reason(str(task["source_id"]))}
        for task in tasks
        if int(task["enabled"] or 0) == 1 and disabled_builtin_reason(str(task["source_id"]))
    ]
    retire = [
        d for d in definitions
        if d["definition_key"] in RETIRED_SYNC_DEFINITIONS
        and (int(d["enabled"] or 0) == 1 or d["activation_state"] == "active")
    ]

    owner = {definition: builtin for builtin, definition in SYNC_DEFINITION_OWNED_BUILTINS.items()}
    activate = []
    for d in definitions:
        builtin = owner.get(d["definition_key"])
        if builtin is None or (int(d["enabled"] or 0) == 1 and d["activation_state"] == "active"):
            continue
        rows = by_source.get(builtin, [])
        live = [r["id"] for r in rows if int(r["enabled"] or 0) == 1]
        blocker = f"builtin {builtin} still enabled (cron_tasks {live})" if live else _source_busy(
            conn, builtin, [int(r["id"]) for r in rows], now
        )
        activate.append({**d, "builtin": builtin, "blocker": blocker})

    crontab = strategy_crontab_schedule()
    removed = [t for t in tasks if t["source_id"] in REMOVED_SOURCES]
    migrated = []
    for task in tasks:
        if task["source_id"] not in MIGRATED_STRATEGY_SOURCES:
            continue
        vixie = aps_to_vixie(str(task["cron_expr"]))
        installed = crontab.get(str(task["source_id"]))
        blocker = None
        if int(task["enabled"] or 0) == 1 and installed is None:
            blocker = "enabled in production but commented out in cron/strategy_crontab.txt"
        migrated.append({
            **task, "vixie_expr": vixie, "strategy_crontab_expr": installed,
            "schedule_matches": installed == vixie, "blocker": blocker,
        })
    known = set(cron_store.SOURCE_COMMANDS) | REMOVED_SOURCES | MIGRATED_STRATEGY_SOURCES
    unknown = [t for t in tasks if t["source_id"] not in known]
    return {
        "disable": {"cron_tasks": disable, "retire_definitions": retire},
        "activate": activate,
        "cleanup": {"removed": removed, "migrated": migrated},
        "unknown_source_rows": unknown,
    }


def apply(conn: Any, plan: dict[str, Any], phase: str, *, include_migrated: bool = False) -> dict[str, Any]:
    now = cron_store._now_iso()
    done: dict[str, list[Any]] = {}
    if phase == "disable":
        for task in plan["disable"]["cron_tasks"]:
            conn.execute("UPDATE cron_tasks SET enabled = 0, updated_at = ? WHERE id = ?", (now, task["id"]))
        for d in plan["disable"]["retire_definitions"]:
            conn.execute(
                "UPDATE ops_sync_definitions SET enabled = 0, activation_state = 'registered' WHERE id = ?",
                (d["id"],),
            )
        done = {
            "disabled_cron_tasks": [t["id"] for t in plan["disable"]["cron_tasks"]],
            "retired_definitions": [d["definition_key"] for d in plan["disable"]["retire_definitions"]],
        }
    elif phase == "activate":
        ready = [d for d in plan["activate"] if not d["blocker"]]
        for d in ready:
            conn.execute(
                "UPDATE ops_sync_definitions SET enabled = 1, activation_state = 'active' WHERE id = ?",
                (d["id"],),
            )
        done = {
            "activated": [f"{d['definition_key']}@{d['version']}" for d in ready],
            "blocked": [{"definition": d["definition_key"], "blocker": d["blocker"]}
                        for d in plan["activate"] if d["blocker"]],
        }
    elif phase == "cleanup":
        rows = list(plan["cleanup"]["removed"])
        blocked = []
        if include_migrated:
            for task in plan["cleanup"]["migrated"]:
                (blocked if task["blocker"] else rows).append(task)
        for task in rows:
            conn.execute("DELETE FROM cron_logs WHERE task_id = ?", (task["id"],))
            conn.execute("DELETE FROM cron_tasks WHERE id = ?", (task["id"],))
        done = {
            "deleted_cron_tasks": [{"id": t["id"], "source_id": t["source_id"]} for t in rows],
            "kept_blocked": [{"id": t["id"], "source_id": t["source_id"], "blocker": t["blocker"]} for t in blocked],
        }
    conn.commit()
    return done


def prior_values(plan: dict[str, Any], phase: str) -> dict[str, Any]:
    if phase == "disable":
        tasks = plan["disable"]["cron_tasks"]
        definitions = plan["disable"]["retire_definitions"]
    elif phase == "activate":
        tasks = []
        definitions = [d for d in plan["activate"] if not d["blocker"]]
    else:
        return {"cleanup": plan["cleanup"]}
    return {
        "cron_tasks": [{"id": t["id"], "source_id": t["source_id"], "enabled": t["enabled"]} for t in tasks],
        "ops_sync_definitions": [
            {"id": d["id"], "definition_key": d["definition_key"], "version": d["version"],
             "enabled": d["enabled"], "activation_state": d["activation_state"]}
            for d in definitions
        ],
    }


def write_record(phase: str, prior: dict[str, Any], result: dict[str, Any]) -> Path:
    directory = Path(os.getenv(RECORD_DIR_ENV) or DEFAULT_RECORD_DIR)
    directory.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(cron_store.BEIJING_TZ).strftime("%Y%m%dT%H%M%S")
    path = directory / f"{phase}-{stamp}.json"
    path.write_text(
        json.dumps({"phase": phase, "prior": prior, "result": result}, ensure_ascii=False, indent=2, default=str),
        encoding="utf-8",
    )
    return path


def rollback(conn: Any, record: dict[str, Any]) -> dict[str, Any]:
    if record.get("phase") not in ("disable", "activate"):
        raise ValueError(f"only disable / activate records can be rolled back, got {record.get('phase')!r}")
    prior = record["prior"]
    now = cron_store._now_iso()
    for task in prior["cron_tasks"]:
        conn.execute(
            "UPDATE cron_tasks SET enabled = ?, updated_at = ? WHERE id = ?",
            (int(task["enabled"] or 0), now, task["id"]),
        )
    for d in prior["ops_sync_definitions"]:
        conn.execute(
            "UPDATE ops_sync_definitions SET enabled = ?, activation_state = ? WHERE id = ?",
            (int(d["enabled"] or 0), d["activation_state"], d["id"]),
        )
    conn.commit()
    return {
        "restored_cron_tasks": [t["id"] for t in prior["cron_tasks"]],
        "restored_definitions": [f"{d['definition_key']}@{d['version']}" for d in prior["ops_sync_definitions"]],
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Apply the task ownership decisions to production rows.")
    parser.add_argument("--apply", action="store_true", help="write; without it only the plan is printed")
    parser.add_argument("--phase", choices=PHASES, help="required with --apply")
    parser.add_argument("--include-migrated", action="store_true",
                        help="cleanup also deletes the strategy rows (install cron/strategy_crontab.txt first)")
    parser.add_argument("--db-path", help="SQLite path for local runs; production uses the configured MySQL")
    parser.add_argument("--record", help="rollback: the record file written by an earlier --apply")
    args = parser.parse_args(argv)
    if args.apply and not args.phase:
        parser.error("--apply requires --phase")
    if args.phase == "rollback" and not args.record:
        parser.error("--phase rollback requires --record")

    cron_store.init_cron_tables(args.db_path)
    conn = cron_store.get_connection(args.db_path)
    try:
        if args.phase == "rollback" and args.apply:
            record = json.loads(Path(args.record).read_text(encoding="utf-8"))
            result = rollback(conn, record)
            print(json.dumps({"phase": "rollback", "record": args.record, **result},
                             ensure_ascii=False, indent=2, default=str))
            return 0
        plan = build_plan(conn)
        if not args.apply or args.phase == "rollback":
            print(json.dumps(plan, ensure_ascii=False, indent=2, default=str))
            return 0
        prior = prior_values(plan, args.phase)
        result = apply(conn, plan, args.phase, include_migrated=args.include_migrated)
    except Exception:
        cron_store._rollback_quietly(conn)
        raise
    finally:
        conn.close()
    record_path = write_record(args.phase, prior, result)
    print(json.dumps({"phase": args.phase, "record": str(record_path), **result},
                     ensure_ascii=False, indent=2, default=str))
    blocked = result.get("blocked") or result.get("kept_blocked")
    return 3 if blocked else 0


if __name__ == "__main__":
    raise SystemExit(main())
