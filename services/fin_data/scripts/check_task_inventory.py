#!/usr/bin/env python3
"""Read-only inventory of every collection task definition, across all schedulers.

Kind: check
Reads: cron/cron_store.py, cron/scheduler.py, jobs/sync_definitions.py,
       data_mirror/_cron.py (text only), runtime manifests, cron/fin_data_crontab.txt,
       cron/strategy_crontab.txt,
       install/systemd/*.service|timer, deploy/*.service|timer
Writes: none
Target-Layer: none
Network: none
Default-Mode: read-only

fin-data schedules collectors from several planes: the APScheduler builtin table,
the hard-coded in-process jobs, versioned ops_sync_definitions, the fin_data_runtime
manifests, the system crontab and fin_data's own systemd units. This script loads
all of them from source and
reports the same collector (or the same OpenAPI product) being scheduled by more
than one plane. A builtin seeded disabled (cron/task_decisions.py) is listed but
takes no part in overlaps. Activation state that lives only in the production
database (cron_tasks.enabled, ops_sync_definitions.enabled) is not visible here;
a sync definition overlap is therefore reported as gated, not as a confirmed
double run.

  python scripts/check_task_inventory.py              # summary JSON
  python scripts/check_task_inventory.py --details    # include every task
  python scripts/check_task_inventory.py --fail-on-overlap
"""

from __future__ import annotations

import argparse
import json
import re
import shlex
import sys
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any, Iterable

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

COLLECTION_SERVICE = ROOT.parent / "fin_data_runtime" / "deploy" / "financial-collection.service"
CRONTAB_FILE = ROOT / "cron" / "fin_data_crontab.txt"
STRATEGY_CRONTAB_FILE = ROOT / "cron" / "strategy_crontab.txt"
MIRROR_CRON_FILE = ROOT / "data_mirror" / "_cron.py"

# Window and paging flags change on every run; they do not identify a collector.
_WINDOW_FLAGS = {
    "--start", "--end", "--date", "--day", "--begin-date", "--end-date", "--days",
    "--since", "--limit", "--max-age-hours", "--keep-latest", "--force",
    "--no-verify-ssl", "--data-dir", "--max-mcap",
}
_PYTHON_NAMES = {"python", "python3"}
_ENTRY = re.compile(
    r"(?P<path>/?(?:\.\./)*(?:[\w.-]+/)*[\w.-]+\.(?:py|sh))|(?:-m\s+|from\s+|['\"])(?P<module>open_products\.\w+|app\.open_data\.\w+)"
)


def _is_python(token: str) -> bool:
    name = Path(token).name
    return name in _PYTHON_NAMES or name.startswith("python3") or token == sys.executable


def signature(argv: Iterable[str]) -> str:
    """Stable collector identity: entrypoint + subcommand + identity flags.

    Window flags, placeholders and the interpreter are dropped so that the same
    collector scheduled by different planes (absolute venv python vs "python",
    fixed dates vs {start}/{end}) compares equal.
    """
    tokens = [str(t) for t in argv]
    if not tokens:
        return ""
    if tokens[0] == "/bin/bash" or any(t in {"-c", "-lc"} for t in tokens[:3]):
        return _inline_signature(" ".join(tokens))
    while tokens and (_is_python(tokens[0]) or tokens[0] == "-u"):
        tokens = tokens[1:]
    if tokens and tokens[0] == "-m" and len(tokens) > 1:
        entry, rest = tokens[1], tokens[2:]
    elif tokens:
        entry, rest = tokens[0], tokens[1:]
    else:
        return ""
    return " ".join([_entry_name(entry), *_identity_args(rest)])


def _entry_name(entry: str) -> str:
    entry = re.sub(r"^.*/services/fin_data/", "", entry)
    if entry.startswith("/"):
        entry = "/".join(entry.split("/")[-2:])
    entry = entry.replace("/", ".")
    entry = re.sub(r"\.(py|sh)$", "", entry)
    return entry.lstrip(".")


