#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""ASPD 东财研报列表 → text.research_report。

数据源：aspd_routes.em 的 reportapi 参数 + clients.aspd_em_client.em_get_json。
幂等键：UNIQUE(report_id=infoCode)。instrument_id 按 core.instruments(code,market) 关联，失败置 NULL。

用法：
  python3 crawl/crawl_aspd_research.py --dry-run --codes 600519 --max-pages 1
  python3 crawl/crawl_aspd_research.py --limit 20 --batch-size 500
"""
from __future__ import annotations

import argparse
import logging
import os
import sys
import time
from typing import Any, Callable, Optional

import _repo_root  # noqa: F401

from aspd_routes.em import REPORT_LIST_URL, _build_report_params
from clients.aspd_em_client import EmHttpError, em_get_json
try:
    from crawl._aspd_persist import (  # type: ignore
        as_json,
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
        as_json,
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

logger = logging.getLogger("crawl.aspd_research")

UPSERT_SQL = (
    "INSERT INTO `text`.`research_report` "
    "(`report_id`,`title`,`institution`,`author`,`rating`,"
    "`publish_date`,`instrument_id`,`pdf_path`,`summary_json`) "
    "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s) "
    "ON DUPLICATE KEY UPDATE "
    "`title`=VALUES(`title`), `institution`=VALUES(`institution`), "
    "`author`=VALUES(`author`), `rating`=VALUES(`rating`), "
    "`publish_date`=VALUES(`publish_date`), "
    "`instrument_id`=COALESCE(VALUES(`instrument_id`),`instrument_id`), "
    "`pdf_path`=COALESCE(VALUES(`pdf_path`),`pdf_path`), "
    "`summary_json`=VALUES(`summary_json`)"
)


def _project_root() -> str:
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _state_path() -> str:
    return os.path.join(_project_root(), "data", "aspd_persist", "research_state.json")


def fetch_research_reports(
    code: str,
    max_pages: int = 2,
    max_retries: int = 3,
    sleeper: Callable[[float], None] = time.sleep,
) -> list[dict]:
    """复用 aspd_em_client.em_get_json + aspd_routes.em 的 query 拼装。"""
    all_rows: list[dict] = []
    pages = max(1, min(int(max_pages), 20))
    referer = "https://data.eastmoney.com/"

    def _page(page: int) -> dict:
        return em_get_json(
            REPORT_LIST_URL,
            params=_build_report_params(code, page),
            headers={"Referer": referer},
            timeout=30,
        )

    for page in range(1, pages + 1):
        try:
            data = call_with_backoff(
                _page,
                page,
                max_retries=max_retries,
                sleeper=sleeper,
                is_retryable=lambda exc: isinstance(exc, EmHttpError) and (
                    exc.status_code is None or int(exc.status_code) >= 500 or int(exc.status_code) == 429
                ),
            )
        except EmHttpError as exc:
            logger.warning(
                "research page failed code=%s page=%s err=%s status=%s",
                code, page, exc, exc.status_code,
            )
            break
        rows = data.get("data") or []
        if not rows:
            break
        all_rows.extend(rows)
        total_pages = data.get("TotalPage") or 1
        try:
            if page >= int(total_pages):
                break
        except (TypeError, ValueError):
            break
    return all_rows


def map_research_record(rec: dict, instrument_id: Optional[int]) -> Optional[tuple]:
    """东财研报 dict → text.research_report 行。report_id=infoCode。"""
    report_id = trunc(rec.get("infoCode") or rec.get("report_id"), 64)
    if not report_id:
        return None
    author = rec.get("researcher") or rec.get("author") or rec.get("researcherName")
    summary = {
        "indvInduName": rec.get("indvInduName"),
        "industryName": rec.get("industryName") or rec.get("indvInduName"),
        "predictThisYearEps": rec.get("predictThisYearEps"),
        "predictNextYearEps": rec.get("predictNextYearEps"),
        "predictNextTwoYearEps": rec.get("predictNextTwoYearEps"),
        "orgCode": rec.get("orgCode"),
        "emRatingName": rec.get("emRatingName"),
    }
    summary = {k: v for k, v in summary.items() if v not in (None, "")}
    return (
        report_id,
        trunc(rec.get("title"), 256),
        trunc(rec.get("orgSName") or rec.get("institution"), 64),
        trunc(author, 64),
        trunc(rec.get("emRatingName") or rec.get("rating"), 16),
        parse_publish_date(rec.get("publishDate") or rec.get("publish_date")),
        int(instrument_id) if instrument_id is not None else None,
        None,  # pdf_path：P0 不下载 PDF
        as_json(summary) if summary else None,
    )


def upsert_research(conn: Any, rows: list[tuple]) -> int:
    if not rows:
        return 0
    # 同一批内按 report_id 去重，后写覆盖前写（同研报多标的时保留最后一只关联）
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


def run_research(
    *,
    codes: Optional[list[str]] = None,
    listed_only: bool = True,
    limit: Optional[int] = None,
    batch_size: int = 800,
    batch_interval: float = 8.0,
    max_pages: int = 2,
    max_retries: int = 3,
    dry_run: bool = False,
    fetch_fn: Optional[Callable[[str], list[dict]]] = None,
    sleeper: Callable[[float], None] = time.sleep,
    resume: bool = True,
) -> dict[str, Any]:
    universe = _load_universe(codes, listed_only, limit)
    state = load_json(_state_path()) if resume and not codes else {}
    if resume and not codes:
        universe = rotate_from_cursor(universe, state.get("cursor_symbol"))

    fetch = fetch_fn or (
        lambda c: fetch_research_reports(c, max_pages=max_pages, max_retries=max_retries, sleeper=sleeper)
    )
    stats = {
        "date": beijing_today(),
        "universe": len(universe),
        "fetched_stocks": 0,
        "reports": 0,
        "mapped": 0,
        "unlinked": 0,
        "upserted": 0,
        "errors": 0,
        "dry_run": dry_run,
        "last_symbol": None,
        "sample": [],
    }
    if not universe:
        logger.warning("research universe empty")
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
            stats["reports"] += len(records or [])
            for rec in records or []:
                row = map_research_record(rec, iid if iid is not None else None)
                if not row:
                    continue
                if row[6] is None:
                    stats["unlinked"] += 1
                mapped_batch.append(row)
                if dry_run and len(stats["sample"]) < 5:
                    stats["sample"].append({
                        "code": code,
                        "report_id": row[0],
                        "title": row[1],
                        "instrument_id": row[6],
                    })
        stats["mapped"] += len(mapped_batch)
        if dry_run:
            logger.info(
                "dry-run batch=%s mapped=%s sample=%s",
                batch_i, len(mapped_batch), stats["sample"],
            )
        else:
            conn = get_connection()
            try:
                stats["upserted"] += upsert_research(conn, mapped_batch)
            finally:
                conn.close()
        stats["last_symbol"] = last_symbol
        if resume and not codes and last_symbol:
            save_json(_state_path(), {
                "cursor_symbol": last_symbol,
                "updated_at": beijing_now_iso(),
                "stats": {k: stats[k] for k in ("fetched_stocks", "upserted", "mapped", "errors")},
            })
        if batch_i < (len(universe) - 1) // max(1, batch_size) and batch_interval > 0:
            sleeper(batch_interval)

    logger.info("aspd research done %s", stats)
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
    ap = argparse.ArgumentParser(description="ASPD 研报列表入库 text.research_report")
    ap.add_argument("--codes", help="逗号分隔代码，指定则不走全市场")
    ap.add_argument("--limit", type=int, default=None)
    ap.add_argument("--batch-size", type=int, default=800, help="每批只数，建议 500-1000")
    ap.add_argument("--batch-interval", type=float, default=8.0)
    ap.add_argument("--max-pages", type=int, default=2, help="单股最多页（100 篇/页）")
    ap.add_argument("--max-retries", type=int, default=3)
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--no-resume", action="store_true")
    ap.add_argument("--include-delisted", action="store_true")
    args = ap.parse_args(argv)
    stats = run_research(
        codes=_parse_codes(args.codes),
        listed_only=not args.include_delisted,
        limit=args.limit,
        batch_size=args.batch_size,
        batch_interval=args.batch_interval,
        max_pages=args.max_pages,
        max_retries=args.max_retries,
        dry_run=args.dry_run,
        resume=not args.no_resume,
    )
    print(stats)
    return 0 if stats.get("errors", 0) == 0 or stats.get("upserted", 0) or stats.get("dry_run") else 1


if __name__ == "__main__":
    sys.exit(main())
