#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Phase 2：把老表数据幂等迁入 fundamental/flow 新表。

用法（在 services/fin_data 下）：
  python3 scripts/migrate_phase2.py --precheck
  python3 scripts/migrate_phase2.py --tables fina_indicator,concept_topic
  python3 scripts/migrate_phase2.py --tables all
  python3 scripts/migrate_phase2.py --verify-only
  python3 scripts/migrate_phase2.py --tables popularity --skip-backup

默认 --tables=all（可迁表；text_* 若未建则跳过）。
约束：只 INSERT 新表 + 老表备份；禁止 DROP/ALTER 老表、禁止删老表数据。
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from datetime import date, datetime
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
from core.symbol_utils import (  # noqa: E402
    SymbolError,
    infer_cn_market,
    parse_ts_code,
)

BAK_SUFFIX = datetime.now().strftime("%Y%m%d")
PAGE_SIZE_DEFAULT = 5000

# 优品题材 market 整型：0=深 1=沪 7=北（920xxx 不能走 infer_cn_market，9→SH 会错）
YP_MARKET_MAP = {0: "SZ", 1: "SH", 7: "BJ"}

FINA_DEST_COLS = (
    "instrument_id",
    "end_date",
    "ann_date",
    "roe",
    "roa",
    "roe_dt",
    "roe_waa",
    "grossprofit_margin",
    "netprofit_margin",
    "ebit_of_gr",
    "npta",
    "debt_to_assets",
    "current_ratio",
    "quick_ratio",
    "debt_to_eqt",
    "inventory_turnover",
    "ar_turnover",
    "assets_turn",
    "ca_turn",
    "cashflow_ratio",
    "ocfps",
    "cfps",
    "fcff",
    "yoy_netprofit",
    "yoy_revenue",
    "netprofit_yoy",
    "or_yoy",
    "op_yoy",
    "equity_yoy",
    "basic_eps",
    "dt_eps",
    "bps",
    "q_roe",
    "cached_at",
)

# 新列 → 老列候选（按列名匹配，三地别名兜底）
FINA_ALIASES: dict[str, tuple[str, ...]] = {
    "ann_date": ("ann_date", "notice_date"),
    "roe": ("roe", "roe_avg"),
    "roa": ("roa",),
    "roe_dt": ("roe_dt",),
    "roe_waa": ("roe_waa",),
    "grossprofit_margin": ("grossprofit_margin", "gross_profit_ratio", "gross_margin"),
    "netprofit_margin": ("netprofit_margin", "net_profit_ratio"),
    "ebit_of_gr": ("ebit_of_gr",),
    "npta": ("npta",),
    "debt_to_assets": ("debt_to_assets",),
    "current_ratio": ("current_ratio",),
    "quick_ratio": ("quick_ratio",),
    "debt_to_eqt": ("debt_to_eqt",),
    "inventory_turnover": ("inventory_turnover", "inv_turn"),
    "ar_turnover": ("ar_turnover", "ar_turn"),
    "assets_turn": ("assets_turn",),
    "ca_turn": ("ca_turn",),
    "cashflow_ratio": ("cashflow_ratio",),
    "ocfps": ("ocfps", "per_netcash_operate"),
    "cfps": ("cfps",),
    "fcff": ("fcff",),
    "yoy_netprofit": ("yoy_netprofit", "holder_profit_yoy", "parent_holder_netprofit_yoy", "netprofit_yoy"),
    "yoy_revenue": ("yoy_revenue", "operate_income_yoy", "or_yoy", "tr_yoy"),
    "netprofit_yoy": ("netprofit_yoy", "holder_profit_yoy", "parent_holder_netprofit_yoy"),
    "or_yoy": ("or_yoy", "operate_income_yoy"),
    "op_yoy": ("op_yoy",),
    "equity_yoy": ("equity_yoy", "eqt_yoy"),
    "basic_eps": ("basic_eps", "eps"),
    "dt_eps": ("dt_eps", "diluted_eps"),
    "bps": ("bps",),
    "q_roe": ("q_roe",),
}

FINA_SOURCES = (
    ("mirror_a_fina_indicator", None),
    ("mirror_hk_fina_indicator", "HK"),
    ("mirror_us_fina_indicator", "US"),
)

