#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""A 股市场看板预聚合：宽度/估值落表 + 15 端点 → a_share_market_snapshot。

三节点（--stage，默认 close，复用 _step_a/b/c/_step_d + build_endpoint）：
  preview  09:05  只 build 行情类（overview / news）+ LLM → ai_daily_brief_preview
           不写 15 个收盘快照 key，避免干扰定稿链
  close    16:30  现有 A–D 全量；ai_daily_brief 标题带「（收盘版）」
  evening  20:35  重跑 LLM + 刷新长周期表（步骤 B/C）→ ai_daily_brief_evening

调度：APScheduler cron_tasks（Asia/Shanghai，0=周一）工作日
  preview  source_id=a_share_market_preview   cron_expr=5 9 * * 0-4
  close    source_id=a_share_market_snapshot  cron_expr=30 16 * * 0-4
  evening  source_id=a_share_market_evening   cron_expr=35 20 * * 0-4

用法:
    python3 crawl/crawl_a_share.py
    python3 crawl/crawl_a_share.py --force
    python3 crawl/crawl_a_share.py --stage preview
    python3 crawl/crawl_a_share.py --stage evening --force
"""

from __future__ import annotations

import argparse
import json
import logging
import time
from datetime import timedelta
from typing import Any

try:  # 直跑脚本时 crawl/ 在 sys.path；作为包导入时使用 crawl._repo_root。
    import _repo_root
except ImportError:  # pragma: no cover - 仅包导入路径
    from crawl import _repo_root
del _repo_root

from core.a_share_market import (
    ENDPOINTS,
    INDEX_TS_CODES,
    VALUATION_FIRST_START,
    aggregate_basic_stats,
    aggregate_daily_breadth,
    aggregate_kline_breadth,
    build_endpoint,
    fetch_index_dailybasic_range,
    fetch_limit_counts,
    last_completed_trade_date,
    now_iso,
    now_naive,
    payload_row_hint,
    read_breadth,
    resolve_trade_date,
    snapshot_exists,
    today_bj,
    upsert_breadth,
    upsert_snapshot,
    upsert_valuation_rows,
    valuation_row_count,
    ymd_iso,
)
from core.db import get_connection

STAGES = ("preview", "close", "evening")
PREVIEW_QUOTE_EPS = ("overview", "news")
BRIEF_KEYS = {
    "preview": "ai_daily_brief_preview",
    "close": "ai_daily_brief",
    "evening": "ai_daily_brief_evening",
}
STAGE_TITLE = {
    "preview": "（盘初预览）",
    "close": "（收盘版）",
    "evening": "（盘后定稿）",
}
STAGE_NOTE = {
    "preview": "盘初版·数据截至 09:05",
    "close": None,
    "evening": None,
}

# 步骤 B 落表列：缺任一即视为未完成，close/evening 须重跑（幂等）。
STEP_B_FIELDS = (
    "breadth20",
    "new_high20",
    "new_low20",
    "new_high60",
    "new_low60",
    "new_high250",
    "new_low250",
    "pb_below1",
    "low_price3",
    "low_price5",
)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
logger = logging.getLogger("crawl_a_share")


def _step_a(trade_date: str) -> dict:
    t0 = time.time()
    data, err = aggregate_daily_breadth(trade_date)
    out = {"step": "A_daily", "ok": False, "elapsed_s": 0.0, "note": err}
    if err or not data:
        out["elapsed_s"] = round(time.time() - t0, 3)
        logger.warning("step A fail: %s", err)
        return out
    counts, notes = fetch_limit_counts(trade_date)
    fields = {
        "up_count": data.get("up_count"),
        "down_count": data.get("down_count"),
        "flat_count": data.get("flat_count"),
        "amount_total": data.get("amount_total"),
        "limit_up": counts.get("limit_up"),
        "limit_down": counts.get("limit_down"),
    }
    written = upsert_breadth(trade_date, fields)
    out.update(
        {
            "ok": True,
            "written": written,
            "sample": data.get("sample"),
            "fields": fields,
            "elapsed_s": round(time.time() - t0, 3),
            "note": "；".join(notes) if notes else None,
        }
    )
    logger.info(
        "step A ok date=%s up=%s down=%s amt=%s written=%s",
        trade_date,
        fields.get("up_count"),
        fields.get("down_count"),
        fields.get("amount_total"),
        written,
    )
    return out


def _step_b_missing(row: dict | None) -> bool:
    """True = 步骤 B 列未齐，close/evening 不能跳过。"""
    if not row:
        return True
    return any(row.get(k) is None for k in STEP_B_FIELDS)


def _run_step_b(trade_date: str, *, force: bool = False) -> dict:
    """close/evening 幂等入口：B 列已齐且非 --force 则跳过。"""
    if not force:
        row = read_breadth(trade_date)
        if not _step_b_missing(row):
            logger.info("skip step B date=%s (fields complete, use --force)", trade_date)
            return {
                "step": "B_kline",
                "ok": True,
                "skipped": True,
                "written": False,
                "trade_date": trade_date,
                "elapsed_s": 0.0,
                "note": "步骤 B 已齐，幂等跳过",
            }
    return _step_b(trade_date)


def _step_b(trade_date: str) -> dict:
    t0 = time.time()
    data, err = aggregate_kline_breadth(trade_date)
    basic, berr = aggregate_basic_stats(trade_date)
    notes: list[str] = []
    td = ymd_iso((data or {}).get("trade_date")) or ymd_iso((basic or {}).get("trade_date")) or trade_date
    fields: dict = {}
    if data:
        fields.update(
            {
                "breadth20": data.get("breadth20"),
                "new_high20": data.get("new_high20"),
                "new_low20": data.get("new_low20"),
                "new_high60": data.get("new_high60"),
                "new_low60": data.get("new_low60"),
                "new_high250": data.get("new_high250"),
                "new_low250": data.get("new_low250"),
            }
        )
        notes.extend(data.get("notes") or [])
    elif err:
        notes.append(str(err))
        logger.warning("step B kline fail: %s", err)
    if basic:
        fields.update(
            {
                "pb_below1": basic.get("pb_below1"),
                "low_price3": basic.get("low_price3"),
                "low_price5": basic.get("low_price5"),
            }
        )
    elif berr:
        notes.append(str(berr))
        logger.warning("step B basic fail: %s", berr)
    out = {"step": "B_kline", "ok": False, "elapsed_s": 0.0, "note": "；".join(notes) or None}
    if not fields:
        out["elapsed_s"] = round(time.time() - t0, 3)
        return out
    written = upsert_breadth(td, fields)
    out.update(
        {
            "ok": True,
            "written": written,
            "trade_date": td,
            "sample": (data or {}).get("sample") or (basic or {}).get("sample"),
            "breadth20": (data or {}).get("breadth20"),
            "new_high20": (data or {}).get("new_high20"),
            "new_low20": (data or {}).get("new_low20"),
            "pb_below1": (basic or {}).get("pb_below1"),
            "low_price3": (basic or {}).get("low_price3"),
            "low_price5": (basic or {}).get("low_price5"),
            "elapsed_s": round(time.time() - t0, 3),
            "note": "；".join(notes) or None,
        }
    )
    logger.info(
        "step B ok date=%s breadth20=%s pb_below1=%s low3=%s low5=%s written=%s",
        td,
        (data or {}).get("breadth20"),
        (basic or {}).get("pb_below1"),
        (basic or {}).get("low_price3"),
        (basic or {}).get("low_price5"),
        written,
    )
    return out


def _step_c(force: bool) -> dict:
    t0 = time.time()
    end = today_bj()
    total_written = 0
    per: list[dict] = []
    notes: list[str] = []
    for ts in INDEX_TS_CODES:
        n = valuation_row_count(ts)
        if n <= 0 or force:
            start = VALUATION_FIRST_START
            mode = "full3y"
        else:
            start = (end - timedelta(days=14)).strftime("%Y%m%d")
            mode = "incr10d"
        items, err = fetch_index_dailybasic_range(ts, start, end.strftime("%Y%m%d"))
        if err:
            notes.append(f"{ts}: {err}")
            per.append({"ts_code": ts, "ok": False, "mode": mode, "note": err})
            continue
        written = upsert_valuation_rows(items)
        total_written += written
        per.append({"ts_code": ts, "ok": True, "mode": mode, "rows": written, "got": len(items)})
        logger.info("step C %s mode=%s got=%s written=%s", ts, mode, len(items), written)
    return {
        "step": "C_valuation",
        "ok": total_written > 0 or not notes,
        "written": total_written,
        "per_index": per,
        "elapsed_s": round(time.time() - t0, 3),
        "note": "；".join(notes) if notes else None,
    }


def _upsert_named_snapshot(endpoint: str, payload: dict[str, Any], snap_date=None) -> bool:
    """写任意 snapshot key。preview/evening 不在收盘 ENDPOINTS，读链走 SNAPSHOT_READ_KEYS。"""
    ep = (endpoint or "").strip()
    if not ep or not isinstance(payload, dict):
        return False
    if ep in ENDPOINTS:
        return upsert_snapshot(ep, payload, snap_date)
    d = snap_date or today_bj()
    try:
        body = json.dumps(payload, ensure_ascii=False, default=str)
    except (TypeError, ValueError) as exc:
        logger.warning("named snapshot json fail endpoint=%s: %s", ep, exc)
        return False
    try:
        conn = get_connection()
    except Exception as exc:  # noqa: BLE001
        logger.warning("named snapshot connect fail endpoint=%s: %s", ep, exc)
        return False
    try:
        conn.execute(
            "INSERT INTO a_share_market_snapshot (snap_date, endpoint, payload, fetched_at) "
            "VALUES (?, ?, ?, ?) "
            "ON DUPLICATE KEY UPDATE payload=VALUES(payload), fetched_at=VALUES(fetched_at)",
            (d.isoformat(), ep, body, now_naive()),
        )
        conn.commit()
        return True
    except Exception as exc:  # noqa: BLE001
        try:
            conn.rollback()
        except Exception:  # noqa: BLE001
            pass
        logger.warning("named snapshot upsert fail endpoint=%s: %s", ep, exc)
        return False
    finally:
        try:
            conn.close()
        except Exception:  # noqa: BLE001
            pass


def _stamp_brief(data: dict[str, Any] | None, stage: str) -> dict[str, Any]:
    """给 LLM/规则日报打 stage、标题后缀、生成时间。失败降级字段原样保留。"""
    out = dict(data) if isinstance(data, dict) else {"success": False, "note": "日报为空"}
    suffix = STAGE_TITLE.get(stage) or ""
    extra = STAGE_NOTE.get(stage)
    out["stage"] = stage
    out["generated_at"] = now_iso()
    out["title"] = f"A股市场日报{suffix}"
    md = str(out.get("brief_md") or "")
    if md.startswith("#"):
        first, sep, rest = md.partition("\n")
        if suffix and suffix not in first:
            first = first + suffix
        if extra and extra not in md:
            first = first + "\n\n" + extra
        out["brief_md"] = first + (sep + rest if sep else "")
    elif extra:
        out["brief_md"] = extra
    note = out.get("note")
    if extra:
        out["note"] = f"{note}；{extra}" if note else extra
    return out


def _build_brief(stage: str) -> dict[str, Any]:
    """复用 build_endpoint('ai_daily_brief')（内部 5s LLM、失败 null+note）。"""
    data = build_endpoint("ai_daily_brief")
    return _stamp_brief(data if isinstance(data, dict) else None, stage)


def _step_d(force: bool, stage: str = "close") -> list[dict]:
    results = []
    snap_date = today_bj()
    for ep in ENDPOINTS:
        if not force and snapshot_exists(ep, snap_date):
            logger.info("skip %s snap_date=%s (exists, use --force)", ep, snap_date)
            results.append(
                {
                    "endpoint": ep,
                    "ok": True,
                    "skipped": True,
                    "rows": 0,
                    "elapsed_s": 0.0,
                    "written": False,
                }
            )
            continue
        t0 = time.time()
        data = build_endpoint(ep)
        elapsed = round(time.time() - t0, 3)
        ok = isinstance(data, dict) and data.get("success") is not False
        if ok and ep == "ai_daily_brief":
            data = _stamp_brief(data, stage)
        written = False
        if ok:
            written = upsert_snapshot(ep, data, snap_date)
        else:
            logger.warning(
                "aggregate fail endpoint=%s note=%s",
                ep,
                (data or {}).get("note") or (data or {}).get("error"),
            )
        rows = payload_row_hint(ep, data) if ok else 0
        logger.info(
            "endpoint=%s ok=%s rows=%s elapsed=%.3fs written=%s",
            ep,
            ok,
            rows,
            elapsed,
            written,
        )
        results.append(
            {
                "endpoint": ep,
                "ok": ok,
                "skipped": False,
                "rows": rows,
                "elapsed_s": elapsed,
                "written": written,
                "note": (data or {}).get("note") if isinstance(data, dict) else None,
            }
        )
    return results


def _run_preview() -> dict[str, Any]:
    """盘初轻量：只 build 行情类，写 ai_daily_brief_preview，不写收盘 15 key。"""
    built: list[dict[str, Any]] = []
    for ep in PREVIEW_QUOTE_EPS:
        t0 = time.time()
        data = build_endpoint(ep)
        elapsed = round(time.time() - t0, 3)
        ok = isinstance(data, dict) and data.get("success") is not False
        built.append(
            {
                "endpoint": ep,
                "ok": ok,
                "skipped": False,
                "rows": payload_row_hint(ep, data) if ok else 0,
                "elapsed_s": elapsed,
                "written": False,
                "note": (data or {}).get("note") if isinstance(data, dict) else None,
            }
        )
        logger.info("preview build %s ok=%s elapsed=%.3fs (not persisted)", ep, ok, elapsed)
    t0 = time.time()
    brief = _build_brief("preview")
    elapsed = round(time.time() - t0, 3)
    ok = brief.get("success") is not False
    written = _upsert_named_snapshot(BRIEF_KEYS["preview"], brief) if ok else False
    if not ok:
        logger.warning("preview brief fail note=%s", brief.get("note") or brief.get("error"))
    logger.info(
        "preview brief ok=%s written=%s key=%s elapsed=%.3fs",
        ok,
        written,
        BRIEF_KEYS["preview"],
        elapsed,
    )
    built.append(
        {
            "endpoint": BRIEF_KEYS["preview"],
            "ok": ok,
            "skipped": False,
            "rows": payload_row_hint("ai_daily_brief", brief) if ok else 0,
            "elapsed_s": elapsed,
            "written": written,
            "note": brief.get("note"),
            "stage": "preview",
        }
    )
    return {"brief": brief, "results": built}


def _run_evening(force: bool, trade_date: str) -> dict[str, Any]:
    """盘后定稿：刷新长周期表（B/C）+ 重跑 LLM，写 ai_daily_brief_evening。"""
    step_b = _run_step_b(trade_date, force=force)
    step_c = _step_c(force)
    t0 = time.time()
    brief = _build_brief("evening")
    elapsed = round(time.time() - t0, 3)
    ok = brief.get("success") is not False
    written = _upsert_named_snapshot(BRIEF_KEYS["evening"], brief) if ok else False
    if not ok:
        logger.warning("evening brief fail note=%s", brief.get("note") or brief.get("error"))
    logger.info(
        "evening brief ok=%s written=%s key=%s elapsed=%.3fs",
        ok,
        written,
        BRIEF_KEYS["evening"],
        elapsed,
    )
    return {
        "step_b": step_b,
        "step_c": step_c,
        "brief": brief,
        "results": [
            {
                "endpoint": BRIEF_KEYS["evening"],
                "ok": ok,
                "skipped": False,
                "rows": payload_row_hint("ai_daily_brief", brief) if ok else 0,
                "elapsed_s": elapsed,
                "written": written,
                "note": brief.get("note"),
                "stage": "evening",
            }
        ],
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="预聚合 A 股市场看板并落库")
    parser.add_argument("--force", action="store_true", help="忽略当日已有快照，强制重跑")
    parser.add_argument(
        "--stage",
        choices=STAGES,
        default="close",
        help="preview=盘初轻量 / close=16:30全量（默认） / evening=20:35定稿",
    )
    args = parser.parse_args()
    snap_date = today_bj().isoformat()
    logger.info(
        "start crawl_a_share stage=%s force=%s snap_date=%s at=%s",
        args.stage,
        args.force,
        snap_date,
        now_iso(),
    )
    trade_date, notes = resolve_trade_date()
    # close=当日收盘：15:00 后 last_completed=今日。resolve 只看宽度表最新行，
    # 会被午夜占位 / 上一日定稿钉在上一交易日，导致 16:30 覆盖后仍写旧 trade_date。
    if args.stage == "close":
        close_td = last_completed_trade_date()
        if close_td:
            if trade_date and close_td != trade_date:
                notes.append(f"close 用 last_completed_trade_date {close_td}（覆盖 resolve {trade_date}）")
            trade_date = close_td
    if not trade_date:
        logger.error("no trade_date: %s", notes)
        print(json.dumps({"ok": False, "stage": args.stage, "note": notes}, ensure_ascii=False))
        return 2
    logger.info("trade_date=%s notes=%s", trade_date, notes)

    if args.stage == "preview":
        preview = _run_preview()
        results = preview["results"]
        written_n = sum(1 for r in results if r.get("written"))
        ok_n = sum(1 for r in results if r.get("ok"))
        summary = {
            "snap_date": snap_date,
            "trade_date": trade_date,
            "stage": "preview",
            "force": bool(args.force),
            "ok": ok_n,
            "written": written_n,
            "results": results,
        }
        print(json.dumps(summary, ensure_ascii=False, default=str))
        logger.info(
            "done stage=preview snap_date=%s trade_date=%s ok=%s written=%s",
            snap_date,
            trade_date,
            ok_n,
            written_n,
        )
        return 0 if ok_n > 0 else 2

    if args.stage == "evening":
        evening = _run_evening(args.force, trade_date)
        results = evening["results"]
        written_n = sum(1 for r in results if r.get("written"))
        ok_n = sum(1 for r in results if r.get("ok"))
        summary = {
            "snap_date": snap_date,
            "trade_date": trade_date,
            "stage": "evening",
            "force": bool(args.force),
            "step_b": evening["step_b"],
            "step_c": evening["step_c"],
            "ok": ok_n,
            "written": written_n,
            "results": results,
        }
        print(json.dumps(summary, ensure_ascii=False, default=str))
        logger.info(
            "done stage=evening snap_date=%s trade_date=%s ok=%s written=%s val_rows=%s",
            snap_date,
            trade_date,
            ok_n,
            written_n,
            (evening["step_c"] or {}).get("written"),
        )
        return 0 if (ok_n > 0 or evening["step_b"].get("ok") or evening["step_c"].get("ok")) else 2

    step_a = _step_a(trade_date)
    step_b = _run_step_b(trade_date, force=args.force)
    step_c = _step_c(args.force)
    step_d = _step_d(args.force, "close")

    written_n = sum(1 for r in step_d if r.get("written"))
    ok_n = sum(1 for r in step_d if r.get("ok"))
    summary = {
        "snap_date": snap_date,
        "trade_date": trade_date,
        "stage": "close",
        "force": bool(args.force),
        "step_a": step_a,
        "step_b": step_b,
        "step_c": step_c,
        "ok": ok_n,
        "written": written_n,
        "results": step_d,
    }
    print(json.dumps(summary, ensure_ascii=False, default=str))
    logger.info(
        "done stage=close snap_date=%s trade_date=%s ok=%s/%s written=%s val_rows=%s",
        snap_date,
        trade_date,
        ok_n,
        len(ENDPOINTS),
        written_n,
        (step_c or {}).get("written"),
    )
    if written_n <= 0 and ok_n <= 0 and not step_a.get("ok"):
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
