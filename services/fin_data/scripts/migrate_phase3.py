#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Phase 3：建 text/ops schema，并把 ths_flash / emo_mover_interpret 幂等迁入。

用法（在 services/fin_data 下）：
  python3 scripts/migrate_phase3.py --precheck
  python3 scripts/migrate_phase3.py --tables news_flash,opinion
  python3 scripts/migrate_phase3.py --tables all
  python3 scripts/migrate_phase3.py --verify-only
  python3 scripts/migrate_phase3.py --tables opinion --skip-backup

默认 --tables=all（建 12 张表；只迁 news_flash / opinion）。
约束：只 CREATE 新 schema/表 + INSERT 新表；禁止 DROP/ALTER 老表、禁止删老表数据。
本轮不实现任务引擎 / 巡检逻辑。
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from datetime import date, datetime, timedelta, timezone
from typing import Any, Optional

_HERE = os.path.dirname(os.path.abspath(__file__))
_FINDATA_ROOT = os.path.dirname(_HERE)
if _FINDATA_ROOT not in sys.path:
    sys.path.insert(0, _FINDATA_ROOT)

from core.db_config import (  # noqa: E402
    DB_CHARSET,
    DB_HOST,
    DB_NAME,
    DB_PASSWORD,
    DB_PORT,
    DB_USER,
)
from core.symbol_utils import SymbolError, infer_cn_market, parse_ts_code  # noqa: E402

BAK_SUFFIX = datetime.now().strftime("%Y%m%d")
PAGE_SIZE_DEFAULT = 10000
BEIJING = timezone(timedelta(hours=8))
PROGRESS_PATH = os.environ.get(
    "PHASE3_PROGRESS",
    "/tmp/fin_data_migrate_phase3.progress",
)

LOGICAL_TABLES = (
    "news_flash",
    "opinion",
    "research_report",
    "announcement",
    "onepage_cache",
    "strategy_signal",
    "jobs",
    "job_steps",
    "job_logs",
    "quality_checks",
    "quality_results",
    "quality_alerts",
)
MIGRATE_TABLES = ("news_flash", "opinion")
DEFAULT_TABLES = LOGICAL_TABLES
SOURCE_FOR_LOGICAL = {
    "news_flash": ("ths_flash",),
    "opinion": ("emo_mover_interpret",),
}

EXPECTED_TABLES = [
    ("text.news_flash", "UNIQUE(source, seq)"),
    ("text.opinion", "UNIQUE(source, ts, instrument_id)"),
    ("text.research_report", "UNIQUE(report_id)"),
    ("text.announcement", "UNIQUE(ann_id)"),
    ("text.onepage_cache", "UNIQUE(instrument_id, page_type, version)"),
    ("text.strategy_signal", "UNIQUE(strategy_id, instrument_id, signal_date)"),
    ("ops.jobs", "PK(id) + INDEX(status) + INDEX(type, status)"),
    ("ops.job_steps", "UNIQUE(job_id, step_name)"),
    ("ops.job_logs", "PK(id) + INDEX(job_id)"),
    ("ops.quality_checks", "UNIQUE(scope, name)"),
    ("ops.quality_results", "PK(id) + INDEX(check_id, run_at)"),
    ("ops.quality_alerts", "PK(id) + INDEX(result_id)"),
]

NOT_MIGRATED = {
    "text.research_report": "无对应老表，不迁",
    "text.announcement": "无对应老表，不迁",
    "text.onepage_cache": "无对应老表；LLM 正文仍走文件缓存",
    "text.strategy_signal": "无对应老表，不迁",
    "ops.*": "本轮只建表，任务引擎/巡检逻辑下一轮",
}


def log(msg: str) -> None:
    print(msg, flush=True)


def write_progress(msg: str) -> None:
    ts = datetime.now(BEIJING).strftime("%Y-%m-%d %H:%M:%S")
    line = f"[{ts}] {msg}\n"
    try:
        with open(PROGRESS_PATH, "a", encoding="utf-8") as f:
            f.write(line)
    except Exception as ex:
        log(f"  progress write fail: {ex}")
    log(msg)