LOGICAL_TABLES = (
    "fina_indicator",
    "concept_topic",
    "topic_stocks",
    "stock_pool",
    "dragon_tiger",
    "popularity",
    "sentiment",
    "news_flash",
    "opinion",
)
DEFAULT_TABLES = LOGICAL_TABLES
SOURCE_FOR_LOGICAL = {
    "fina_indicator": (
        "mirror_a_fina_indicator",
        "mirror_hk_fina_indicator",
        "mirror_us_fina_indicator",
    ),
    "concept_topic": ("yp_topic_daily",),
    "topic_stocks": ("yp_topic_stocks",),
    "stock_pool": ("xuangubao_pool",),
    "dragon_tiger": ("eastmoney_org_trade",),
    "popularity": ("sentiment_popular",),
    "sentiment": ("sentiment_cache",),
    "news_flash": ("ths_flash",),
    "opinion": ("emo_mover_interpret",),
}

OLD_PRECHECK = [
    "mirror_a_fina_indicator",
    "mirror_hk_fina_indicator",
    "mirror_us_fina_indicator",
    "yp_topic_daily",
    "yp_topic_stocks",
    "xuangubao_pool",
    "eastmoney_org_trade",
    "sentiment_popular",
    "sentiment_cache",
    "ths_flash",
    "emo_mover_interpret",
]

SKIP_NO_OLD_TABLE = (
    "money_flow",
    "margin",
    "hsgt_flow",
    "block_trade",
    "sector_daily",
    "institutional_holdings",
    "macro_indicator",
    "financial_statement",
    "earnings_forecast",
    "consensus_estimate",
    "f10_profile",
    "corporate_governance",
)

NOT_MIGRATED_REASON = {
    "money_flow": "无对应老表，留待增量任务 / Tushare moneyflow",
    "margin": "无对应老表，留待增量任务 / Tushare margin_detail",
    "hsgt_flow": "无对应老表，留待增量任务 / Tushare moneyflow_hsgt",
    "block_trade": "无对应老表，留待增量任务 / Tushare block_trade",
    "sector_daily": "无对应老表，留待增量任务 / Tushare sw_daily",
    "institutional_holdings": "无对应老表，留待增量任务 / 国家队共振",
    "macro_indicator": "无对应老表，留待增量任务 / Tushare 宏观",
    "financial_statement": "无对应老表，留待增量任务 / Tushare 三大表",
    "earnings_forecast": "无对应老表，留待增量任务 / Tushare forecast",
    "consensus_estimate": "无对应老表，留待增量任务 / ASPD 一致预期",
    "f10_profile": "无对应老表，留待增量任务 / ASPD F10",
    "corporate_governance": "无对应老表，留待增量任务 / Tushare+ASPD",
    "cz_strategy_*": "策略回测库，Phase2 无对应新表，不迁",
}


