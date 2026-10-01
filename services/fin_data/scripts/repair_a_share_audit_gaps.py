#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""按 shadow_write_audit 里的 PARTIAL 代码，定点补写 A 股日频主表。

默认只读。真正写入必须同时带上：

    python3 scripts/repair_a_share_audit_gaps.py --days 15
    python3 scripts/repair_a_share_audit_gaps.py --days 15 --apply --confirm REPAIR_AUDIT_CODES

和 ``reconcile_a_share_daily_gap.py`` 的差别：

- 按日脚本看某一天 mirror 有、主表没有的上市个股，适合整日键差
  （例如 20260924 / 20260929 那种中间日）。它不读审计。
- 本脚本只看最近 ``a_daily`` / ``a_daily_basic`` / ``adj_factor`` 的
  ``shadow_write_audit`` status=``PARTIAL``，且文案是未映射 / 未规范化。
  主数据已经进 ``core_instruments``、mirror 或审计载荷里又有该行时，
  只把这些代码交给 ``write_canonical_rows``。16:10 之后新上市、全市场
  incremental 不再重放的更早日期，走这里。

不拉上游，不改 ``core_instruments``，不推进 ``ALL`` 水位，不注册 cron，
也不打开 ``a_eod_bundle``。部分代码写下、其余仍未映射时，原审计保持
``PARTIAL``。

收口：所选范围内 ``actionable=0``。``actionable`` 是「上市个股已经在、
行情行也在、主表还没有」的代码数。仍未进主数据的代码留在 ``PARTIAL``，
等 16:10 之后再跑本脚本；那不是按日键差，不要改用本脚本扫全部历史日。
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import os
import sys
from datetime import datetime, timedelta, timezone
from typing import Any

_HERE = os.path.dirname(os.path.abspath(__file__))
_FINDATA_ROOT = os.path.dirname(_HERE)
if _FINDATA_ROOT not in sys.path:
    sys.path.insert(0, _FINDATA_ROOT)

from core.db import get_connection  # noqa: E402
from core.symbol_utils import (  # noqa: E402
    SymbolError,
    a_share_listed_equity_sql,
    parse_ts_code,
)
from sync.canonical_sink import write_canonical_rows  # noqa: E402


def _load_mirror_columns() -> tuple[list[str], list[str], list[str]]:
    path = os.path.join(_FINDATA_ROOT, "data_mirror", "_schema.py")
    spec = importlib.util.spec_from_file_location("fin_data_mirror_schema_cols", path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"无法加载 {path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return (
        list(module.A_DAILY_COLS),
        list(module.A_DAILY_BASIC_COLS),
        list(module.ADJ_FACTOR_COLS),
    )


_A_DAILY_COLS, _A_DAILY_BASIC_COLS, _ADJ_FACTOR_COLS = _load_mirror_columns()

CONFIRM_TOKEN = "REPAIR_AUDIT_CODES"
SQL_PATH = os.path.join(_HERE, "repair_a_share_audit_gaps.sql")
SAMPLE_CAP = 20
MAX_LOOKBACK_DAYS = 90
A_MARKETS = frozenset({"SH", "SZ", "BJ"})
MAPPING_ERROR = "could not be mapped/normalized"

DATASETS: dict[str, dict[str, Any]] = {
    "a_daily": {
        "mirror": "mirror_a_daily",
        "market": "market_daily_kline",
        "columns": _A_DAILY_COLS,
        "bar_keys": ("open", "high", "low", "close", "vol", "amount"),
    },
    "a_daily_basic": {
        "mirror": "mirror_a_daily_basic",
        "market": "market_daily_basic",
        "columns": _A_DAILY_BASIC_COLS,
        "bar_keys": ("close", "pe", "pe_ttm", "pb", "turnover_rate", "total_mv"),
    },
    "adj_factor": {
        "mirror": "mirror_adj_factor",
        "market": "market_adj_factor",
        "columns": _ADJ_FACTOR_COLS,
        "bar_keys": ("adj_factor",),
    },
}