def parse_tables_arg(raw: str) -> list[str]:
    items = [x.strip().lower() for x in (raw or "").split(",") if x.strip()]
    if not items or items == ["all"]:
        return list(DEFAULT_TABLES)
    unknown = [x for x in items if x not in LOGICAL_TABLES]
    if unknown:
        raise SystemExit(f"--tables 非法: {unknown}，可选: {','.join(LOGICAL_TABLES)} 或 all")
    seen: list[str] = []
    for x in items:
        if x not in seen:
            seen.append(x)
    return seen


def sources_for_tables(tables: list[str]) -> list[str]:
    out: list[str] = []
    for t in tables:
        for src in SOURCE_FOR_LOGICAL.get(t, ()):
            if src not in out:
                out.append(src)
    return out


def connect():
    import pymysql
    import pymysql.cursors

    return pymysql.connect(
        host=DB_HOST,
        port=DB_PORT,
        user=DB_USER,
        password=DB_PASSWORD,
        database=DB_NAME,
        charset=DB_CHARSET,
        cursorclass=pymysql.cursors.DictCursor,
        autocommit=False,
        connect_timeout=15,
        read_timeout=300,
        write_timeout=300,
    )


def table_exists(cur, schema: str, table: str) -> bool:
    cur.execute(
        "SELECT 1 FROM information_schema.TABLES "
        "WHERE TABLE_SCHEMA=%s AND TABLE_NAME=%s LIMIT 1",
        (schema, table),
    )
    return cur.fetchone() is not None


def count_table(cur, qualified: str) -> int:
    cur.execute(f"SELECT COUNT(*) AS c FROM {qualified}")
    return int(cur.fetchone()["c"])


def describe_columns(cur, schema: str, table: str) -> list[str]:
    cur.execute(f"DESCRIBE `{schema}_{table}`" if schema != DB_NAME else f"DESCRIBE `{table}`")
    return [r["Field"] for r in cur.fetchall()]


def as_json(val: Any) -> Optional[str]:
    if val is None:
        return None
    if isinstance(val, (dict, list)):
        return json.dumps(val, ensure_ascii=False)
    s = str(val).strip()
    if not s:
        return None
    try:
        json.loads(s)
        return s
    except Exception:
        return None


def trunc(s: Any, n: int) -> Optional[str]:
    if s is None:
        return None
    t = str(s)
    return t[:n] if len(t) > n else t


def unix_to_dt(v: Any) -> Optional[str]:
    if v is None:
        return None
    if isinstance(v, datetime):
        return v.strftime("%Y-%m-%d %H:%M:%S")
    if isinstance(v, date) and not isinstance(v, datetime):
        return f"{v.strftime('%Y-%m-%d')} 00:00:00"
    try:
        n = int(v)
    except (TypeError, ValueError):
        s = str(v).strip()
        if not s:
            return None
        if len(s) >= 19 and s[4] == "-" and s[10:11] in (" ", "T"):
            return s[:19].replace("T", " ")
        return None
    if n <= 0:
        return None
    if n > 10**12:
        n //= 1000
    return datetime.fromtimestamp(n, tz=BEIJING).strftime("%Y-%m-%d %H:%M:%S")


def _parse_or_none(ts_code: str, default_market: Optional[str] = None) -> Optional[dict]:
    try:
        return parse_ts_code(ts_code, default_market)
    except SymbolError:
        return None


def _cn_market_for_code(code: str, default_market: Optional[str] = None) -> Optional[str]:
    if default_market:
        return default_market
    digits = "".join(ch for ch in str(code) if ch.isdigit())
    if digits.startswith("92") or (digits[:1] in ("8", "4") and len(digits) >= 6):
        return "BJ"
    return infer_cn_market(digits or code)


def _lookup_iid(cache: dict[str, int], raw: Any, default_market: Optional[str] = None) -> Optional[int]:
    if raw is None:
        return None
    s = str(raw).strip()
    if not s:
        return None
    # Yahoo / 东财常见 .SS = 上交所
    if s.upper().endswith(".SS"):
        s = s[:-3] + ".SH"
    if "." not in s:
        mkt = _cn_market_for_code(s, default_market)
        p = _parse_or_none(s, mkt)
    else:
        p = _parse_or_none(s, default_market)
        if p and p["symbol"] not in cache and p["symbol"].endswith(".SH"):
            code = p["code"]
            if code.startswith("92"):
                p = _parse_or_none(code, "BJ")
    if not p:
        return None
    return cache.get(p["symbol"])