def _identity_args(rest: list[str]) -> list[str]:
    out: list[str] = []
    skip_value = False
    for index, token in enumerate(rest):
        if skip_value:
            skip_value = False
            continue
        if token.startswith("-"):
            value = rest[index + 1] if index + 1 < len(rest) else None
            takes_value = value is not None and not value.startswith("-")
            if token in _WINDOW_FLAGS or (takes_value and "{" in value) or (takes_value and value == "*"):
                skip_value = takes_value
                continue
            out.append(token)
            continue
        if "{" in token or token.startswith("$"):
            continue
        out.append(token)
    return out


def _inline_signature(code: str) -> str:
    """Best effort for `python -c` / `bash -lc` one-liners: first entrypoint plus its literal args.

    Handles both shell words (`crawl/x.py --task $t`) and Python argv lists
    (`[sys.executable, 'scripts/x.py', 'screen', '--date', d]`); variables become
    placeholders so that a window value bound at run time is dropped like `{end}`.
    """
    match = _ENTRY.search(code)
    if not match:
        imports = [f"{a}.{b}" for a, b in re.findall(r"from\s+([\w.]+)\s+import\s+(\w+)", code)]
        # A shared connection helper says nothing about which collector a one-liner runs.
        named = [name for name in imports if not name.startswith("core.db_connection.")]
        target = "+".join(named or imports) or re.sub(r"\s+", " ", code)[:60]
        return "inline:" + target
    entry = _entry_name(match.group("path")) if match.group("path") else match.group("module")
    tail = code[match.end():]
    if re.match(r"""\s*['"]?\s*,""", tail):
        segment = re.split(r"[\])]", tail, maxsplit=1)[0]
        args = []
        for part in segment.split(",")[1:]:
            part = part.strip()
            literal = re.fullmatch(r"""['"]([^'"]*)['"]""", part)
            args.append(literal.group(1) if literal else "{" + part + "}")
    else:
        segment = re.split(r";|&&|\|\||\s\d?>>?\s|\)\s*$", tail, maxsplit=1)[0]
        segment = re.sub(r"\$\([^)]*\)?", "{subshell}", segment)
        try:
            args = shlex.split(segment)
        except ValueError:
            args = segment.split()
    return " ".join([entry, *_identity_args(args)])


def _task(plane: str, task_id: str, argv: list[str] | None, trigger: str, **extra: Any) -> dict[str, Any]:
    fallback = extra.pop("signature", "")
    return {
        "plane": plane,
        "id": task_id,
        "trigger": trigger,
        "signature": signature(argv) if argv else fallback,
        **extra,
    }


def load_apscheduler_builtin() -> list[dict[str, Any]]:
    from cron import cron_store
    from open_products import market_snapshot_catalog, supplementary_catalog

    products = {item["source_id"]: list(item["products"]) for item in supplementary_catalog.CATALOG}
    products.update({item["source_id"]: list(item["products"]) for item in market_snapshot_catalog.CATALOG})
    tasks = []
    for key, cfg in cron_store.BUILTIN_CRON_TASKS.items():
        source_id = str(cfg.get("source_id") or key)
        tasks.append(_task(
            "apscheduler_builtin", key, cron_store.SOURCE_COMMANDS.get(source_id), cfg["cron_expr"],
            enabled_default=bool(cfg.get("enabled")),
            products=products.get(source_id, []),
            timeout_seconds=cron_store._TASK_TIMEOUTS.get(source_id, 1800),
            source_id=source_id,
        ))
    builtin_sources = {str(c.get("source_id") or k) for k, c in cron_store.BUILTIN_CRON_TASKS.items()}
    # Commands with no builtin row run only from an operator-created cron_tasks row
    # or from a sync definition; neither schedule is reproducible from code.
    for source_id in sorted(set(cron_store.SOURCE_COMMANDS) - builtin_sources):
        tasks.append(_task(
            "command_without_builtin", source_id, cron_store.SOURCE_COMMANDS[source_id],
            "cron_tasks row or sync definition (database only)",
            enabled_default=None, products=[], source_id=source_id,
        ))
    return tasks


