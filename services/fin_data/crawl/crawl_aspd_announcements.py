#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""ASPD 巨潮公告 → text.announcement。

数据源：clients.aspd_cninfo_client.query_announcements。
幂等键：UNIQUE(ann_id=巨潮 announce_id / anno_id)。
instrument_id 按 core.instruments(code, market) 关联，失败置 NULL。
正文 PDF 不下载：url 存 adjunct_url。

用法：
  python3 crawl/crawl_aspd_announcements.py --dry-run --codes 600519 --max-pages 1
  python3 crawl/crawl_aspd_announcements.py --limit 20 --batch-size 400 --days 14
"""
from __future__ import annotations

import argparse
import logging
import os
import sys
import time
from datetime import datetime, timedelta
from typing import Any, Callable, Optional

import _repo_root  # noqa: F401

from clients.aspd_cninfo_client import CninfoError, query_announcements
try:
    from crawl._aspd_persist import (  # type: ignore
        beijing_now_iso,
        beijing_today,
        build_instrument_index,
        call_with_backoff,
        chunks,
        load_a_share_instruments,
        load_json,
        lookup_instrument_id,
        parse_publish_date,
        resolve_codes_as_instruments,
        rotate_from_cursor,
        save_json,
        trunc,
    )
except ImportError:
    from _aspd_persist import (  # type: ignore
        beijing_now_iso,
        beijing_today,
        build_instrument_index,
        call_with_backoff,
        chunks,
        load_a_share_instruments,
        load_json,
        lookup_instrument_id,
        parse_publish_date,
        resolve_codes_as_instruments,
        rotate_from_cursor,
        save_json,
        trunc,
    )
from core.db import get_connection

logger = logging.getLogger("crawl.aspd_announcements")

UPSERT_SQL = (
    "INSERT INTO `text`.`announcement` "
    "(`ann_id`,`title`,`publish_date`,`instrument_id`,`type`,`url`,`content_summary`) "
    "VALUES (%s,%s,%s,%s,%s,%s,%s) "
    "ON DUPLICATE KEY UPDATE "
    "`title`=VALUES(`title`), `publish_date`=VALUES(`publish_date`), "
    "`instrument_id`=COALESCE(VALUES(`instrument_id`),`instrument_id`), "
    "`type`=VALUES(`type`), `url`=VALUES(`url`), "
    "`content_summary`=COALESCE(VALUES(`content_summary`),`content_summary`)"
)


def _project_root() -> str:
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _state_path() -> str:
    return os.path.join(_project_root(), "data", "aspd_persist", "announcements_state.json")


def default_se_date(days: int = 14, today: Optional[str] = None) -> str:
    """增量窗口 YYYY-MM-DD~YYYY-MM-DD（含今天，Asia/Shanghai）。"""
    end = today or beijing_today()
    end_d = datetime.strptime(end, "%Y-%m-%d").date()
    start_d = end_d - timedelta(days=max(0, int(days)))
    return f"{start_d.isoformat()}~{end_d.isoformat()}"


def fetch_announcements(
    code: str,
    *,
    page_size: int = 50,
    max_pages: int = 2,
    se_date: str = "",
    max_retries: int = 3,
    sleeper: Callable[[float], None] = time.sleep,
) -> list[dict]:
    """复用 aspd_cninfo_client.query_announcements；503/网络指数退避，次数封顶。"""
    all_rows: list[dict] = []
    pages = max(1, min(int(max_pages), 50))
    size = max(1, min(int(page_size), 100))

    def _page(page: int) -> list[dict]:
        return list(query_announcements(
            code,
            page_size=size,
            page_num=page,
            se_date=se_date or "",
        ) or [])

    for page in range(1, pages + 1):
        try:
            rows = call_with_backoff(
                _page,
                page,
                max_retries=max_retries,
                sleeper=sleeper,
                is_retryable=lambda exc: isinstance(exc, CninfoError) and (
                    exc.status_code is None or int(exc.status_code) >= 500 or int(exc.status_code) == 429
                ),
            )
        except CninfoError as exc:
            logger.warning(
                "announcements page failed code=%s page=%s err=%s status=%s",
                code, page, exc, exc.status_code,
            )
            break
        if not rows:
            break
        all_rows.extend(rows)
        if len(rows) < size:
            break
    return all_rows


def map_announcement_record(rec: dict, instrument_id: Optional[int]) -> Optional[tuple]:
    """巨潮 record → text.announcement 行。ann_id=anno_id；url=adjunct_url。"""
    ann_id = trunc(rec.get("anno_id") or rec.get("ann_id") or rec.get("announcementId"), 64)
    if not ann_id:
        return None
    adjunct = rec.get("adjunct_url")
    if adjunct is None:
        adjunct = ""
    return (
        ann_id,
        trunc(rec.get("title"), 256),
        parse_publish_date(rec.get("date") or rec.get("publish_date")),
        int(instrument_id) if instrument_id is not None else None,
        trunc(rec.get("type"), 32),
        trunc(adjunct, 256),
        None,  # content_summary：不下载 PDF 正文
    )


def upsert_announcements(conn: Any, rows: list[tuple]) -> int:
    if not rows:
        return 0
    uniq: dict[str, tuple] = {}
    for row in rows:
        uniq[str(row[0])] = row
    payload = list(uniq.values())
    conn.executemany(UPSERT_SQL, payload)
    conn.commit()
    return len(payload)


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
        if index:
            for row in universe:
                if row.get("id") is None:
                    row["id"] = lookup_instrument_id(index, row["code"], row.get("market"))
    else:
        universe = db_rows
    if limit is not None:
        universe = universe[: max(0, int(limit))]
    return universe


def run_announcements(
    *,
    codes: Optional[list[str]] = None,
    listed_only: bool = True,
    limit: Optional[int] = None,
    batch_size: int = 400,
    batch_interval: float = 8.0,
    request_interval: float = 0.8,
    page_size: int = 50,
    max_pages: int = 2,
    days: int = 14,
    se_date: Optional[str] = None,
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

    window = se_date or default_se_date(days)
    fetch = fetch_fn or (
        lambda c: fetch_announcements(
            c,
            page_size=page_size,
            max_pages=max_pages,
            se_date=window,
            max_retries=max_retries,
            sleeper=sleeper,
        )
    )
    stats = {
        "date": beijing_today(),
        "se_date": window,
        "universe": len(universe),
        "fetched_stocks": 0,
        "announcements": 0,
        "mapped": 0,
        "unlinked": 0,
        "upserted": 0,
        "errors": 0,
        "dry_run": dry_run,
        "last_symbol": None,
        "sample": [],
    }
    if not universe:
        logger.warning("announcements universe empty")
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
            try:
                records = fetch(str(code))
            except Exception as exc:
                stats["errors"] += 1
                logger.warning("fetch failed code=%s err=%s", code, exc)
                records = []
            stats["fetched_stocks"] += 1
            stats["announcements"] += len(records or [])
            for rec in records or []:
                row = map_announcement_record(rec, iid if iid is not None else None)
                if not row:
                    continue
                if row[3] is None:
                    stats["unlinked"] += 1
                mapped_batch.append(row)
                if dry_run and len(stats["sample"]) < 5:
                    stats["sample"].append({
                        "code": code,
                        "ann_id": row[0],
                        "title": row[1],
                        "instrument_id": row[3],
                        "url": row[5],
                    })
            if request_interval > 0:
                sleeper(request_interval)

        stats["mapped"] += len(mapped_batch)
        if dry_run:
            logger.info(
                "dry-run batch=%s mapped=%s sample=%s",
                batch_i, len(mapped_batch), stats["sample"],
            )
        else:
            conn = get_connection()
            try:
                stats["upserted"] += upsert_announcements(conn, mapped_batch)
            finally:
                conn.close()
        stats["last_symbol"] = last_symbol
        if resume and not codes and last_symbol:
            save_json(_state_path(), {
                "cursor_symbol": last_symbol,
                "updated_at": beijing_now_iso(),
                "se_date": window,
                "stats": {k: stats[k] for k in ("fetched_stocks", "upserted", "mapped", "errors")},
            })
        if batch_i < (len(universe) - 1) // max(1, batch_size) and batch_interval > 0:
            sleeper(batch_interval)

    logger.info("aspd announcements done %s", stats)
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
    ap = argparse.ArgumentParser(description="ASPD 巨潮公告入库 text.announcement")
    ap.add_argument("--codes", help="逗号分隔代码，指定则不走全市场")
    ap.add_argument("--limit", type=int, default=None)
    ap.add_argument("--batch-size", type=int, default=400, help="每批只数，建议 500-1000")
    ap.add_argument("--batch-interval", type=float, default=8.0)
    ap.add_argument("--request-interval", type=float, default=0.8)
    ap.add_argument("--page-size", type=int, default=50)
    ap.add_argument("--max-pages", type=int, default=2, help="单股最多页")
    ap.add_argument("--days", type=int, default=14, help="增量窗口天数（se_date）")
    ap.add_argument("--se-date", default=None, help="覆盖窗口，YYYY-MM-DD~YYYY-MM-DD")
    ap.add_argument("--max-retries", type=int, default=3)
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--no-resume", action="store_true")
    ap.add_argument("--include-delisted", action="store_true")
    args = ap.parse_args(argv)
    stats = run_announcements(
        codes=_parse_codes(args.codes),
        listed_only=not args.include_delisted,
        limit=args.limit,
        batch_size=args.batch_size,
        batch_interval=args.batch_interval,
        request_interval=args.request_interval,
        page_size=args.page_size,
        max_pages=args.max_pages,
        days=args.days,
        se_date=args.se_date,
        max_retries=args.max_retries,
        dry_run=args.dry_run,
        resume=not args.no_resume,
    )
    print(stats)
    return 0 if stats.get("errors", 0) == 0 or stats.get("upserted", 0) or stats.get("dry_run") else 1


if __name__ == "__main__":
    sys.exit(main())
