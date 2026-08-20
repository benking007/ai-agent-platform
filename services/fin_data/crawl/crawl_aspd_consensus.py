#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""ASPD 同花顺一致预期 → fundamental.consensus_estimate。

数据源：clients.aspd_ths_client.eps_forecast（1-3 年 EPS）。
幂等键：UNIQUE(instrument_id, forecast_year, source='ths')。
历史：若 fundamental.consensus_estimate_history 存在，先按 snapshot_date 落快照再覆盖当前值；
表不存在则跳过（P0 只保证当前值）。

用法：
  python3 crawl/crawl_aspd_consensus.py --dry-run --codes 600519
  python3 crawl/crawl_aspd_consensus.py --limit 20 --batch-size 10
"""
from __future__ import annotations

import argparse
import logging
import os
import sys
import time
from typing import Any, Callable, Optional

import _repo_root  # noqa: F401

from clients.aspd_ths_client import ThsError, eps_forecast
try:
    from crawl._aspd_persist import (  # type: ignore
        CONSENSUS_SOURCE,
        beijing_now_iso,
        beijing_today,
        build_instrument_index,
        call_with_backoff,
        chunks,
        load_a_share_instruments,
        load_json,
        lookup_instrument_id,
        resolve_codes_as_instruments,
        rotate_from_cursor,
        save_json,
        table_exists,
    )
except ImportError:  # 直跑 crawl/*.py 时 crawl 未必是包
    from _aspd_persist import (  # type: ignore
        CONSENSUS_SOURCE,
        beijing_now_iso,
        beijing_today,
        build_instrument_index,
        call_with_backoff,
        chunks,
        load_a_share_instruments,
        load_json,
        lookup_instrument_id,
        resolve_codes_as_instruments,
        rotate_from_cursor,
        save_json,
        table_exists,
    )
from core.db import get_connection
from core.db_config import DB_NAME

logger = logging.getLogger("crawl.aspd_consensus")

UPSERT_SQL = (
    "INSERT INTO `fundamental_consensus_estimate` "
    "(`instrument_id`,`forecast_year`,`source`,`eps`,`pe`,`pb`,"
    "`target_price`,`rating`,`analyst_count`) "
    "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s) "
    "ON DUPLICATE KEY UPDATE "
    "`eps`=VALUES(`eps`), `pe`=VALUES(`pe`), `pb`=VALUES(`pb`), "
    "`target_price`=VALUES(`target_price`), `rating`=VALUES(`rating`), "
    "`analyst_count`=VALUES(`analyst_count`)"
)

HISTORY_INSERT_SQL = (
    "INSERT IGNORE INTO `fundamental_consensus_estimate_history` "
    "(`instrument_id`,`forecast_year`,`source`,`eps`,`pe`,`pb`,"
    "`target_price`,`rating`,`analyst_count`,`snapshot_date`) "
    "SELECT `instrument_id`,`forecast_year`,`source`,`eps`,`pe`,`pb`,"
    "`target_price`,`rating`,`analyst_count`,%s "
    "FROM `fundamental_consensus_estimate` "
    "WHERE `instrument_id`=%s AND `forecast_year`=%s AND `source`=%s"
)


def _project_root() -> str:
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _state_path() -> str:
    return os.path.join(_project_root(), "data", "aspd_persist", "consensus_state.json")


def map_eps_records(instrument_id: int, records: list[dict], source: str = CONSENSUS_SOURCE) -> list[tuple]:
    """同花顺 records → consensus_estimate 行。pe/pb/target_price/rating 上游无则 NULL。"""
    rows: list[tuple] = []
    seen: set[int] = set()
    for rec in records or []:
        try:
            year = int(rec.get("year") or rec.get("forecast_year"))
        except (TypeError, ValueError):
            continue
        if year < 1990 or year > 2100 or year in seen:
            continue
        seen.add(year)
        eps = rec.get("eps_avg", rec.get("eps"))
        try:
            eps_f = float(eps) if eps is not None else None
        except (TypeError, ValueError):
            eps_f = None
        try:
            n_inst = rec.get("n_institutions", rec.get("analyst_count"))
            analyst_count = int(n_inst) if n_inst is not None else None
        except (TypeError, ValueError):
            analyst_count = None
        rows.append((
            int(instrument_id),
            year,
            source,
            eps_f,
            None,  # pe
            None,  # pb
            None,  # target_price
            None,  # rating
            analyst_count,
        ))
    return rows


def fetch_eps_rows(code: str, max_retries: int = 3, sleeper: Callable[[float], None] = time.sleep) -> list[dict]:
    """调 aspd_ths_client.eps_forecast，503/网络错误指数退避，次数封顶。"""

    def _call() -> list[dict]:
        return list(eps_forecast(code) or [])

    try:
        return call_with_backoff(
            _call,
            max_retries=max_retries,
            sleeper=sleeper,
            is_retryable=lambda exc: isinstance(exc, ThsError) and (
                exc.status_code is None or int(exc.status_code) >= 500 or int(exc.status_code) == 429
            ),
        )
    except ThsError as exc:
        logger.warning("eps_forecast failed code=%s err=%s status=%s", code, exc, exc.status_code)
        return []


def snapshot_history(conn: Any, rows: list[tuple], snapshot_date: str) -> int:
    """覆盖前写入 history；表不存在则跳过。"""
    if not rows:
        return 0
    try:
        if not table_exists(conn, DB_NAME, "fundamental_consensus_estimate_history"):
            logger.info("consensus_estimate_history 不存在，跳过历史快照")
            return 0
    except Exception as exc:
        logger.warning("检查 history 表失败，跳过历史: %s", exc)
        return 0
    n = 0
    for row in rows:
        instrument_id, forecast_year, source = row[0], row[1], row[2]
        try:
            conn.execute(HISTORY_INSERT_SQL, (snapshot_date, instrument_id, forecast_year, source))
            n += 1
        except Exception as exc:
            logger.warning(
                "history insert skipped inst=%s year=%s err=%s",
                instrument_id, forecast_year, exc,
            )
    return n


def upsert_consensus(conn: Any, rows: list[tuple]) -> int:
    if not rows:
        return 0
    conn.executemany(UPSERT_SQL, rows)
    conn.commit()
    return len(rows)


def _load_universe(
    codes: Optional[list[str]],
    listed_only: bool,
    limit: Optional[int],
) -> list[dict]:
    index: Optional[dict[str, Any]] = None
    db_rows: list[dict] = []
    conn = None
    try:
        conn = get_connection()
        db_rows = load_a_share_instruments(conn, listed_only=listed_only)
        index = build_instrument_index(db_rows)
    except Exception as exc:
        logger.warning("load instruments failed: %s", exc)
        db_rows = []
        index = None
    finally:
        if conn is not None:
            conn.close()

    if codes:
        universe = resolve_codes_as_instruments(codes, index)
        # CLI 指定代码时，能关联上的补全 id
        if index:
            for row in universe:
                if row.get("id") is None:
                    row["id"] = lookup_instrument_id(index, row["code"], row.get("market"))
    else:
        universe = db_rows
    if limit is not None:
        universe = universe[: max(0, int(limit))]
    return universe


def run_consensus(
    *,
    codes: Optional[list[str]] = None,
    listed_only: bool = True,
    limit: Optional[int] = None,
    batch_size: int = 800,
    batch_interval: float = 5.0,
    request_interval: float = 1.0,
    max_retries: int = 3,
    dry_run: bool = False,
    fetch_fn: Optional[Callable[[str], list[dict]]] = None,
    sleeper: Callable[[float], None] = time.sleep,
    resume: bool = True,
) -> dict[str, Any]:
    """全市场分批抓取并 upsert。dry_run 不写库。"""
    universe = _load_universe(codes, listed_only, limit)
    state = load_json(_state_path()) if resume and not codes else {}
    if resume and not codes:
        universe = rotate_from_cursor(universe, state.get("cursor_symbol"))

    fetch = fetch_fn or (lambda c: fetch_eps_rows(c, max_retries=max_retries, sleeper=sleeper))
    snapshot_date = beijing_today()
    stats = {
        "date": snapshot_date,
        "universe": len(universe),
        "fetched": 0,
        "empty": 0,
        "skipped_no_id": 0,
        "mapped": 0,
        "history": 0,
        "upserted": 0,
        "errors": 0,
        "dry_run": dry_run,
        "last_symbol": None,
        "sample": [],
    }
    if not universe:
        logger.warning("consensus universe empty")
        return stats

    last_symbol = None
    for batch_i, batch in enumerate(chunks(universe, batch_size)):
        mapped_batch: list[tuple] = []
        for inst in batch:
            code = inst.get("code") or ""
            iid = inst.get("id")
            last_symbol = inst.get("symbol")
            if not code:
                continue
            if iid is None:
                stats["skipped_no_id"] += 1
                continue
            try:
                records = fetch(str(code))
            except Exception as exc:
                stats["errors"] += 1
                logger.warning("fetch failed code=%s err=%s", code, exc)
                records = []
            stats["fetched"] += 1
            if not records:
                stats["empty"] += 1
            rows = map_eps_records(int(iid), records)
            mapped_batch.extend(rows)
            stats["mapped"] += len(rows)
            if dry_run and rows and len(stats["sample"]) < 5:
                stats["sample"].append({
                    "code": code,
                    "instrument_id": iid,
                    "years": [r[1] for r in rows],
                    "eps": [r[3] for r in rows],
                })
            if request_interval > 0:
                sleeper(request_interval)

        if dry_run:
            logger.info(
                "dry-run batch=%s mapped=%s sample=%s",
                batch_i, len(mapped_batch), stats["sample"],
            )
        else:
            conn = get_connection()
            try:
                stats["history"] += snapshot_history(conn, mapped_batch, snapshot_date)
                stats["upserted"] += upsert_consensus(conn, mapped_batch)
            finally:
                conn.close()
        stats["last_symbol"] = last_symbol
        if resume and not codes and last_symbol:
            save_json(_state_path(), {
                "cursor_symbol": last_symbol,
                "updated_at": beijing_now_iso(),
                "stats": {k: stats[k] for k in ("fetched", "upserted", "mapped", "errors")},
            })
        if batch_i < (len(universe) - 1) // max(1, batch_size) and batch_interval > 0:
            sleeper(batch_interval)

    logger.info("aspd consensus done %s", stats)
    return stats


def _parse_codes(raw: Optional[str]) -> Optional[list[str]]:
    if not raw:
        return None
    parts = [p.strip() for p in raw.replace(";", ",").split(",")]
    return [p for p in parts if p]


def main(argv: Optional[list[str]] = None) -> int:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    ap = argparse.ArgumentParser(description="ASPD 一致预期入库 fundamental.consensus_estimate")
    ap.add_argument("--codes", help="逗号分隔代码（600519 或 600519.SH），指定则不走全市场")
    ap.add_argument("--limit", type=int, default=None, help="最多处理只数")
    ap.add_argument("--batch-size", type=int, default=800, help="每批只数，建议 500-1000")
    ap.add_argument("--batch-interval", type=float, default=5.0, help="批间隔秒")
    ap.add_argument("--request-interval", type=float, default=1.0, help="个股请求间隔秒")
    ap.add_argument("--max-retries", type=int, default=3, help="单股上游重试次数上限（不含首次）")
    ap.add_argument("--dry-run", action="store_true", help="只拉取映射，不写库")
    ap.add_argument("--no-resume", action="store_true", help="忽略 checkpoint，从头扫")
    ap.add_argument("--include-delisted", action="store_true", help="包含非 L 状态")
    args = ap.parse_args(argv)
    stats = run_consensus(
        codes=_parse_codes(args.codes),
        listed_only=not args.include_delisted,
        limit=args.limit,
        batch_size=args.batch_size,
        batch_interval=args.batch_interval,
        request_interval=args.request_interval,
        max_retries=args.max_retries,
        dry_run=args.dry_run,
        resume=not args.no_resume,
    )
    print(stats)
    return 0 if stats.get("errors", 0) == 0 or stats.get("upserted", 0) or stats.get("dry_run") else 1


if __name__ == "__main__":
    sys.exit(main())