def load_inprocess() -> list[dict[str, Any]]:
    from cron import scheduler

    tasks = [
        _task("inprocess_hardcoded", job_id, None, expr, signature="ops_jobs incremental daily_kline A",
              enabled_default=True, products=[])
        for job_id, expr in scheduler._INCREMENTAL_SLOTS
    ]
    tasks.append(_task("inprocess_hardcoded", "ops_quality_daily_check", None, scheduler._quality_cron_expr(),
                       signature="quality.quality_runner run_daily_check", enabled_default=True, products=[]))
    text = MIRROR_CRON_FILE.read_text(encoding="utf-8") if MIRROR_CRON_FILE.exists() else ""
    hour = re.search(r'FIN_DATA_MIRROR_CRON_HOUR",\s*"(\d+)"', text)
    minute = re.search(r'FIN_DATA_MIRROR_CRON_MINUTE",\s*"(\d+)"', text)
    if hour and minute:
        tasks.append(_task("inprocess_hardcoded", "data_mirror_daily_refresh", None,
                           f"{int(minute.group(1))} {int(hour.group(1))} * * mon-fri",
                           signature="data_mirror run_daily_refresh", enabled_default=True, products=[]))
    return tasks


def load_sync_definitions() -> list[dict[str, Any]]:
    from cron import cron_store
    from jobs.sync_definitions import SYNC_DEFINITIONS

    tasks = []
    for item in SYNC_DEFINITIONS:
        params = item.params or {}
        source_id = params.get("source_id")
        argv = cron_store.SOURCE_COMMANDS.get(source_id) if source_id else None
        tasks.append(_task(
            "ops_sync_definition", f"{item.key}@{item.version}", argv, item.cron_expr or "manual",
            signature=f"sync_definition {item.dataset} {item.market} via {params.get('adapter')}",
            enabled_default=False, products=[], dataset=item.dataset, market=item.market,
            canonical=list((params.get("write_targets") or {}).get("canonical", [])),
            mirror=list((params.get("write_targets") or {}).get("mirror", [])),
            readiness=params.get("readiness"),
        ))
    return tasks


def manifest_files() -> list[Path]:
    """Only the collector unit schedules these manifests.

    The unit only existed for open_* collection. When it is not in the repo,
    the JSON files are not a live schedule.
    """
    if not COLLECTION_SERVICE.exists():
        return []
    text = COLLECTION_SERVICE.read_text(encoding="utf-8")
    found = re.findall(r"--manifest\s+(\S+)", text)
    prefix = "/opt/ai-platform/services/fin_data/"
    return [ROOT / f[len(prefix):] for f in found if f.startswith(prefix)]


def load_manifests(files: Iterable[Path] | None = None) -> list[dict[str, Any]]:
    tasks = []
    for path in files if files is not None else manifest_files():
        body = json.loads(path.read_text(encoding="utf-8"))
        for job in body.get("jobs", []):
            tasks.append(_task(
                "runtime_manifest", job["id"], job["command"], f"every {job['interval_seconds']}s",
                enabled_default=True, products=list(job.get("products", [])),
                ttl_seconds=job.get("ttl_seconds"), timeout_seconds=job.get("timeout_seconds", 180),
                manifest=str(path.relative_to(ROOT)) if path.is_relative_to(ROOT) else str(path),
                depends_on=list(job.get("depends_on", job.get("dependencies", []))),
            ))
    return tasks


def load_crontab(path: Path = CRONTAB_FILE, *, id_prefix: str = "") -> list[dict[str, Any]]:
    tasks = []
    if not path.exists():
        return tasks
    for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or re.match(r"^[A-Z_]+=", stripped):
            continue
        fields = stripped.split(None, 5)
        if len(fields) < 6:
            continue
        tasks.append(_task("system_crontab", f"{id_prefix}line{number}", None, " ".join(fields[:5]),
                           signature=_inline_signature(fields[5]), enabled_default=True, products=[]))
    return tasks