def documented_repair_sql() -> str:
    """给人工只读审阅的 SQL。只列出审计，不含写入。"""
    return (
        "-- 只读。不会随部署自动执行。\n"
        "-- 这是按审计代码看 PARTIAL，不是按日对 mirror 和主表。\n"
        "-- 按日键差用 scripts/reconcile_a_share_daily_gap.sql。\n"
        "-- 本脚本默认 dry-run。写入复用 write_canonical_rows，不推进 ALL 水位：\n"
        "--   python3 scripts/repair_a_share_audit_gaps.py --days 15\n"
        "--   python3 scripts/repair_a_share_audit_gaps.py --days 15 "
        "--apply --confirm REPAIR_AUDIT_CODES\n"
        "-- 收口：actionable=0。仍未映射的代码保持 PARTIAL，等主数据出现后再跑。\n"
        "-- 不修改 core_instruments，不打开 a_eod_bundle。\n"
        "\n"
        "SELECT id, source_key, canonical_table, skipped_count, error_message, created_at\n"
        "  FROM shadow_write_audit\n"
        " WHERE status = 'PARTIAL'\n"
        "   AND source_key IN ('a_daily', 'a_daily_basic', 'adj_factor')\n"
        "   AND error_message LIKE '%could not be mapped/normalized%'\n"
        "   AND created_at >= UTC_TIMESTAMP() - INTERVAL 15 DAY\n"
        " ORDER BY id;\n"
    )


def parse_dataset_list(raw: str) -> list[str]:
    names = [part.strip() for part in (raw or "").split(",") if part.strip()]
    if not names:
        raise ValueError("至少指定一个数据集")
    unknown = [name for name in names if name not in DATASETS]
    if unknown:
        raise ValueError(
            f"未知数据集: {', '.join(unknown)}；可选 {', '.join(DATASETS)}"
        )
    seen: set[str] = set()
    ordered: list[str] = []
    for name in names:
        if name not in seen:
            seen.add(name)
            ordered.append(name)
    return ordered


def parse_audit_ids(raw: str) -> list[int]:
    ids: list[int] = []
    seen: set[int] = set()
    for part in (raw or "").split(","):
        token = part.strip()
        if not token:
            continue
        if not token.isdigit() or int(token) <= 0:
            raise ValueError(f"非法 audit id: {token!r}")
        audit_id = int(token)
        if audit_id not in seen:
            seen.add(audit_id)
            ids.append(audit_id)
    return ids


def cutoff_utc(days: int, *, now: datetime | None = None) -> str:
    current = now or datetime.now(timezone.utc)
    if current.tzinfo is None:
        current = current.replace(tzinfo=timezone.utc)
    return (current - timedelta(days=days)).strftime("%Y-%m-%d %H:%M:%S")


def _cell(row: Any, key: str, index: int) -> Any:
    if isinstance(row, dict) or hasattr(row, "keys"):
        return row[key]
    return row[index]


def _spec(dataset: str) -> dict[str, Any]:
    if dataset not in DATASETS:
        raise ValueError(f"未知数据集: {dataset}")
    return DATASETS[dataset]


def _equity(alias: str = "i") -> str:
    return a_share_listed_equity_sql(alias)


def to_compact(value: Any) -> str:
    if hasattr(value, "strftime"):
        return value.strftime("%Y%m%d")
    text = str(value or "").strip().replace("-", "")
    if len(text) < 8 or not text[:8].isdigit():
        raise ValueError(f"非法日期: {value!r}")
    compact = text[:8]
    datetime.strptime(compact, "%Y%m%d")
    return compact


def to_iso(compact: str) -> str:
    return f"{compact[:4]}-{compact[4:6]}-{compact[6:]}"


