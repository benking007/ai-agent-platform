#!/usr/bin/env python3
"""Export every scheduled task as a checklist for an operator to mark keep / disable / delete.

Kind: check
Reads: the same sources as check_task_inventory.py, open_products/reference.json;
       with --from-db also cron_tasks (SELECT only, read-only transaction)
Writes: the --csv / --markdown files given on the command line
Target-Layer: none
Network: none
Default-Mode: read-only

Each row carries a Chinese name, its schedule, the planes it overlaps with and a
suggested action derived from the decisions recorded in
docs/collection-task-architecture-review-20261110.md §8. The "决定" column is left
blank for the operator. --from-db adds production enabled state / schedule and
the rows that exist only in the database; run it on a host whose .env points at
the database to inspect.
"""
from __future__ import annotations

import argparse
import csv
import json
import re
import sys
from collections import defaultdict
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.check_task_inventory import CRONTAB_FILE, inventory, signature  # noqa: E402

PLANE_NAMES = {
    "apscheduler_builtin": "APScheduler 内置任务",
    "command_without_builtin": "只有命令、无内置行",
    "inprocess_hardcoded": "进程内硬编码",
    "ops_sync_definition": "版本化同步定义",
    "runtime_manifest": "独立采集服务",
    "system_crontab": "系统 crontab",
    "systemd_unit": "systemd 单元",
    "database_only": "仅生产库",
}

MANUAL_NAMES = {
    "command_without_builtin": {
        "cleanup_tables": "过期表数据清理",
        "hk_etf_index": "港股 ETF / 指数主档（港交所名单）",
        "industry_leaders_daily": "行业龙头每日导入",
        "industry_leaders_weekly": "行业龙头每周汇总",
        "paper_trade_daily_sell": "模拟盘每日卖出",
        "paper_trade_weekly_buy": "模拟盘每周买入",
        "paper_trade_weekly_snapshot": "模拟盘每周快照",
        "red_k_pick": "红K选股",
        "reversal_pick_v2": "反转选股 v2（stock-tracker Agent）",
        "stock_tracker_leader_pick": "龙头模拟交易（stock-tracker Agent）",
        "stock_tracker_morning_brief": "盘前简报（stock-tracker Agent）",
        "stock_tracker_portfolio_view": "组合视图（stock-tracker Agent）",
        "us_basic": "美股主档",
        "us_etf": "美股 ETF 主档",
        "yahoo_cache_preheat": "Yahoo 行情缓存预热",
    },
    "inprocess_hardcoded": {
        "ops_incremental_daily_1510": "A 股日线盘后增量（15:10）",
        "ops_incremental_daily_1640": "A 股日线盘后增量（16:40）",
        "ops_incremental_daily_2210": "A 股日线盘后增量（22:10）",
        "ops_quality_daily_check": "每日数据质量检查",
        "data_mirror_daily_refresh": "Tushare 镜像日终刷新（A 股/港股日线、指标、复权、申万行业）",
    },
    "ops_sync_definition": {
        "a_eod_bundle@1": "A 股日终三件套（日线、每日指标、复权）",
        "a_daily@1": "A 股日线（三件套子项）",
        "a_daily_basic@1": "A 股每日指标（三件套子项）",
        "adj_factor@1": "A 股复权因子（三件套子项）",
        "hk_daily@1": "港股日线",
        "fund_nav@1": "基金净值",
        "sw_sector@1": "申万行业日线",
        "us_daily@2": "美股日线",
        "financial@1": "财务报表与财务指标",
        "event_a_stock_basic@1": "A 股主档",
        "event_hk_basic@1": "港股主档",
        "event_hk_etf_index@1": "港股 ETF / 指数主档",
        "event_us_basic@1": "美股主档",
        "event_us_etf@1": "美股 ETF 主档",
        "event_etf@1": "A 股 ETF 主档与日线",
        "event_fina@1": "财务事件（分红、回购、流通股）",
        "event_hsgt@1": "沪深港通资金流",
        "event_block_trade@1": "大宗交易",
        "event_rate@1": "利率",
        "conditional_repair@1": "A 股日线条件修复",
        "quality_gate@1": "质量闸门",
    },
    "systemd_unit": {
        "fin-data-rt-hk-snapshot": "港股实时快照（5 秒循环）",
        "fin-data-rt-snapshot-minute": "A 股 / ETF IOPV / 申万实时快照（1 分钟循环）",
        "fin-data-window-factors": "窗口因子日终预热",
        "fin-data-metals": "贵金属日度采集",
    },
}