def load_symbol_ids(cur) -> dict[str, int]:
    cur.execute("SELECT id, symbol FROM `core_instruments`")
    return {r["symbol"]: int(r["id"]) for r in cur.fetchall()}


def flush_ignore(cur, conn, sql: str, payload: list) -> tuple[int, int]:
    if not payload:
        return 0, 0
    n_ph = sql.count("%s")
    if n_ph <= 0:
        raise ValueError("sql 缺少 %s 占位符")
    prefix = sql[: sql.rfind("VALUES")].rstrip()
    one = "(" + ",".join(["%s"] * n_ph) + ")"
    stmt = prefix + " VALUES " + ",".join([one] * len(payload))
    flat: list[Any] = []
    for row in payload:
        flat.extend(row)
    cur.execute(stmt, flat)
    conn.commit()
    inserted = max(0, int(cur.rowcount or 0))
    if inserted > len(payload):
        inserted = len(payload)
    skipped = max(0, len(payload) - inserted)
    return inserted, skipped


def exec_schema_sql(cur, path: str) -> list[tuple[str, str, bool, str]]:
    sql = open(path, encoding="utf-8").read()
    statements: list[str] = []
    buf: list[str] = []
    for line in sql.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("--"):
            continue
        buf.append(line)
        if stripped.endswith(";"):
            statements.append("\n".join(buf))
            buf = []
    if buf:
        statements.append("\n".join(buf))

    for stmt in statements:
        try:
            cur.execute(stmt)
            snippet = stmt.strip().split("\n", 1)[0][:80]
            log(f"  DDL ok: {snippet}")
        except Exception as ex:
            log(f"  DDL FAIL: {ex}")
            raise

    results = []
    for name, uk in EXPECTED_TABLES:
        schema, table = name.split(".", 1)
        ok = table_exists(cur, DB_NAME, f"{schema}_{table}")
        results.append((name, uk, ok, "created_or_exists" if ok else "MISSING"))
    return results


def backup_table(cur, conn, table: str) -> dict:
    out = {"table": table, "old_rows": None, "bak_table": None, "method": "skip", "ok": False}
    if not table_exists(cur, DB_NAME, table):
        out["method"] = "absent"
        out["ok"] = True
        log(f"  备份跳过（表不存在）: {table}")
        return out
    old_rows = count_table(cur, f"`{table}`")
    out["old_rows"] = old_rows
    bak = f"{table}_bak_{BAK_SUFFIX}"
    out["bak_table"] = bak
    cur.execute(f"CREATE TABLE IF NOT EXISTS `{bak}` LIKE `{table}`")
    bak_rows = count_table(cur, f"`{bak}`")
    if bak_rows >= old_rows and old_rows > 0:
        out["method"] = f"LIKE+already_filled({bak_rows})"
        out["ok"] = True
        log(f"  备份已存在: {bak} rows={bak_rows}")
        conn.commit()
        return out
    if old_rows == 0:
        out["method"] = "LIKE+empty_source"
        out["ok"] = True
        log(f"  备份空表结构: {bak} (源表 0 行)")
        conn.commit()
        return out
    t0 = time.time()
    cur.execute(f"INSERT IGNORE INTO `{bak}` SELECT * FROM `{table}`")
    conn.commit()
    bak_rows = count_table(cur, f"`{bak}`")
    out["method"] = f"CREATE TABLE LIKE + INSERT SELECT ({time.time()-t0:.1f}s, bak={bak_rows})"
    out["ok"] = bak_rows >= old_rows
    log(f"  备份 {table} {old_rows} → {bak} {bak_rows}  {out['method']}")
    return out