def _payload_bar(dataset: str, entry: dict[str, Any]) -> dict[str, Any] | None:
    nested = entry.get("row") if isinstance(entry.get("row"), dict) else None
    candidate = nested if nested is not None else entry
    keys = _spec(dataset)["bar_keys"]
    if any(key in candidate for key in keys):
        return dict(candidate)
    return None


def iter_codes(dataset: str, payload: dict[str, Any]) -> list[dict[str, Any]]:
    """从 PARTIAL 载荷抽出代码。增量审计只有 ts_code；sink 审计带完整行。"""
    header_date = payload.get("trade_date")
    found: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    for entry in payload.get("rows") or []:
        if not isinstance(entry, dict):
            found.append(
                {
                    "raw_code": "",
                    "symbol": None,
                    "market": None,
                    "compact": None,
                    "iso": None,
                    "bar": None,
                    "parse_error": "row is not an object",
                }
            )
            continue
        nested = entry.get("row") if isinstance(entry.get("row"), dict) else {}
        raw = (
            entry.get("ts_code")
            or entry.get("symbol")
            or nested.get("ts_code")
            or nested.get("symbol")
            or ""
        )
        date_raw = nested.get("trade_date") or entry.get("trade_date") or header_date
        item: dict[str, Any] = {
            "raw_code": str(raw),
            "symbol": None,
            "market": None,
            "compact": None,
            "iso": None,
            "bar": _payload_bar(dataset, entry),
            "parse_error": None,
        }
        try:
            parsed = parse_ts_code(str(raw))
            item["symbol"] = parsed["symbol"]
            item["market"] = parsed["market"]
        except SymbolError as exc:
            item["parse_error"] = str(exc)
        if date_raw:
            try:
                compact = to_compact(date_raw)
                item["compact"] = compact
                item["iso"] = to_iso(compact)
            except ValueError as exc:
                item["parse_error"] = item["parse_error"] or str(exc)
        if item["bar"] is not None and item["symbol"] and item["compact"]:
            item["bar"]["ts_code"] = item["symbol"]
            item["bar"]["trade_date"] = item["compact"]
        key = (item["symbol"] or item["raw_code"], item["compact"] or "")
        if key in seen:
            continue
        seen.add(key)
        found.append(item)
    return found


def list_audits_sql(*, by_id: bool) -> str:
    where = [
        "status = 'PARTIAL'",
        "source_key IN ('a_daily','a_daily_basic','adj_factor')",
        "error_message LIKE ?",
    ]
    if by_id:
        where.append("id = ?")
    else:
        where.append("created_at >= ?")
    return (
        "SELECT id, source_key, lineage_source, mirror_table, canonical_table, "
        "status, error_message, payload_json, created_at\n"
        "  FROM shadow_write_audit\n"
        f" WHERE {' AND '.join(where)}\n"
        " ORDER BY id ASC"
    )


def load_audits(
    conn: Any,
    datasets: list[str],
    *,
    days: int,
    audit_ids: list[int],
    limit: int,
) -> list[dict[str, Any]]:
    allowed = set(datasets)
    rows: list[Any] = []
    if audit_ids:
        sql = list_audits_sql(by_id=True)
        for audit_id in audit_ids:
            cur = conn.execute(sql, (f"%{MAPPING_ERROR}%", audit_id))
            row = cur.fetchone()
            if row is not None:
                rows.append(row)
    else:
        sql = list_audits_sql(by_id=False) + "\n LIMIT ?"
        cur = conn.execute(
            sql,
            (f"%{MAPPING_ERROR}%", cutoff_utc(days), max(1, limit)),
        )
        rows.extend(cur.fetchall())
    selected: list[dict[str, Any]] = []
    for row in rows:
        source = str(_cell(row, "source_key", 1))
        if source not in allowed:
            continue
        raw_payload = _cell(row, "payload_json", 7)
        try:
            payload = json.loads(raw_payload or "{}")
            if not isinstance(payload, dict):
                raise ValueError("payload is not an object")
            payload_error = None
        except (TypeError, ValueError, json.JSONDecodeError) as exc:
            payload = {}
            payload_error = str(exc)
        selected.append(
            {
                "id": int(_cell(row, "id", 0)),
                "source_key": source,
                "lineage_source": str(_cell(row, "lineage_source", 2) or "tushare"),
                "mirror_table": _cell(row, "mirror_table", 3),
                "payload": payload,
                "payload_error": payload_error,
            }
        )
        if len(selected) >= limit:
            break
    return selected