CRONTAB_NAMES = [
    (r"gold-tracker.*run_daily", "黄金跟踪 Agent 日报"),
    (r"run_window.*premarket", "黄金盘中 Agent（盘前）"),
    (r"run_window.*afternoon", "黄金盘中 Agent（午后）"),
    (r"run_window.*evening", "黄金盘中 Agent（晚间）"),
    (r"run_sqlite_fallback_source_impl", "Yahoo 缓存预热（MySQL 不可写时的 SQLite 兜底）"),
    (r"quarterly_holdings_sync", "iFund 季度持仓同步"),
    (r"daily_nav_sync.*--round morning", "iFund 基金净值同步（早轮）"),
    (r"daily_nav_sync.*--round noon", "iFund 基金净值同步（午轮）"),
    (r"daily_nav_sync", "iFund 基金净值同步（晚轮）"),
]

BASE_MANIFEST_NAMES = {
    "base-etf": "ETF 基础主档",
    "base-industry-members": "行业成分基础数据",
}

STRATEGY_OR_AGENT = {
    "industry_leaders_daily", "industry_leaders_weekly", "paper_trade_daily_sell", "paper_trade_weekly_buy",
    "paper_trade_weekly_snapshot", "red_k_pick", "reversal_pick_v2", "stock_tracker_leader_pick",
    "stock_tracker_morning_brief", "stock_tracker_portfolio_view",
}
ACTIVE_SYNC_DEFINITIONS = {"event_us_basic@1", "event_us_etf@1", "event_hk_etf_index@1"}
SYNC_SERVED_COMMANDS = {"us_basic", "us_etf", "hk_etf_index"}
# D4: master data moves to the versioned sync definitions; the builtin task is stopped first.
D4_BUILTIN_TO_DEFINITION = {
    "a_stock_basic": "event_a_stock_basic@1", "hk_basic": "event_hk_basic@1", "etf_daily": "event_etf@1",
    "fina_event_daily": "event_fina@1", "hsgt_daily": "event_hsgt@1", "block_trade_daily": "event_block_trade@1",
    "rate_daily": "event_rate@1",
}
D4_DEFINITION_TO_BUILTIN = {definition: builtin for builtin, definition in D4_BUILTIN_TO_DEFINITION.items()}
# D5: the A-share daily trio has one writer (ops_incremental_daily); announcements come from ASPD only.
D5_RETIRED_A_DAILY_DEFINITIONS = {"a_eod_bundle@1", "a_daily@1", "a_daily_basic@1", "adj_factor@1", "conditional_repair@1"}
D5_RETIRED_ANNOUNCEMENT_TASKS = {"tushare_announcements_daily"}

COLUMNS = ["编号", "决定", "建议", "建议理由", "中文名称", "平面", "任务ID", "触发", "代码默认启用",
           "生产启用", "生产触发", "超时秒", "涉及产品", "命令签名", "重复情况"]


def product_titles() -> dict[int, str]:
    path = ROOT / "open_products" / "reference.json"
    if not path.exists():
        return {}
    body = json.loads(path.read_text(encoding="utf-8"))
    return {int(op["number"]): op["title"] for op in body.get("operations", []) if op.get("number")}


def trigger_text(trigger: str) -> str:
    every = re.fullmatch(r"every (\d+)s", trigger)
    if every:
        seconds = int(every.group(1))
        for unit, size in (("天", 86400), ("小时", 3600), ("分钟", 60)):
            if seconds >= size and seconds % size == 0:
                return f"每 {seconds // size} {unit}"
        return f"每 {seconds} 秒"
    return {
        "long-running": "常驻循环",
        "manual": "手动",
        "cron_tasks row or sync definition (database only)": "仅生产库行或同步定义",
    }.get(trigger, trigger)


