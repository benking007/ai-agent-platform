#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""ASPD F10 公司资料 9 大类 → fundamental.f10_profile。

数据源：clients.aspd_mootdx_client.f10。
幂等键：UNIQUE(instrument_id)。查不到 instrument_id 则跳过。
每日固定池优先，其余全市场轮换；checkpoint 只记轮换池游标。
断线指数退避，次数封顶，禁止无限循环。
空 F10 / 该股不存在不重试，也不写成空行盖掉已有资料。

用法：
  python3 crawl/crawl_aspd_f10.py --dry-run --codes 600519
  python3 crawl/crawl_aspd_f10.py --limit 20 --batch-size 40
"""
from __future__ import annotations

import argparse
import logging
import os
import re
import sys
import time
from typing import Any, Callable, Optional

import _repo_root  # noqa: F401

from clients.aspd_mootdx_client import F10_CATEGORIES, MootdxError, f10, is_empty_f10_error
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
        resolve_codes_as_instruments,
        rotate_from_cursor,
        save_json,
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
        resolve_codes_as_instruments,
        rotate_from_cursor,
        save_json,
    )
from core.db import get_connection

logger = logging.getLogger("crawl.aspd_f10")

# 9 大类 → 表内 4 列（SHOW COLUMNS 实际结构）
COMPANY_CATS = ("公司概况", "最新提示", "公司大事", "业内点评", "行业分析")
HOLDER_CATS = ("股东研究", "股本结构")
MGMT_CATS = ("财务分析", "资本运作")

# 每日固定优先池（核心权重股）；可用 --priority-codes 覆盖
DEFAULT_PRIORITY_CODES = (
    "600519", "000858", "601318", "600036", "601166",
    "000001", "601398", "601288", "600276", "300750",
    "002594", "601012", "688981", "600900", "000333",
    "000651", "002475", "300059", "601888", "600809",
)

UPSERT_SQL = (
    "INSERT INTO `fundamental_f10_profile` "
    "(`instrument_id`,`company_info_json`,`main_business`,"
    "`holder_info_json`,`management_json`) "
    "VALUES (%s,%s,%s,%s,%s) "
    "ON DUPLICATE KEY UPDATE "
    "`company_info_json`=VALUES(`company_info_json`), "
    "`main_business`=VALUES(`main_business`), "
    "`holder_info_json`=VALUES(`holder_info_json`), "
    "`management_json`=VALUES(`management_json`)"
)


def _project_root() -> str:
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _state_path() -> str:
    return os.path.join(_project_root(), "data", "aspd_persist", "f10_state.json")


def _subset_sections(sections: dict[str, str], keys: tuple[str, ...]) -> Optional[dict[str, str]]:
    out = {k: sections[k] for k in keys if isinstance(sections.get(k), str) and sections[k]}
    return out or None


def extract_main_business(company_text: Optional[str], limit: int = 2000) -> Optional[str]:
    """从「公司概况」抽主营/经营范围；抽不到则取文本前缀。"""
    text = (company_text or "").strip()
    if not text:
        return None
    m = re.search(
        r"(?:主营业务|经营范围|主营)[:：\s]*([^\n☆◇]{8,800})",
        text,
    )
    if m:
        return m.group(1).strip()[:limit]
    return text[:limit]


def map_f10_sections(instrument_id: int, sections: dict[str, str]) -> Optional[tuple]:
    """9 类文本 → f10_profile 一行。缺 id 或空 sections 返回 None。"""
    if instrument_id is None or not sections:
        return None
    company = _subset_sections(sections, COMPANY_CATS)
    holder = _subset_sections(sections, HOLDER_CATS)
    mgmt = _subset_sections(sections, MGMT_CATS)
    if not company and not holder and not mgmt:
        return None
    return (
        int(instrument_id),
        as_json(company),
        extract_main_business(sections.get("公司概况")),
        as_json(holder),
        as_json(mgmt),
    )


def fetch_f10_sections(
    code: str,
    *,
    categories: Optional[list[str]] = None,
    max_retries: int = 2,
    sleeper: Callable[[float], None] = time.sleep,
) -> dict[str, str]:
    """调 aspd_mootdx_client.f10。断线指数退避，次数封顶。

    「请求分类无内容 / 该股不存在」是这只股票没有正文，不是上游宕机。
    重试会把同一条空目录再拉两遍（先睡 2 秒，再睡 4 秒）。一只空股票
    不该占掉整次日更的 1800 秒。
    """
    cats = categories or list(F10_CATEGORIES)

    def _call() -> dict[str, str]:
        return dict(f10(code, cats) or {})

    def _retryable(exc: BaseException) -> bool:
        return isinstance(exc, MootdxError) and not is_empty_f10_error(exc)

    try:
        return call_with_backoff(
            _call,
            max_retries=max_retries,
            sleeper=sleeper,
            is_retryable=_retryable,
        )
    except MootdxError as exc:
        logger.warning("f10 failed code=%s err=%s", code, exc)
        return {}


def upsert_f10(conn: Any, rows: list[tuple]) -> int:
    if not rows:
        return 0
    uniq: dict[int, tuple] = {}
    for row in rows:
        uniq[int(row[0])] = row
    payload = list(uniq.values())
    conn.executemany(UPSERT_SQL, payload)
    conn.commit()
    return len(payload)


def _normalize_code6(raw: str) -> str:
    digits = "".join(ch for ch in str(raw) if ch.isdigit())
    return digits[:6].zfill(6) if digits else ""


def split_priority(universe: list[dict], priority_codes: list[str]) -> tuple[list[dict], list[dict]]:
    """固定池优先；池内按 priority_codes 顺序，其余保持原序。"""
    pri_order = [_normalize_code6(c) for c in priority_codes if _normalize_code6(c)]
    pri_set = set(pri_order)
    by_code: dict[str, dict] = {}
    rest: list[dict] = []
    for row in universe:
        code = _normalize_code6(str(row.get("code") or ""))
        if code and code in pri_set:
            by_code[code] = row
        else:
            rest.append(row)
    priority = [by_code[c] for c in pri_order if c in by_code]
    return priority, rest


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


def run_f10(
    *,
    codes: Optional[list[str]] = None,
    listed_only: bool = True,
    limit: Optional[int] = None,
    batch_size: int = 40,
    batch_interval: float = 5.0,
    request_interval: float = 0.3,
    max_retries: int = 2,
    dry_run: bool = False,
    fetch_fn: Optional[Callable[[str], dict[str, str]]] = None,
    sleeper: Callable[[float], None] = time.sleep,
    resume: bool = True,
    priority_codes: Optional[list[str]] = None,
) -> dict[str, Any]:
    """固定池优先 + 全市场轮换。dry_run 不写库。无 instrument_id 跳过。"""
    # 全市场时先拉全集再切固定池，limit 在优先级组装后截断
    raw_universe = _load_universe(codes, listed_only, limit if codes else None)
    pri_codes = list(priority_codes) if priority_codes is not None else list(DEFAULT_PRIORITY_CODES)
    if codes:
        # CLI 指定代码时不做固定池/续跑，保持给定顺序
        universe = raw_universe
        rest_symbols: set[str] = set()
        state: dict = {}
    else:
        priority, rest = split_priority(raw_universe, pri_codes)
        state = load_json(_state_path()) if resume else {}
        if resume:
            rest = rotate_from_cursor(rest, state.get("cursor_symbol"))
        universe = priority + rest
        rest_symbols = {str(r.get("symbol") or "") for r in rest if r.get("symbol")}
        if limit is not None:
            universe = universe[: max(0, int(limit))]

    fetch = fetch_fn or (
        lambda c: fetch_f10_sections(c, max_retries=max_retries, sleeper=sleeper)
    )
    stats = {
        "date": beijing_today(),
        "universe": len(universe),
        "priority": 0 if codes else len(pri_codes),
        "fetched": 0,
        "empty": 0,
        "skipped_no_id": 0,
        "mapped": 0,
        "upserted": 0,
        "errors": 0,
        "dry_run": dry_run,
        "last_symbol": None,
        "sample": [],
    }
    if not universe:
        logger.warning("f10 universe empty")
        return stats

    last_symbol = None
    last_rest_symbol = None
    for batch_i, batch in enumerate(chunks(universe, batch_size)):
        mapped_batch: list[tuple] = []
        for inst in batch:
            code = inst.get("code") or ""
            iid = inst.get("id")
            last_symbol = inst.get("symbol")
            if last_symbol and (not rest_symbols or str(last_symbol) in rest_symbols):
                last_rest_symbol = last_symbol
            if not code:
                continue
            if iid is None:
                stats["skipped_no_id"] += 1
                continue
            try:
                sections = fetch(str(code))
            except Exception as exc:
                stats["errors"] += 1
                logger.warning("fetch failed code=%s err=%s", code, exc)
                sections = {}
            stats["fetched"] += 1
            if not sections:
                stats["empty"] += 1
            row = map_f10_sections(int(iid), sections or {})
            if row:
                mapped_batch.append(row)
                stats["mapped"] += 1
                if dry_run and len(stats["sample"]) < 5:
                    stats["sample"].append({
                        "code": code,
                        "instrument_id": iid,
                        "company_keys": list((sections or {}).keys()),
                        "has_main_business": bool(row[2]),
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
                stats["upserted"] += upsert_f10(conn, mapped_batch)
            finally:
                conn.close()
        stats["last_symbol"] = last_symbol
        if resume and not codes and last_rest_symbol:
            save_json(_state_path(), {
                "cursor_symbol": last_rest_symbol,
                "updated_at": beijing_now_iso(),
                "stats": {k: stats[k] for k in ("fetched", "upserted", "mapped", "errors")},
            })
        if batch_i < (len(universe) - 1) // max(1, batch_size) and batch_interval > 0:
            sleeper(batch_interval)

    logger.info("aspd f10 done %s", stats)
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
    ap = argparse.ArgumentParser(description="ASPD F10 入库 fundamental.f10_profile")
    ap.add_argument("--codes", help="逗号分隔代码，指定则不走全市场")
    ap.add_argument("--priority-codes", help="覆盖默认固定优先池")
    ap.add_argument("--limit", type=int, default=None)
    ap.add_argument("--batch-size", type=int, default=40, help="每批只数（F10 TCP 较慢）")
    ap.add_argument("--batch-interval", type=float, default=5.0)
    ap.add_argument("--request-interval", type=float, default=0.3)
    ap.add_argument("--max-retries", type=int, default=2, help="单股上游重试次数上限（不含首次）")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--no-resume", action="store_true")
    ap.add_argument("--include-delisted", action="store_true")
    args = ap.parse_args(argv)
    stats = run_f10(
        codes=_parse_codes(args.codes),
        listed_only=not args.include_delisted,
        limit=args.limit,
        batch_size=args.batch_size,
        batch_interval=args.batch_interval,
        request_interval=args.request_interval,
        max_retries=args.max_retries,
        dry_run=args.dry_run,
        resume=not args.no_resume,
        priority_codes=_parse_codes(args.priority_codes),
    )
    print(stats)
    return 0 if stats.get("errors", 0) == 0 or stats.get("upserted", 0) or stats.get("dry_run") else 1


if __name__ == "__main__":
    sys.exit(main())