def _equity_instrument(conn: Any, symbol: str) -> bool:
    sql = (
        "SELECT i.id AS id FROM core_instruments i "
        f"WHERE i.symbol = ? AND {_equity('i')} LIMIT 1"
    )
    row = conn.execute(sql, (symbol,)).fetchone()
    return row is not None


def _any_instrument(conn: Any, symbol: str) -> bool:
    row = conn.execute(
        "SELECT id FROM core_instruments WHERE symbol = ? LIMIT 1",
        (symbol,),
    ).fetchone()
    return row is not None


def _market_present(conn: Any, dataset: str, symbol: str, iso: str) -> bool:
    market = _spec(dataset)["market"]
    sql = (
        f"SELECT k.instrument_id AS instrument_id FROM `{market}` k "
        "JOIN core_instruments i ON i.id = k.instrument_id "
        "WHERE i.symbol = ? AND k.trade_date = ? LIMIT 1"
    )
    row = conn.execute(sql, (symbol, iso)).fetchone()
    return row is not None


def _mirror_bar(conn: Any, dataset: str, symbol: str, compact: str) -> dict[str, Any] | None:
    spec = _spec(dataset)
    cols = spec["columns"]
    quoted = ", ".join(f"`{col}`" for col in cols)
    sql = (
        f"SELECT {quoted} FROM `{spec['mirror']}` "
        "WHERE ts_code = ? AND trade_date = ? LIMIT 1"
    )
    row = conn.execute(sql, (symbol, compact)).fetchone()
    if row is None:
        return None
    return {col: _cell(row, col, index) for index, col in enumerate(cols)}


def classify_code(conn: Any, dataset: str, code: dict[str, Any]) -> dict[str, Any]:
    """一个审计代码落到 actionable / present / 各种不能写的原因。"""
    base = {
        "symbol": code.get("symbol") or code.get("raw_code") or "",
        "trade_date": code.get("iso"),
        "state": "unparsed",
        "bar": None,
    }
    if code.get("parse_error") or not code.get("symbol") or not code.get("compact"):
        base["state"] = "unparsed"
        return base
    if code["market"] not in A_MARKETS:
        base["state"] = "outside_universe"
        return base
    symbol = str(code["symbol"])
    if not _equity_instrument(conn, symbol):
        base["state"] = "outside_universe" if _any_instrument(conn, symbol) else "still_unmapped"
        return base
    if _market_present(conn, dataset, symbol, str(code["iso"])):
        base["state"] = "present"
        return base
    bar = code.get("bar") or _mirror_bar(conn, dataset, symbol, str(code["compact"]))
    if not bar:
        base["state"] = "mirror_missing"
        return base
    bar = dict(bar)
    bar["ts_code"] = symbol
    bar["trade_date"] = code["compact"]
    base["state"] = "actionable"
    base["bar"] = bar
    return base


def _count_states(codes: list[dict[str, Any]]) -> dict[str, int]:
    counts = {
        "actionable": 0,
        "present": 0,
        "still_unmapped": 0,
        "outside_universe": 0,
        "mirror_missing": 0,
        "unparsed": 0,
    }
    for code in codes:
        state = str(code["state"])
        if state not in counts:
            counts[state] = 0
        counts[state] += 1
    return counts