def print_precheck(cur) -> None:
    log("======== SHOW DATABASES ========")
    cur.execute("SHOW DATABASES")
    for r in cur.fetchall():
        log(f"  {list(r.values())[0]}")

    log("\n======== 老表 ========")
    log(f"{'表':<32} {'存在':<8} {'行数':>10}  关键列")
    for t in ("ths_flash", "emo_mover_interpret"):
        if not table_exists(cur, DB_NAME, t):
            log(f"{t:<32} {'否':<8} {'-':>10}  (不存在)")
            continue
        n = count_table(cur, f"`{t}`")
        cols = describe_columns(cur, DB_NAME, t)
        log(f"{t:<32} {'是':<8} {n:>10}  {','.join(cols)}")
        cur.execute(f"DESCRIBE `{t}`")
        for row in cur.fetchall():
            log(f"    {row['Field']:20} {row['Type']}")

    log("\n======== 新表 ========")
    for name, _uk in EXPECTED_TABLES:
        schema, table = name.split(".", 1)
        if not table_exists(cur, DB_NAME, f"{schema}_{table}"):
            log(f"{name}: ABSENT")
            continue
        n = count_table(cur, f"`{schema}_{table}`")
        log(f"{name}: {n}")


def migrate_news_flash(cur, conn, page_size: int) -> dict:
    src = "ths_flash"
    if not table_exists(cur, DB_NAME, src):
        return {"source": src, "old": 0, "new": 0, "processed": 0, "skipped": 0, "error": 0, "note": "表不存在"}
    old = count_table(cur, f"`{src}`")
    processed = inserted = skipped = error = 0
    last_id = 0
    sql = (
        "INSERT IGNORE INTO `text_news_flash` "
        "(`source`,`seq`,`title`,`summary`,`create_time`,`stocks_json`,`tags_json`) "
        "VALUES (%s,%s,%s,%s,%s,%s,%s)"
    )
    while True:
        cur.execute(
            "SELECT id, seq, title, summary, create_time, stocks_json, tags_json "
            f"FROM `{src}` WHERE id > %s ORDER BY id LIMIT %s",
            (last_id, page_size),
        )
        rows = cur.fetchall()
        if not rows:
            break
        last_id = rows[-1]["id"]
        payload = []
        for r in rows:
            processed += 1
            seq = r.get("seq")
            if seq is None:
                seq = r.get("id")
            seq_s = trunc(seq, 64)
            if not seq_s:
                error += 1
                continue
            payload.append((
                "ths_flash",
                seq_s,
                trunc(r.get("title"), 256),
                r.get("summary"),
                unix_to_dt(r.get("create_time")),
                as_json(r.get("stocks_json")),
                as_json(r.get("tags_json")),
            ))
        if payload:
            ins, sk = flush_ignore(cur, conn, sql, payload)
            inserted += ins
            skipped += sk
        write_progress(
            f"  news_flash 进度 processed={processed}/{old} inserted~={inserted} last_id={last_id}"
        )
    new_cnt = count_table(cur, "`text_news_flash`")
    log(f"  news_flash old={old} processed={processed} inserted={inserted} skipped={skipped} error={error} → new={new_cnt}")
    return {
        "source": src, "old": old, "new": new_cnt,
        "processed": processed, "inserted": inserted, "skipped": skipped, "error": error,
    }