def _strip_schedule(label: str) -> str:
    return re.sub(r"（[^（）]*）$", "", label).strip()


def chinese_name(task: dict[str, Any], builtin_labels: dict[str, str], titles: dict[int, str]) -> str:
    plane, task_id = task["plane"], task["id"]
    if plane == "apscheduler_builtin":
        return builtin_labels.get(task_id, "")
    if plane in MANUAL_NAMES and task_id in MANUAL_NAMES[plane]:
        return MANUAL_NAMES[plane][task_id]
    if plane == "system_crontab":
        return next((name for pattern, name in CRONTAB_NAMES if re.search(pattern, task.get("command", ""))), "")
    if plane == "runtime_manifest":
        if task_id in BASE_MANIFEST_NAMES:
            return BASE_MANIFEST_NAMES[task_id]
        if task_id.startswith("base-calendar-"):
            return f"交易日历（{task_id.rsplit('-', 1)[1]}）"
        if task_id.startswith("base-industry-SW"):
            return f"申万行业分类（{task_id.rsplit('-', 1)[1]}）"
        names = [titles.get(int(p), f"api-{int(p):03d}") for p in task.get("products") or []]
        return "、".join(dict.fromkeys(names))
    return ""


def _crontab_commands() -> dict[str, str]:
    commands = {}
    if CRONTAB_FILE.exists():
        for number, line in enumerate(CRONTAB_FILE.read_text(encoding="utf-8").splitlines(), 1):
            fields = line.strip().split(None, 5)
            if len(fields) == 6 and not line.lstrip().startswith("#"):
                commands[f"line{number}"] = fields[5]
    return commands


def suggestion(task: dict[str, Any], manifest_products: set[int], manifest_signatures: set[str]) -> tuple[str, str]:
    plane, task_id = task["plane"], task["id"]
    products = {int(p) for p in task.get("products") or []}
    if plane == "apscheduler_builtin":
        source_id = task.get("source_id") or task_id
        if source_id.startswith("xtick") and not task.get("enabled_default"):
            return "删除", "XTick 已停更，代码默认停用"
        if source_id in D4_BUILTIN_TO_DEFINITION:
            return "停用", f"D4：改由同步定义 {D4_BUILTIN_TO_DEFINITION[source_id]} 调度，先停本任务再启用定义"
        if source_id in D5_RETIRED_ANNOUNCEMENT_TASKS:
            return "停用", "D5：公告只保留 ASPD（aspd_announcements_daily）"
        if task["signature"] in manifest_signatures:
            return "停用", "D1：同一采集器已由独立采集服务调度"
        if products and products <= manifest_products:
            return "停用", "D1：涉及产品已全部由独立采集服务刷新"
        if products & manifest_products:
            missing = ", ".join(f"api-{p:03d}" for p in sorted(products - manifest_products))
            return "迁移后停用", f"D1：采集服务尚未覆盖 {missing}，先补任务再停用"
        if products:
            return "迁移后停用", "D1：开放平台产品，采集服务尚无对应任务"
        return "保留", ""
    if plane == "command_without_builtin":
        if task_id in STRATEGY_OR_AGENT:
            return "迁出", "策略 / Agent 任务，不属于数据采集"
        if task_id in SYNC_SERVED_COMMANDS:
            return "保留", "由版本化同步定义调度（生产已启用）"
        return "待确认", "代码里没有调度，只可能存在于生产 cron_tasks"
    if plane == "runtime_manifest":
        return "保留", "D1：开放平台产品统一由独立采集服务调度"
    if plane == "ops_sync_definition":
        if task_id in ACTIVE_SYNC_DEFINITIONS:
            return "保留", "生产已启用"
        if task.get("readiness") == "blocked":
            return "待定", "readiness=blocked，尚不能启用"
        if task_id in D4_DEFINITION_TO_BUILTIN:
            return "启用", f"D4：主数据改由同步定义调度，先停内置任务 {D4_DEFINITION_TO_BUILTIN[task_id]}"
        if task_id in D5_RETIRED_A_DAILY_DEFINITIONS:
            return "停用", "D5：A 股日线唯一写入者为盘后增量，本定义保持不启用"
        if task_id == "quality_gate@1":
            return "待定", "与进程内每日质量检查二选一"
        if task_id == "hk_daily@1":
            return "待定", "港股日线写入者另行收敛（mirror_hk_daily 有 3 个写入者）"
        return "待定", "不在 D5 范围内，写入者另行确定"
    if plane == "inprocess_hardcoded":
        if task_id.startswith("ops_incremental_daily"):
            return "保留", "D5：A 股日线唯一写入者"
        if task_id == "data_mirror_daily_refresh":
            return "改造", "D5：去掉 A 股日线、每日指标、复权部分，保留港股和申万行业"
        return "待定", "与同步定义 quality_gate 二选一"
    if plane == "system_crontab":
        command = task.get("command", "")
        if "ifund" in command:
            return "迁出", "iFund 任务，应由 iFund 自己的部署调度"
        if "gold-" in command:
            return "保留", "Agent 任务，不在 fin-data 调度器内"
        return "保留", ""
    if plane == "systemd_unit":
        return "保留", ""
    if plane == "database_only":
        return "待确认", "代码里没有对应内置任务，只存在于生产库"
    return "", ""