def _blockers(counts: dict[str, int]) -> int:
    return (
        counts.get("still_unmapped", 0)
        + counts.get("outside_universe", 0)
        + counts.get("mirror_missing", 0)
        + counts.get("unparsed", 0)
    )


def inspect_audit(conn: Any, audit: dict[str, Any]) -> dict[str, Any]:
    dataset = audit["source_key"]
    if audit.get("payload_error"):
        codes = [
            {
                "symbol": "",
                "trade_date": None,
                "state": "unparsed",
                "bar": None,
            }
        ]
    else:
        codes = [
            classify_code(conn, dataset, code)
            for code in iter_codes(dataset, audit["payload"])
        ]
    counts = _count_states(codes)
    samples = [
        f"{code['symbol']}@{code['trade_date'] or '?'}"
        for code in codes
        if code["state"] == "actionable"
    ][:SAMPLE_CAP]
    return {
        "id": audit["id"],
        "dataset": dataset,
        "codes": codes,
        "counts": counts,
        "samples": samples,
        "replayable": _blockers(counts) == 0 and bool(codes) and not audit.get("payload_error"),
        "payload_error": audit.get("payload_error"),
    }


def sink_audit_rows(conn: Any, audit: dict[str, Any], rows: list[dict[str, Any]]) -> dict[str, Any]:
    """只走现有 canonical sink。调用方负责提交。不推进水位。"""
    if not rows:
        return {"status": "ok", "written": 0, "skipped": 0, "error": None}
    dataset = audit["source_key"]
    result = write_canonical_rows(
        dataset,
        rows,
        conn=conn,
        mirror_table=audit.get("mirror_table") or _spec(dataset)["mirror"],
        lineage_source=audit.get("lineage_source") or "tushare",
    )
    return {
        "status": result.status,
        "written": int(result.written),
        "skipped": int(result.skipped),
        "error": result.error,
    }


def mark_replayed(conn: Any, audit_id: int) -> None:
    conn.execute(
        "UPDATE shadow_write_audit SET status = 'REPLAYED', resolved_at = ? "
        "WHERE id = ? AND status = 'PARTIAL'",
        (
            datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S"),
            audit_id,
        ),
    )


def repair(
    conn: Any,
    datasets: list[str],
    *,
    days: int,
    audit_ids: list[int],
    limit: int,
    apply: bool,
) -> dict[str, Any]:
    """先分类。``apply`` 只补 actionable，成功且没有残留缺口才标 REPLAYED。"""
    audits = load_audits(
        conn, datasets, days=days, audit_ids=audit_ids, limit=limit
    )
    before = [inspect_audit(conn, audit) for audit in audits]
    sinks: list[dict[str, Any]] = []
    replayed: list[int] = []
    if apply:
        by_id = {audit["id"]: audit for audit in audits}
        for report in before:
            audit = by_id[report["id"]]
            rows = [code["bar"] for code in report["codes"] if code["state"] == "actionable"]
            if rows:
                outcome = sink_audit_rows(conn, audit, rows)
            else:
                outcome = {"status": "ok", "written": 0, "skipped": 0, "error": None}
            if outcome["status"] == "failed":
                conn.rollback()
                sinks.append({"id": report["id"], "dataset": report["dataset"], **outcome})
                continue
            # 部分代码写下后原审计仍是 PARTIAL，避免把未映射代码标成已处理。
            fresh = inspect_audit(conn, audit)
            marked = False
            if outcome["status"] == "ok" and fresh["replayable"] and fresh["counts"]["actionable"] == 0:
                mark_replayed(conn, report["id"])
                marked = True
                replayed.append(report["id"])
            conn.commit()
            sinks.append(
                {
                    "id": report["id"],
                    "dataset": report["dataset"],
                    "replayed": marked,
                    **outcome,
                }
            )
        after = []
        for audit in audits:
            if audit["id"] in replayed:
                continue
            after.append(inspect_audit(conn, audit))
    else:
        try:
            conn.rollback()
        except Exception:
            pass
        after = before
    actionable = sum(item["counts"]["actionable"] for item in after)
    sink_bad = any(item["status"] != "ok" for item in sinks)
    return {
        "apply": apply,
        "datasets": datasets,
        "before": before,
        "after": after,
        "sinks": sinks,
        "replayed": replayed,
        "actionable": actionable,
        "closed": actionable == 0 and not sink_bad,
        "watermark_advanced": False,
    }