def migrate_opinion(cur, conn, cache: dict[str, int], page_size: int) -> dict:
    src = "emo_mover_interpret"
    if not table_exists(cur, DB_NAME, src):
        return {"source": src, "old": 0, "new": 0, "processed": 0, "skipped": 0, "error": 0, "note": "表不存在"}
    old = count_table(cur, f"`{src}`")
    processed = inserted = skipped = error = 0
    last_id = 0
    t0 = time.time()
    sql = (
        "INSERT IGNORE INTO `text_opinion` "
        "(`source`,`ts`,`instrument_id`,`content`,`sentiment_score`,`mover_type`,`tags_json`) "
        "VALUES (%s,%s,%s,%s,%s,%s,%s)"
    )
    while True:
        cur.execute(
            "SELECT id, ts, symbol, content, mover_type, tags_json "
            f"FROM `{src}` WHERE id > %s ORDER BY id LIMIT %s",
            (last_id, page_size),
        )
        rows = cur.fetchall()
        if not rows:
            break
        last_id = rows[-1]["id"]
        payload = []
        for r in rows:
            processed += 1
            ts = unix_to_dt(r.get("ts"))
            iid = _lookup_iid(cache, r.get("symbol"))
            if not ts or not iid:
                error += 1
                continue
            payload.append((
                "emo_mover",
                ts,
                iid,
                r.get("content"),
                None,
                trunc(r.get("mover_type"), 32),
                as_json(r.get("tags_json")),
            ))
        if payload:
            ins, sk = flush_ignore(cur, conn, sql, payload)
            inserted += ins
            skipped += sk
        if processed % page_size == 0 or processed == old:
            write_progress(
                f"  opinion 进度 processed={processed}/{old} "
                f"inserted~={inserted} skipped={skipped} error={error} "
                f"last_id={last_id} elapsed={time.time()-t0:.1f}s"
            )
    new_cnt = count_table(cur, "`text_opinion`")
    log(
        f"  opinion old={old} processed={processed} inserted={inserted} "
        f"skipped={skipped} error={error} → new={new_cnt} "
        f"（UNIQUE(source,ts,instrument_id) 去重老表重复抓取）"
    )
    return {
        "source": src, "old": old, "new": new_cnt,
        "processed": processed, "inserted": inserted, "skipped": skipped, "error": error,
        "elapsed": round(time.time() - t0, 1),
    }


def run_migrate(cur, conn, page_size: int, tables: list[str], cache: dict[str, int]) -> dict:
    out: dict[str, Any] = {}
    if "news_flash" in tables:
        log("== 迁移 news_flash ← ths_flash ==")
        out["news_flash"] = migrate_news_flash(cur, conn, page_size)
    if "opinion" in tables:
        log("== 迁移 opinion ← emo_mover_interpret ==")
        out["opinion"] = migrate_opinion(cur, conn, cache, page_size)
    return out


def verify(cur) -> dict:
    out: dict[str, Any] = {"counts": [], "samples": {}, "new_counts": {}}
    pairs = [
        ("ths_flash", "text.news_flash"),
        ("emo_mover_interpret", "text.opinion"),
    ]
    for name, _uk in EXPECTED_TABLES:
        schema, table = name.split(".", 1)
        if not table_exists(cur, DB_NAME, f"{schema}_{table}"):
            out["new_counts"][name] = None
        else:
            out["new_counts"][name] = count_table(cur, f"`{schema}_{table}`")
    for old, new_label in pairs:
        old_n = count_table(cur, f"`{old}`") if table_exists(cur, DB_NAME, old) else None
        out["counts"].append({"old_table": old, "old_rows": old_n, "new": new_label})

    if table_exists(cur, DB_NAME, "text_news_flash"):
        cur.execute(
            "SELECT source, seq, title, create_time, stocks_json, tags_json "
            "FROM `text_news_flash` ORDER BY create_time DESC LIMIT 1"
        )
        out["samples"]["news_flash"] = cur.fetchone()

    if table_exists(cur, DB_NAME, "text_opinion"):
        cur.execute(
            "SELECT o.source, o.ts, i.symbol, o.mover_type, LEFT(o.content, 80) AS content "
            "FROM `text_opinion` o "
            "JOIN `core_instruments` i ON i.id = o.instrument_id "
            "WHERE i.symbol IN ('600127.SH','600519.SH','000001.SZ') "
            "ORDER BY o.ts DESC LIMIT 3"
        )
        rows = list(cur.fetchall())
        if not rows:
            cur.execute(
                "SELECT o.source, o.ts, i.symbol, o.mover_type, LEFT(o.content, 80) AS content "
                "FROM `text_opinion` o "
                "JOIN `core_instruments` i ON i.id = o.instrument_id "
                "ORDER BY o.ts DESC LIMIT 3"
            )
            rows = list(cur.fetchall())
        out["samples"]["opinion"] = rows
    return out