def load_database_rows() -> list[dict[str, Any]]:
    from core.db_config import is_mysql
    from core.db_connection import get_connection

    conn = get_connection()
    try:
        conn.execute("START TRANSACTION READ ONLY" if is_mysql() else "BEGIN")
        cur = conn.cursor()
        cur.execute("SELECT id, source_id, label, cron_expr, enabled, builtin_key FROM cron_tasks ORDER BY id")
        rows = [dict(row) for row in cur.fetchall()]
        conn.rollback()
        return rows
    finally:
        conn.close()


def build_rows(db_rows: list[dict[str, Any]] | None = None) -> list[dict[str, Any]]:
    from cron import cron_store

    inv = inventory()
    tasks = inv["tasks"]
    crontab = _crontab_commands()
    for task in tasks:
        if task["plane"] == "system_crontab":
            task["command"] = crontab.get(task["id"], "")
    builtin_labels = {key: str(cfg.get("label") or "") for key, cfg in cron_store.BUILTIN_CRON_TASKS.items()}
    titles = product_titles()
    manifest = [t for t in tasks if t["plane"] == "runtime_manifest"]
    manifest_products = {int(p) for t in manifest for p in t.get("products") or []}
    manifest_signatures = {t["signature"] for t in manifest if t["signature"]}

    peers: dict[str, set[str]] = defaultdict(set)
    by_signature: dict[str, list[dict[str, Any]]] = defaultdict(list)
    by_product: dict[int, list[dict[str, Any]]] = defaultdict(list)
    for task in tasks:
        if task["signature"] and not task["signature"].startswith("sync_definition"):
            by_signature[task["signature"]].append(task)
        for product in task.get("products") or []:
            by_product[int(product)].append(task)
    for group in [*by_signature.values(), *by_product.values()]:
        if len({t["plane"] for t in group}) > 1:
            for task in group:
                key = f"{task['plane']}:{task['id']}"
                peers[key].update(f"{PLANE_NAMES[t['plane']]}:{t['id']}" for t in group
                                  if t["plane"] != task["plane"])

    production: dict[str, dict[str, Any]] = {}
    database_only = []
    if db_rows is not None:
        builtin_keys = set(cron_store.BUILTIN_CRON_TASKS)
        for row in db_rows:
            key = row.get("builtin_key")
            if key in builtin_keys:
                production[key] = row
            else:
                database_only.append({
                    "plane": "database_only", "id": f"cron_tasks#{row['id']}", "trigger": row.get("cron_expr") or "",
                    "signature": signature(cron_store.SOURCE_COMMANDS.get(row.get("source_id")) or []),
                    "enabled_default": None, "products": [], "label": row.get("label") or row.get("source_id") or "",
                    "source_id": row.get("source_id"), "production": row,
                })

    rows = []
    for task in [*tasks, *database_only]:
        action, reason = suggestion(task, manifest_products, manifest_signatures)
        prod = task.get("production") or production.get(task["id"]) if task["plane"] in ("apscheduler_builtin", "database_only") else None
        name = task.get("label") if task["plane"] == "database_only" else chinese_name(task, builtin_labels, titles)
        rows.append({
            "决定": "",
            "建议": action,
            "建议理由": reason,
            "中文名称": _strip_schedule(name) if task["plane"] == "apscheduler_builtin" else name,
            "平面": PLANE_NAMES[task["plane"]],
            "任务ID": task["id"],
            "触发": trigger_text(task["trigger"]),
            "代码默认启用": {True: "是", False: "否"}.get(task.get("enabled_default"), ""),
            "生产启用": "" if not prod else ("是" if int(prod.get("enabled") or 0) == 1 else "否"),
            "生产触发": "" if not prod else (prod.get("cron_expr") or ""),
            "超时秒": task.get("timeout_seconds") or "",
            "涉及产品": " ".join(f"api-{int(p):03d}" for p in task.get("products") or []),
            "命令签名": task["signature"],
            "重复情况": "；".join(sorted(peers.get(f"{task['plane']}:{task['id']}", ()))),
        })
    for number, row in enumerate(rows, 1):
        row["编号"] = number
    return rows