def log(msg: str) -> None:
    print(msg, flush=True)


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
    if "topic_stocks" in seen and "concept_topic" not in seen:
        seen.insert(0, "concept_topic")
        log("  topic_stocks 依赖 concept_topic，已自动加入 concept_topic")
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
    from core.db_connection import get_connection

    return get_connection(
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


def norm_date(v: Any) -> Optional[str]:
    if v is None:
        return None
    if isinstance(v, datetime):
        return v.strftime("%Y-%m-%d")
    if isinstance(v, date):
        return v.strftime("%Y-%m-%d")
    s = str(v).strip()
    if not s:
        return None
    compact = s.replace("-", "").replace("/", "")[:8]
    if len(compact) == 8 and compact.isdigit():
        return f"{compact[:4]}-{compact[4:6]}-{compact[6:8]}"
    return s[:10]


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


def _pick_col(row: dict, *names: str):
    lower = {str(k).lower(): k for k in row.keys()}
    for n in names:
        k = lower.get(n.lower())
        if k is not None:
            return row.get(k)
    return None


def _parse_or_none(ts_code: str, default_market: Optional[str] = None) -> Optional[dict]:
    try:
        return parse_ts_code(ts_code, default_market)
    except SymbolError:
        return None


def load_symbol_ids(cur) -> dict[str, int]:
    cur.execute("SELECT id, symbol FROM `core_instruments`")
    return {r["symbol"]: int(r["id"]) for r in cur.fetchall()}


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
    log("======== 预检：老表 ========")
    log(f"{'表':<32} {'存在':<8} {'行数':>10}  关键列")
    extras: list[str] = []
    cur.execute("SHOW TABLES LIKE %s", ("cz_strategy%",))
    rows = cur.fetchall()
    if rows:
        key = list(rows[0].keys())[0]
        extras = [r[key] for r in rows]
    for t in OLD_PRECHECK + extras:
        if not table_exists(cur, DB_NAME, t):
            log(f"{t:<32} {'否':<8} {'-':>10}  (不存在，跳过)")
            continue
        n = count_table(cur, f"`{t}`")
        cols = describe_columns(cur, DB_NAME, t)
        log(f"{t:<32} {'是':<8} {n:>10}  {','.join(cols)}")

    log("\n======== 预检：新表 ========")
    for schema, table in (
        ("fundamental", "fina_indicator"),
        ("fundamental", "financial_statement"),
        ("fundamental", "earnings_forecast"),
        ("fundamental", "consensus_estimate"),
        ("fundamental", "f10_profile"),
        ("fundamental", "corporate_governance"),
        ("flow", "concept_topic"),
        ("flow", "topic_stocks"),
        ("flow", "stock_pool"),
        ("flow", "dragon_tiger"),
        ("flow", "popularity"),
        ("flow", "sentiment"),
        ("flow", "money_flow"),
        ("flow", "margin"),
        ("flow", "hsgt_flow"),
        ("flow", "block_trade"),
        ("flow", "sector_daily"),
        ("flow", "institutional_holdings"),
        ("flow", "macro_indicator"),
        ("text", "news_flash"),
        ("text", "opinion"),
        ("core", "instruments"),
    ):
        if not table_exists(cur, DB_NAME, f"{schema}_{table}"):
            log(f"{schema}.{table}: ABSENT")
            continue
        n = count_table(cur, f"`{schema}_{table}`")
        log(f"{schema}.{table}: {n}")


def flush_ignore(cur, conn, sql: str, payload: list) -> tuple[int, int]:
    """单条多值 INSERT IGNORE，避免 executemany 对 RDS 逐行往返。"""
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


def _cn_market_for_code(code: str, default_market: Optional[str] = None) -> Optional[str]:
    """A 股裸代码：920xxx/8/4→BJ；其余走 infer。有明确 default 则用之。"""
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
    # 裸 6 位 / 无后缀：按 A 股规则推断（920xxx 必须 BJ）
    if "." not in s:
        mkt = _cn_market_for_code(s, default_market)
        p = _parse_or_none(s, mkt)
    else:
        p = _parse_or_none(s, default_market)
        # 9xxxxx.SH 若 cache 无而 .BJ 有，按北交所纠偏
        if p and p["symbol"] not in cache and p["symbol"].endswith(".SH"):
            code = p["code"]
            if code.startswith("92"):
                p = _parse_or_none(code, "BJ")
    if not p:
        return None
    return cache.get(p["symbol"])


def _topic_market(stock_code: str, market: Any) -> Optional[str]:
    try:
        m = int(market) if market is not None and str(market).strip() != "" else None
    except (TypeError, ValueError):
        m = None
    if m in YP_MARKET_MAP:
        return YP_MARKET_MAP[m]
    code = str(stock_code or "")
    if code.startswith("92") or code.startswith("8") or code.startswith("4"):
        return "BJ"
    return infer_cn_market(code)


def _row_to_fina_tuple(iid: int, row: dict) -> tuple:
    vals: list[Any] = [iid, norm_date(row.get("end_date"))]
    for col in FINA_DEST_COLS:
        if col in ("instrument_id", "end_date"):
            continue
        if col == "cached_at":
            vals.append(_pick_col(row, "cached_at"))
            continue
        aliases = FINA_ALIASES.get(col, (col,))
        vals.append(_pick_col(row, *aliases))
    return tuple(vals)


def migrate_fina_indicator(cur, conn, cache: dict[str, int], page_size: int) -> dict:
    stats: dict[str, Any] = {"sources": []}
    sql = (
        "INSERT IGNORE INTO `fundamental_fina_indicator` "
        "(`instrument_id`,`end_date`,`ann_date`,`roe`,`roa`,`roe_dt`,`roe_waa`,"
        "`grossprofit_margin`,`netprofit_margin`,`ebit_of_gr`,`npta`,"
        "`debt_to_assets`,`current_ratio`,`quick_ratio`,`debt_to_eqt`,"
        "`inventory_turnover`,`ar_turnover`,`assets_turn`,`ca_turn`,"
        "`cashflow_ratio`,`ocfps`,`cfps`,`fcff`,"
        "`yoy_netprofit`,`yoy_revenue`,`netprofit_yoy`,`or_yoy`,`op_yoy`,`equity_yoy`,"
        "`basic_eps`,`dt_eps`,`bps`,`q_roe`,`cached_at`) "
        "VALUES (" + ",".join(["%s"] * len(FINA_DEST_COLS)) + ")"
    )
    old_sum = 0
    processed = skipped = error = 0
    for src, default_mkt in FINA_SOURCES:
        if not table_exists(cur, DB_NAME, src):
            stats["sources"].append({"source": src, "old": 0, "note": "表不存在，跳过"})
            log(f"  {src}: 不存在，跳过")
            continue
        old = count_table(cur, f"`{src}`")
        old_sum += old
        sel = skipped_src = err_src = 0
        last_code, last_date = "", "00000000"
        while True:
            cur.execute(
                f"SELECT * FROM `{src}` WHERE (ts_code > %s) OR (ts_code = %s AND end_date > %s) "
                "ORDER BY ts_code, end_date LIMIT %s",
                (last_code, last_code, last_date, page_size),
            )
            rows = cur.fetchall()
            if not rows:
                break
            last_code = rows[-1]["ts_code"]
            last_date = rows[-1]["end_date"]
            payload = []
            for r in rows:
                processed += 1
                sel += 1
                raw = r.get("ts_code")
                iid = _lookup_iid(cache, raw, default_mkt)
                if not iid:
                    error += 1
                    err_src += 1
                    continue
                if not norm_date(r.get("end_date")):
                    error += 1
                    err_src += 1
                    continue
                payload.append(_row_to_fina_tuple(iid, r))
            if payload:
                _ins, sk = flush_ignore(cur, conn, sql, payload)
                skipped += sk
                skipped_src += sk
        stats["sources"].append({
            "source": src, "old": old, "processed": sel,
            "skipped": skipped_src, "error": err_src,
        })
        log(f"  {src}: old={old} processed={sel} skipped={skipped_src} error={err_src}")
    new_cnt = count_table(cur, "`fundamental_fina_indicator`")
    stats.update({
        "old_sum": old_sum, "new": new_cnt,
        "processed": processed, "skipped": skipped, "error": error,
    })
    log(f"  fina_indicator 合计 old={old_sum} → new={new_cnt} processed={processed} skipped={skipped} error={error}")
    return stats


def migrate_concept_topic(cur, conn, page_size: int) -> dict:
    src = "yp_topic_daily"
    if not table_exists(cur, DB_NAME, src):
        return {"source": src, "old": 0, "new": 0, "processed": 0, "skipped": 0, "error": 0, "note": "表不存在"}
    old = count_table(cur, f"`{src}`")
    processed = skipped = error = 0
    last_id = 0
    while True:
        cur.execute(
            "SELECT id, source_id, date, plate_code, plate_name, parent_name, drive_logic, "
            "level, cons_total, score, factors_json, tags_json "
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
            d = norm_date(r.get("date"))
            plate = (r.get("plate_code") or "").strip()
            source = (r.get("source_id") or "yp_topic").strip() or "yp_topic"
            if not d or not plate:
                error += 1
                continue
            level = r.get("level")
            payload.append((
                source, d, plate,
                trunc(r.get("plate_name"), 64),
                trunc(r.get("parent_name"), 64),
                r.get("drive_logic"),
                None if level is None else str(level),
                r.get("cons_total"),
                r.get("score"),
                as_json(r.get("factors_json")),
                as_json(r.get("tags_json")),
            ))
        if payload:
            _ins, sk = flush_ignore(
                cur, conn,
                "INSERT IGNORE INTO `flow_concept_topic` "
                "(`source`,`date`,`plate_code`,`plate_name`,`parent_name`,`drive_logic`,"
                "`level`,`cons_total`,`score`,`factors_json`,`tags_json`) "
                "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
                payload,
            )
            skipped += sk
    new_cnt = count_table(cur, "`flow_concept_topic`")
    log(f"  concept_topic old={old} processed={processed} skipped={skipped} error={error} → new={new_cnt}")
    return {"source": src, "old": old, "new": new_cnt, "processed": processed, "skipped": skipped, "error": error}


def _load_old_topic_to_new(cur) -> dict[int, int]:
    cur.execute(
        "SELECT d.id AS old_id, t.id AS new_id "
        "FROM `yp_topic_daily` d "
        "JOIN `flow_concept_topic` t "
        "ON t.source = d.source_id AND t.date = d.date AND t.plate_code = d.plate_code"
    )
    return {int(r["old_id"]): int(r["new_id"]) for r in cur.fetchall()}


def migrate_topic_stocks(cur, conn, cache: dict[str, int], page_size: int) -> dict:
    src = "yp_topic_stocks"
    if not table_exists(cur, DB_NAME, src):
        return {"source": src, "old": 0, "new": 0, "processed": 0, "skipped": 0, "error": 0, "note": "表不存在"}
    if count_table(cur, "`flow_concept_topic`") == 0:
        log("  topic_stocks: concept_topic 为空，跳过（需先迁 concept_topic）")
        return {"source": src, "old": count_table(cur, f"`{src}`"), "new": 0, "processed": 0, "skipped": 0, "error": 0, "note": "concept_topic 为空"}
    topic_map = _load_old_topic_to_new(cur)
    log(f"  topic_id 映射 old→new: {len(topic_map)}")
    old = count_table(cur, f"`{src}`")
    processed = skipped = error = 0
    last_id = 0
    while True:
        cur.execute(
            "SELECT id, topic_id, date, stock_code, market, reason "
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
            new_tid = topic_map.get(int(r["topic_id"])) if r.get("topic_id") is not None else None
            d = norm_date(r.get("date"))
            mkt = _topic_market(str(r.get("stock_code") or ""), r.get("market"))
            iid = _lookup_iid(cache, r.get("stock_code"), mkt)
            if not new_tid or not d or not iid:
                error += 1
                continue
            payload.append((new_tid, iid, d, d, trunc(r.get("reason"), 128)))
        if payload:
            _ins, sk = flush_ignore(
                cur, conn,
                "INSERT IGNORE INTO `flow_topic_stocks` "
                "(`topic_id`,`instrument_id`,`date`,`trade_date`,`reason`) "
                "VALUES (%s,%s,%s,%s,%s)",
                payload,
            )
            skipped += sk
        if processed % 25000 < page_size:
            log(f"    topic_stocks 进度 processed={processed}")
    new_cnt = count_table(cur, "`flow_topic_stocks`")
    log(f"  topic_stocks old={old} processed={processed} skipped={skipped} error={error} → new={new_cnt}")
    return {"source": src, "old": old, "new": new_cnt, "processed": processed, "skipped": skipped, "error": error}


def migrate_stock_pool(cur, conn, cache: dict[str, int], page_size: int) -> dict:
    src = "xuangubao_pool"
    if not table_exists(cur, DB_NAME, src):
        return {"source": src, "old": 0, "new": 0, "processed": 0, "skipped": 0, "error": 0, "note": "表不存在"}
    old = count_table(cur, f"`{src}`")
    processed = skipped = error = 0
    last_id = 0
    while True:
        cur.execute(
            "SELECT id, date, pool_name, symbol, surge_reason "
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
            d = norm_date(r.get("date"))
            pool = (r.get("pool_name") or "").strip()
            iid = _lookup_iid(cache, r.get("symbol"))
            if not d or not pool or not iid:
                error += 1
                continue
            payload.append(("xuangubao", d, iid, trunc(pool, 24), trunc(r.get("surge_reason"), 128)))
        if payload:
            _ins, sk = flush_ignore(
                cur, conn,
                "INSERT IGNORE INTO `flow_stock_pool` "
                "(`source`,`date`,`instrument_id`,`pool_type`,`reason`) "
                "VALUES (%s,%s,%s,%s,%s)",
                payload,
            )
            skipped += sk
    new_cnt = count_table(cur, "`flow_stock_pool`")
    log(f"  stock_pool old={old} processed={processed} skipped={skipped} error={error} → new={new_cnt}")
    return {"source": src, "old": old, "new": new_cnt, "processed": processed, "skipped": skipped, "error": error}


def _seat_type_from_org(row: dict) -> str:
    """eastmoney_org_trade 为机构买卖报表；文案含游资则标游资。"""
    text = " ".join(
        str(x) for x in (row.get("explanation"), row.get("security_name_abbr")) if x
    )
    if "游资" in text:
        return "游资"
    return "机构"


def migrate_dragon_tiger(cur, conn, cache: dict[str, int], page_size: int) -> dict:
    src = "eastmoney_org_trade"
    if not table_exists(cur, DB_NAME, src):
        return {"source": src, "old": 0, "new": 0, "processed": 0, "skipped": 0, "error": 0, "note": "表不存在"}
    old = count_table(cur, f"`{src}`")
    processed = skipped = error = 0
    last_id = 0
    while True:
        cur.execute(
            "SELECT id, date, secucode, security_code, buy_amt, sell_amt, net_buy_amt, "
            "explanation, `rank` "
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
            d = norm_date(r.get("date"))
            iid = _lookup_iid(cache, r.get("secucode")) or _lookup_iid(cache, r.get("security_code"))
            if not d or not iid:
                error += 1
                continue
            seq = r.get("rank")
            try:
                seq = int(seq) if seq is not None else 0
            except (TypeError, ValueError):
                seq = 0
            payload.append((
                iid, d, _seat_type_from_org(r), seq,
                trunc(r.get("explanation"), 64),
                r.get("buy_amt"), r.get("sell_amt"), r.get("net_buy_amt"),
            ))
        if payload:
            _ins, sk = flush_ignore(
                cur, conn,
                "INSERT IGNORE INTO `flow_dragon_tiger` "
                "(`instrument_id`,`trade_date`,`seat_type`,`seq`,`seat_name`,"
                "`buy_amt`,`sell_amt`,`net_buy`) "
                "VALUES (%s,%s,%s,%s,%s,%s,%s,%s)",
                payload,
            )
            skipped += sk
    new_cnt = count_table(cur, "`flow_dragon_tiger`")
    log(f"  dragon_tiger old={old} processed={processed} skipped={skipped} error={error} → new={new_cnt}")
    return {"source": src, "old": old, "new": new_cnt, "processed": processed, "skipped": skipped, "error": error}


def migrate_popularity(cur, conn, cache: dict[str, int], page_size: int) -> dict:
    src = "sentiment_popular"
    if not table_exists(cur, DB_NAME, src):
        return {"source": src, "old": 0, "new": 0, "processed": 0, "skipped": 0, "error": 0, "note": "表不存在"}
    old = count_table(cur, f"`{src}`")
    processed = skipped = error = 0
    last_id = 0
    while True:
        cur.execute(
            "SELECT id, date, symbol_code, `rank`, rank_diff, last_pct, circulation_value "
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
            d = norm_date(r.get("date"))
            iid = _lookup_iid(cache, r.get("symbol_code"))
            if not d or not iid:
                error += 1
                continue
            payload.append((
                iid, d, r.get("rank"), r.get("rank_diff"),
                r.get("last_pct"), r.get("circulation_value"),
            ))
        if payload:
            _ins, sk = flush_ignore(
                cur, conn,
                "INSERT IGNORE INTO `flow_popularity` "
                "(`instrument_id`,`date`,`rank`,`rank_diff`,`last_pct`,`circulation_value`) "
                "VALUES (%s,%s,%s,%s,%s,%s)",
                payload,
            )
            skipped += sk
    new_cnt = count_table(cur, "`flow_popularity`")
    log(f"  popularity old={old} processed={processed} skipped={skipped} error={error} → new={new_cnt}")
    return {"source": src, "old": old, "new": new_cnt, "processed": processed, "skipped": skipped, "error": error}


def migrate_sentiment(cur, conn, page_size: int) -> dict:
    src = "sentiment_cache"
    if not table_exists(cur, DB_NAME, src):
        return {"source": src, "old": 0, "new": 0, "processed": 0, "skipped": 0, "error": 0, "note": "表不存在"}
    old = count_table(cur, f"`{src}`")
    processed = skipped = error = 0
    last_id = 0
    while True:
        cur.execute(
            "SELECT id, date, time, composite_score, level, action, direction, "
            "factors_json, advice_json, distribution_json "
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
            d = norm_date(r.get("date"))
            tm = str(r.get("time") or "").strip()
            if not d or not tm:
                error += 1
                continue
            payload.append((
                d, trunc(tm, 16),
                r.get("composite_score"),
                trunc(r.get("level"), 16),
                trunc(r.get("action"), 16),
                trunc(r.get("direction"), 16),
                as_json(r.get("factors_json")),
                as_json(r.get("advice_json")),
                as_json(r.get("distribution_json")),
            ))
        if payload:
            _ins, sk = flush_ignore(
                cur, conn,
                "INSERT IGNORE INTO `flow_sentiment` "
                "(`date`,`time`,`composite_score`,`level`,`action`,`direction`,"
                "`factors_json`,`advice_json`,`distribution_json`) "
                "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)",
                payload,
            )
            skipped += sk
    new_cnt = count_table(cur, "`flow_sentiment`")
    log(f"  sentiment old={old} processed={processed} skipped={skipped} error={error} → new={new_cnt}")
    return {"source": src, "old": old, "new": new_cnt, "processed": processed, "skipped": skipped, "error": error}


def migrate_news_flash(cur, conn, page_size: int) -> dict:
    if not table_exists(cur, DB_NAME, "text_news_flash"):
        log("  text_news_flash 未建，跳过 ths_flash（Phase 3）")
        old = count_table(cur, "`ths_flash`") if table_exists(cur, DB_NAME, "ths_flash") else 0
        return {
            "source": "ths_flash", "old": old, "new": None,
            "processed": 0, "skipped": 0, "error": 0,
            "note": "text schema 未建，Phase 3 再做",
        }
    return {"source": "ths_flash", "note": "text schema 已存在但本轮不迁（未实现）", "processed": 0, "skipped": 0, "error": 0}


def migrate_opinion(cur, conn, page_size: int) -> dict:
    if not table_exists(cur, DB_NAME, "text_opinion"):
        log("  text_opinion 未建，跳过 emo_mover_interpret（Phase 3）")
        old = count_table(cur, "`emo_mover_interpret`") if table_exists(cur, DB_NAME, "emo_mover_interpret") else 0
        return {
            "source": "emo_mover_interpret", "old": old, "new": None,
            "processed": 0, "skipped": 0, "error": 0,
            "note": "text schema 未建，Phase 3 再做",
        }
    return {"source": "emo_mover_interpret", "note": "text schema 已存在但本轮不迁（未实现）", "processed": 0, "skipped": 0, "error": 0}


def run_migrate(cur, conn, page_size: int, tables: list[str], cache: dict[str, int]) -> dict:
    out: dict[str, Any] = {}
    if "fina_indicator" in tables:
        log("== 迁移 fina_indicator（三地合一）==")
        out["fina_indicator"] = migrate_fina_indicator(cur, conn, cache, page_size)
    if "concept_topic" in tables:
        log("== 迁移 concept_topic ==")
        out["concept_topic"] = migrate_concept_topic(cur, conn, page_size)
    if "topic_stocks" in tables:
        log("== 迁移 topic_stocks ==")
        out["topic_stocks"] = migrate_topic_stocks(cur, conn, cache, page_size)
    if "stock_pool" in tables:
        log("== 迁移 stock_pool ==")
        out["stock_pool"] = migrate_stock_pool(cur, conn, cache, page_size)
    if "dragon_tiger" in tables:
        log("== 迁移 dragon_tiger ==")
        out["dragon_tiger"] = migrate_dragon_tiger(cur, conn, cache, page_size)
    if "popularity" in tables:
        log("== 迁移 popularity ==")
        out["popularity"] = migrate_popularity(cur, conn, cache, page_size)
    if "sentiment" in tables:
        log("== 迁移 sentiment ==")
        out["sentiment"] = migrate_sentiment(cur, conn, page_size)
    if "news_flash" in tables:
        log("== 迁移 news_flash ==")
        out["news_flash"] = migrate_news_flash(cur, conn, page_size)
    if "opinion" in tables:
        log("== 迁移 opinion ==")
        out["opinion"] = migrate_opinion(cur, conn, page_size)
    return out


def verify(cur) -> dict:
    out: dict[str, Any] = {"counts": [], "samples": {}}
    pairs = [
        ("mirror_a_fina_indicator", "fundamental_fina_indicator (三地合计)"),
        ("mirror_hk_fina_indicator", "fundamental_fina_indicator (三地合计)"),
        ("mirror_us_fina_indicator", "fundamental_fina_indicator (三地合计)"),
        ("yp_topic_daily", "flow_concept_topic"),
        ("yp_topic_stocks", "flow_topic_stocks"),
        ("xuangubao_pool", "flow_stock_pool"),
        ("eastmoney_org_trade", "flow_dragon_tiger"),
        ("sentiment_popular", "flow_popularity"),
        ("sentiment_cache", "flow_sentiment"),
        ("ths_flash", "text_news_flash"),
        ("emo_mover_interpret", "text_opinion"),
    ]
    new_counts: dict[str, Any] = {}
    for schema, table in (
        ("fundamental", "fina_indicator"),
        ("flow", "concept_topic"),
        ("flow", "topic_stocks"),
        ("flow", "stock_pool"),
        ("flow", "dragon_tiger"),
        ("flow", "popularity"),
        ("flow", "sentiment"),
        ("text", "news_flash"),
        ("text", "opinion"),
    ):
        key = f"{schema}_{table}"
        if not table_exists(cur, DB_NAME, f"{schema}_{table}"):
            new_counts[key] = None
        else:
            new_counts[key] = count_table(cur, f"`{schema}_{table}`")
    for old, new_label in pairs:
        old_n = count_table(cur, f"`{old}`") if table_exists(cur, DB_NAME, old) else None
        out["counts"].append({"old_table": old, "old_rows": old_n, "new": new_label})
    out["new_counts"] = new_counts

    if table_exists(cur, DB_NAME, "fundamental_fina_indicator"):
        cur.execute(
            "SELECT i.symbol, f.end_date, f.ann_date, f.roe, f.roa, f.grossprofit_margin, f.basic_eps "
            "FROM `fundamental_fina_indicator` f "
            "JOIN `core_instruments` i ON i.id = f.instrument_id "
            "WHERE i.symbol='600519.SH' ORDER BY f.end_date DESC LIMIT 5"
        )
        out["samples"]["moutai"] = list(cur.fetchall())

    if table_exists(cur, DB_NAME, "flow_concept_topic") and table_exists(cur, DB_NAME, "flow_topic_stocks"):
        cur.execute(
            "SELECT t.date, t.plate_code, t.plate_name, COUNT(s.id) AS n "
            "FROM `flow_concept_topic` t "
            "JOIN `flow_topic_stocks` s ON s.topic_id = t.id "
            "GROUP BY t.id, t.date, t.plate_code, t.plate_name "
            "HAVING n > 0 ORDER BY t.date DESC, n DESC LIMIT 3"
        )
        out["samples"]["topics"] = list(cur.fetchall())

    if table_exists(cur, DB_NAME, "flow_popularity"):
        cur.execute(
            "SELECT i.symbol, p.date, p.`rank`, p.last_pct "
            "FROM `flow_popularity` p "
            "JOIN `core_instruments` i ON i.id = p.instrument_id "
            "ORDER BY p.date DESC, p.`rank` ASC LIMIT 3"
        )
        out["samples"]["popularity"] = list(cur.fetchall())

    if table_exists(cur, DB_NAME, "flow_sentiment"):
        cur.execute(
            "SELECT date, time, composite_score, level, action FROM `flow_sentiment` "
            "ORDER BY date DESC, time DESC LIMIT 3"
        )
        out["samples"]["sentiment"] = list(cur.fetchall())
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
    log(f"  茅台 fina_indicator: {samp.get('moutai')}")
    log(f"  题材+成分: {samp.get('topics')}")
    log(f"  人气: {samp.get('popularity')}")
    log(f"  情绪: {samp.get('sentiment')}")


def main() -> int:
    ap = argparse.ArgumentParser(description="fin-data Phase 2 迁移（幂等）")
    ap.add_argument("--page-size", type=int, default=PAGE_SIZE_DEFAULT)
    ap.add_argument(
        "--tables",
        default="all",
        help="逗号分隔: " + ",".join(LOGICAL_TABLES) + " 或 all",
    )
    ap.add_argument("--skip-backup", action="store_true")
    ap.add_argument("--skip-idempotent", action="store_true")
    ap.add_argument("--verify-only", action="store_true")
    ap.add_argument("--precheck", action="store_true")
    args = ap.parse_args()
    tables = parse_tables_arg(args.tables)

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
        backups = []
        if not args.skip_backup:
            log("== 0) 备份本轮相关老表（已存在则跳过填充）==")
            for t in sources_for_tables(tables):
                if t in ("ths_flash", "emo_mover_interpret") and not table_exists(cur, DB_NAME, "text_news_flash" if t == "ths_flash" else "text_opinion"):
                    log(f"  跳过备份 {t}（对应新表未建，本轮不迁）")
                    continue
                backups.append(backup_table(cur, conn, t))

        log("== 加载 instruments cache ==")
        cache = load_symbol_ids(cur)
        log(f"  instruments cache size={len(cache)}")

        log("== 迁移开始 ==")
        migrate_stats = run_migrate(cur, conn, args.page_size, tables, cache)

        counts_after = verify(cur)["new_counts"]
        idempotent = None
        if not args.skip_idempotent:
            rerun = [t for t in tables if t not in ("news_flash", "opinion")]
            if rerun:
                one = rerun[-1]
                log(f"== 幂等重跑一张表: {one} ==")
                t1 = time.time()
                before = dict(counts_after)
                run_migrate(cur, conn, args.page_size, [one], cache)
                after = verify(cur)["new_counts"]
                idempotent = {
                    "table": one,
                    "before": before,
                    "after": after,
                    "unchanged": before == after,
                    "seconds": round(time.time() - t1, 1),
                }
                log(f"  行数不变: {idempotent['unchanged']}")

        v = verify(cur)
        print_verify(v)
        log(f"\n备份摘要: {[{k: b[k] for k in ('table','old_rows','bak_table','method','ok')} for b in backups]}")
        log(f"迁移统计: {migrate_stats}")
        log(f"幂等: {idempotent}")
        log("\n======== 未迁移表 ========")
        for name, reason in NOT_MIGRATED_REASON.items():
            log(f"  {name}: {reason}")
        if not table_exists(cur, DB_NAME, "text_news_flash"):
            log("  text_news_flash / ths_flash: text_* 未建，Phase 3")
        if not table_exists(cur, DB_NAME, "text_opinion"):
            log("  text_opinion / emo_mover_interpret: text_* 未建，Phase 3")
        log(f"总耗时 {time.time()-t0:.1f}s")
        return 0
    finally:
        try:
            cur.close()
        except Exception:
            pass
        conn.close()


if __name__ == "__main__":
    sys.exit(main())