def load_systemd(directories: Iterable[Path] | None = None) -> list[dict[str, Any]]:
    """fin_data's own units: timers (OnCalendar) and long-running loops (no timer)."""
    tasks = []
    for directory in directories if directories is not None else (ROOT / "install" / "systemd", ROOT / "deploy"):
        for unit in sorted(directory.glob("*.service")):
            text = unit.read_text(encoding="utf-8")
            command = re.search(r"^ExecStart=(.+)$", text, re.M)
            if not command:
                continue
            timer = unit.with_suffix(".timer")
            calendar = re.search(r"^OnCalendar=(.+)$", timer.read_text(encoding="utf-8"), re.M) if timer.exists() else None
            trigger = calendar.group(1).strip() if calendar else "long-running"
            try:
                argv = shlex.split(command.group(1))
            except ValueError:
                argv = command.group(1).split()
            tasks.append(_task("systemd_unit", unit.stem, argv, trigger, enabled_default=None, products=[]))
    return tasks


def overlaps(tasks: list[dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    by_signature: dict[str, list[dict[str, Any]]] = defaultdict(list)
    by_product: dict[int, list[dict[str, Any]]] = defaultdict(list)
    for task in tasks:
        if task["plane"] == "apscheduler_builtin" and task.get("enabled_default") is False:
            continue
        if task["signature"] and not task["signature"].startswith("sync_definition"):
            by_signature[task["signature"]].append(task)
        for product in task.get("products") or []:
            by_product[int(product)].append(task)

    def cross_plane(group: list[dict[str, Any]]) -> bool:
        return len({t["plane"] for t in group}) > 1

    collector = []
    for sig, group in sorted(by_signature.items()):
        if cross_plane(group):
            ungated = {t["plane"] for t in group} - {"ops_sync_definition"}
            collector.append({
                "signature": sig,
                "gated_by_db_activation": len(ungated) == 1,
                "tasks": [f"{t['plane']}:{t['id']} ({t['trigger']})" for t in group],
            })
    product = []
    for number, group in sorted(by_product.items()):
        if cross_plane(group):
            product.append({
                "product": f"api-{number:03d}",
                "tasks": [f"{t['plane']}:{t['id']} ({t['trigger']})" for t in group],
            })
    return {"collector": collector, "product": product}


def inventory(manifests: Iterable[Path] | None = None) -> dict[str, Any]:
    tasks = [
        *load_apscheduler_builtin(),
        *load_inprocess(),
        *load_sync_definitions(),
        *load_manifests(manifests),
        *load_crontab(),
        *load_crontab(STRATEGY_CRONTAB_FILE, id_prefix="strategy:"),
        *load_systemd(),
    ]
    found = overlaps(tasks)
    planes = Counter(t["plane"] for t in tasks)
    confirmed = [o for o in found["collector"] if not o["gated_by_db_activation"]]
    return {
        "planes": dict(sorted(planes.items())),
        "task_definitions": len(tasks),
        "distinct_collectors": len({t["signature"] for t in tasks if t["signature"]}),
        "collector_overlaps": len(confirmed),
        "gated_collector_overlaps": len(found["collector"]) - len(confirmed),
        "product_overlaps": len(found["product"]),
        "overlaps": found,
        "tasks": tasks,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Static inventory of fin-data collection schedules.")
    parser.add_argument("--details", action="store_true", help="include every task definition")
    parser.add_argument("--fail-on-overlap", action="store_true",
                        help="exit 1 when a collector or product is scheduled by more than one plane")
    args = parser.parse_args(argv)
    report = inventory()
    if not args.details:
        report.pop("tasks")
    print(json.dumps(report, ensure_ascii=False, indent=2, default=str))
    if args.fail_on_overlap and (report["collector_overlaps"] or report["product_overlaps"]):
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