def print_verify(v: dict) -> None:
    log("\n======== 行数对比 ========")
    log(f"{'老表':<32} {'老表行数':>12}   新表")
    for row in v["counts"]:
        old = "ABSENT" if row["old_rows"] is None else str(row["old_rows"])
        log(f"{row['old_table']:<32} {old:>12}   {row['new']}")
    log("\n新表行数:")
    for k, n in v["new_counts"].items():
        log(f"  {k}: {'ABSENT' if n is None else n}")
    log("\n======== 抽查 ========")
    samp = v.get("samples") or {}
    log(f"  news_flash: {samp.get('news_flash')}")
    log(f"  opinion: {samp.get('opinion')}")


def main() -> int:
    ap = argparse.ArgumentParser(description="fin-data Phase 3 建表 + 快讯/舆情迁移（幂等）")
    ap.add_argument("--page-size", type=int, default=PAGE_SIZE_DEFAULT)
    ap.add_argument(
        "--tables",
        default="all",
        help="逗号分隔: " + ",".join(LOGICAL_TABLES) + " 或 all",
    )
    ap.add_argument("--skip-backup", action="store_true")
    ap.add_argument("--skip-schema", action="store_true")
    ap.add_argument("--skip-idempotent", action="store_true")
    ap.add_argument("--verify-only", action="store_true")
    ap.add_argument("--precheck", action="store_true")
    args = ap.parse_args()
    tables = parse_tables_arg(args.tables)

    schema_path = os.path.join(_FINDATA_ROOT, "migrations", "phase3_schema.sql")
    t0 = time.time()
    conn = connect()
    cur = conn.cursor()
    try:
        if args.precheck:
            print_precheck(cur)
            return 0
        if args.verify_only:
            print_verify(verify(cur))
            return 0

        log(f"本轮 tables={tables}")
        write_progress(f"Phase3 start tables={tables} page_size={args.page_size}")
        ddl = []
        if not args.skip_schema:
            log("== 0) 建 schema / 表（IF NOT EXISTS）==")
            ddl = exec_schema_sql(cur, schema_path)
            conn.commit()
            for name, uk, ok, note in ddl:
                log(f"  {name}: uk={uk} ok={ok} ({note})")

        backups = []
        if not args.skip_backup:
            log("== 0b) 备份本轮相关老表（已存在则跳过填充）==")
            for t in sources_for_tables(tables):
                backups.append(backup_table(cur, conn, t))

        cache: dict[str, int] = {}
        if any(t in tables for t in MIGRATE_TABLES):
            log("== 加载 instruments cache ==")
            cache = load_symbol_ids(cur)
            log(f"  instruments cache size={len(cache)}")

        log("== 迁移开始 ==")
        migrate_stats = run_migrate(cur, conn, args.page_size, tables, cache)
        counts_after = verify(cur)["new_counts"]

        idempotent = None
        if not args.skip_idempotent and "opinion" in tables:
            log("== 幂等重跑 opinion 一张 ==")
            t1 = time.time()
            before = counts_after.get("text.opinion")
            run_migrate(cur, conn, args.page_size, ["opinion"], cache)
            after = verify(cur)["new_counts"].get("text.opinion")
            idempotent = {
                "table": "opinion",
                "before": before,
                "after": after,
                "unchanged": before == after,
                "seconds": round(time.time() - t1, 1),
            }
            log(f"  行数不变: {idempotent['unchanged']}  before={before} after={after}")

        v = verify(cur)
        print_verify(v)
        log(f"\n建表清单: {[{'table': n, 'uk': uk, 'ok': ok} for n, uk, ok, _ in ddl]}")
        log(f"备份摘要: {[{k: b[k] for k in ('table','old_rows','bak_table','method','ok')} for b in backups]}")
        log(f"迁移统计: {migrate_stats}")
        log(f"幂等: {idempotent}")
        log("\n======== 未迁移 / 本轮不做 ========")
        for name, reason in NOT_MIGRATED.items():
            log(f"  {name}: {reason}")
        write_progress(f"Phase3 done elapsed={time.time()-t0:.1f}s")
        if ddl:
            return 0 if all(ok for _, _, ok, _ in ddl) else 1
        return 0
    finally:
        try:
            cur.close()
        except Exception:
            pass
        conn.close()


if __name__ == "__main__":
    sys.exit(main())