def _print_report(summary: dict[str, Any]) -> None:
    label = "after" if summary["apply"] else "before"
    for item in summary[label]:
        counts = item["counts"]
        print(
            f"audit={item['id']} {item['dataset']} "
            f"actionable={counts['actionable']} present={counts['present']} "
            f"still_unmapped={counts['still_unmapped']} "
            f"outside_universe={counts['outside_universe']} "
            f"mirror_missing={counts['mirror_missing']} unparsed={counts['unparsed']} "
            f"replayable={1 if item['replayable'] else 0}"
        )
        if item["samples"]:
            print("  actionable_sample=" + ",".join(item["samples"]))
    for item in summary["sinks"]:
        print(
            f"sink audit={item['id']} {item['dataset']} "
            f"written={item['written']} skipped={item['skipped']} "
            f"status={item['status']} replayed={1 if item.get('replayed') else 0}"
        )
    print(
        f"summary apply={summary['apply']} closed={1 if summary['closed'] else 0} "
        f"actionable={summary['actionable']} replayed={len(summary['replayed'])} "
        "watermark_advanced=0"
    )
    if not summary["apply"]:
        print(
            "dry-run：未写入。确认后执行 "
            "python3 scripts/repair_a_share_audit_gaps.py "
            "--days 15 --apply --confirm REPAIR_AUDIT_CODES"
        )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="只读查看 A 股日频 PARTIAL 审计；--apply 才补已映射代码"
    )
    parser.add_argument("--days", type=int, default=15, help="最近多少天的审计，默认 15，最大 90")
    parser.add_argument("--audit-ids", default="", help="只看这些 id，逗号分隔。给了 id 就不再用 --days")
    parser.add_argument(
        "--datasets",
        default="a_daily,a_daily_basic,adj_factor",
        help="逗号分隔：a_daily,a_daily_basic,adj_factor",
    )
    parser.add_argument("--limit", type=int, default=200, help="最多处理多少条审计")
    parser.add_argument(
        "--apply",
        action="store_true",
        help="补 actionable 行。必须同时传入 --confirm REPAIR_AUDIT_CODES",
    )
    parser.add_argument("--confirm", default="", help="确认口令")
    args = parser.parse_args(argv)
    if args.apply and args.confirm != CONFIRM_TOKEN:
        print(
            "拒绝写入：需要同时传入 --apply --confirm REPAIR_AUDIT_CODES",
            file=sys.stderr,
        )
        print("不加 --apply 只会预览，不会改库。", file=sys.stderr)
        return 2
    try:
        datasets = parse_dataset_list(args.datasets)
        audit_ids = parse_audit_ids(args.audit_ids)
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    days = int(args.days)
    if not audit_ids and (days < 1 or days > MAX_LOOKBACK_DAYS):
        print(
            f"--days 必须在 1 到 {MAX_LOOKBACK_DAYS} 之间。"
            "更早的整日键差用 reconcile_a_share_daily_gap.py，不要用本脚本扫历史。",
            file=sys.stderr,
        )
        return 2
    limit = max(1, min(int(args.limit), 500))

    conn = get_connection()
    try:
        summary = repair(
            conn,
            datasets,
            days=days,
            audit_ids=audit_ids,
            limit=limit,
            apply=args.apply,
        )
    except Exception:
        try:
            conn.rollback()
        except Exception:
            pass
        raise
    finally:
        conn.close()
    _print_report(summary)
    if args.apply and not summary["closed"]:
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