def write_csv(rows: list[dict[str, Any]], path: Path) -> None:
    with path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=COLUMNS)
        writer.writeheader()
        writer.writerows(rows)


def _cell(value: Any) -> str:
    return str(value).replace("|", "\\|").replace("\n", " ")


def write_markdown(rows: list[dict[str, Any]], path: Path, *, from_db: bool) -> None:
    counts: dict[str, int] = defaultdict(int)
    for row in rows:
        counts[row["建议"]] += 1
    lines = [
        "# fin-data 任务勾选清单",
        "",
        "由 `scripts/export_task_checklist.py` 生成，不要手改本文件里的数据列；在「决定」列填写"
        "「保留 / 停用 / 启用 / 改造 / 删除 / 迁出」，或直接在同名 CSV 里填写。"
        "「建议」按复盘文档 §8 的决策记录预填，仅供参考。",
        "",
        "生产启用状态：" + ("已从生产 `cron_tasks` 只读导出。" if from_db else
                     "本版只含代码和配置中的定义，「生产启用」「生产触发」为空，也没有「仅生产库」的行；"
                     "在生产主机执行 `python3 scripts/export_task_checklist.py --from-db --csv ... --markdown ...` 补齐。"),
        "",
        "建议汇总：" + "，".join(f"{k or '（无）'} {v}" for k, v in sorted(counts.items(), key=lambda kv: -kv[1])),
        "",
    ]
    shown = ["编号", "决定", "建议", "建议理由", "中文名称", "任务ID", "触发", "代码默认启用", "生产启用", "重复情况"]
    for plane in PLANE_NAMES.values():
        group = [row for row in rows if row["平面"] == plane]
        if not group:
            continue
        lines += [f"## {plane}（{len(group)}）", "", "| " + " | ".join(shown) + " |",
                  "|" + "---|" * len(shown)]
        lines += ["| " + " | ".join(_cell(row[col]) for col in shown) + " |" for row in group]
        lines.append("")
    path.write_text("\n".join(lines), encoding="utf-8")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Export the scheduled-task checklist.")
    parser.add_argument("--csv", type=Path, help="write a UTF-8 (BOM) CSV for spreadsheet editing")
    parser.add_argument("--markdown", type=Path, help="write a Markdown checklist")
    parser.add_argument("--from-db", action="store_true",
                        help="read cron_tasks (read-only) for production enabled state and database-only rows")
    args = parser.parse_args(argv)
    rows = build_rows(load_database_rows() if args.from_db else None)
    if args.csv:
        write_csv(rows, args.csv)
    if args.markdown:
        write_markdown(rows, args.markdown, from_db=args.from_db)
    if not args.csv and not args.markdown:
        json.dump(rows, sys.stdout, ensure_ascii=False, indent=1)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
