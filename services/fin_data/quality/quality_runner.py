#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""五维巡检执行器：coverage / freshness / completeness / consistency / interruption。"""

from __future__ import annotations

import logging
import os
import sys
from datetime import date, datetime, timedelta
from typing import Any, Optional

from core.db_connection import get_connection
from core.symbol_utils import (
    VALID_SUFFIXES,
    a_share_listed_equity_sql,
    listed_equity_sql,
    parse_symbol,
    SymbolError,
)
from quality.a_share_gates import (
    assess_a_share_mirror_only,
    assess_daily_basic_columns,
)
from quality.quality_store import (
    ALERT_STATUS_SKIPPED_NO_CHANNEL,
    count_pending_alerts,
    expire_stale_pending_alerts,
    has_alert_today,
    insert_alert,
    insert_result,
    latest_results_by_type,
    list_checks,
    mark_alert_failure,
    mark_alert_sent,
    relabel_pending_no_channel,
    seed_default_checks,
)

# 质量告警只在插入当次投递，不扫描历史 pending。默认 24 小时前的 pending
# 在每日巡检开头标成 expired（不发信、不删行、sent_at 保持 NULL）。
# 设为 0 可关闭这次状态更新。
QUALITY_ALERT_MAX_AGE_HOURS_ENV = "FIN_DATA_QUALITY_ALERT_MAX_AGE_HOURS"
DEFAULT_QUALITY_ALERT_MAX_AGE_HOURS = 24

logger = logging.getLogger("fin-data.quality")

CN_MARKETS = ("SH", "SZ", "BJ")
# 只校验后缀；美股优先股/双组股票（ABR^D.US / AGM.A.US）视为合法。
# 申万行业指数 801xxx.SI 在 core_instruments 里是合法指数，不能算 invalid_symbol。
SYMBOL_RE = r"\.(SH|SZ|BJ|HK|US|SI)$"


def _to_ymd(raw: Any) -> str:
    if raw is None:
        raise ValueError("日期为空")
    if isinstance(raw, datetime):
        return raw.strftime("%Y-%m-%d")
    if isinstance(raw, date):
        return raw.isoformat()
    s = str(raw).strip()
    if len(s) == 10 and s[4] == "-":
        return s[:10]
    s2 = s.replace("-", "")
    if len(s2) == 8 and s2.isdigit():
        return f"{s2[:4]}-{s2[4:6]}-{s2[6:8]}"
    raise ValueError(f"无法解析日期: {raw!r}")


def _row_value(row: Any, key: str) -> Any:
    """DictCursor 和 sqlite3.Row 都能取列。Row 没有 .get。"""
    if not row:
        return None
    try:
        return row[key]
    except (KeyError, IndexError):
        return None


def _num(val: Any, default: float) -> float:
    try:
        return float(val)
    except (TypeError, ValueError):
        return default


def _rule(check: dict) -> dict:
    r = check.get("rule") or {}
    return r if isinstance(r, dict) else {}


def score_coverage(coverage_pct: float, threshold: float) -> tuple[str, float]:
    score = round(max(0.0, min(100.0, coverage_pct)), 4)
    if coverage_pct >= threshold:
        return "pass", score
    if coverage_pct >= max(0.0, threshold - 5):
        return "warn", score
    return "fail", score


def score_freshness(lag_days: int, threshold: float) -> tuple[str, float]:
    lag = max(0, int(lag_days))
    score = 100.0 if lag <= 0 else round(max(0.0, 100.0 - lag * 15.0), 2)
    if lag <= threshold:
        return "pass", score
    if lag <= threshold + 2:
        return "warn", score
    return "fail", score


def score_completeness(missing_pct: float, threshold: float) -> tuple[str, float]:
    score = round(max(0.0, 100.0 - missing_pct), 4)
    if missing_pct <= threshold:
        return "pass", score
    if missing_pct <= threshold * 2:
        return "warn", score
    return "fail", score


def score_consistency(invalid: int, listed_no_kline: int, orphans: int) -> tuple[str, float]:
    total_bad = max(0, invalid) + max(0, orphans)
    # listed_without_kline 已由 coverage 覆盖，这里只作一致性附属；孤儿/非法格式更严重
    score = round(max(0.0, 100.0 - invalid * 5.0 - orphans * 5.0 - min(listed_no_kline, 20) * 0.5), 2)
    if total_bad == 0 and listed_no_kline == 0:
        return "pass", 100.0
    if total_bad == 0:
        return "warn", score
    return "fail", score


def score_interruption(stale_count: int) -> tuple[str, float]:
    if stale_count <= 0:
        return "pass", 100.0
    score = round(max(0.0, 100.0 - stale_count * 25.0), 2)
    return "fail", score


def _list_trade_dates(n: int, market: str = "SH") -> list[str]:
    today = date.today().isoformat()
    start = (date.today() - timedelta(days=max(30, n * 4))).isoformat()
    conn = get_connection()
    try:
        cur = conn.cursor()
        cur.execute(
            "SELECT trade_date FROM `core_trade_calendar` "
            "WHERE market = %s AND is_trade_day = 1 "
            "AND trade_date BETWEEN %s AND %s ORDER BY trade_date ASC",
            (market, start, today),
        )
        rows = cur.fetchall()
        if rows:
            dates = [_to_ymd(r["trade_date"]) for r in rows]
            return dates[-n:] if dates else []
        cur.execute(
            "SELECT cal_date FROM tushare_trade_cal "
            "WHERE is_open = 1 AND cal_date BETWEEN %s AND %s "
            "ORDER BY cal_date ASC",
            (start, today),
        )
        seen: set[str] = set()
        out: list[str] = []
        for r in cur.fetchall():
            d = _to_ymd(r["cal_date"])
            if d not in seen:
                seen.add(d)
                out.append(d)
        return out[-n:] if out else []
    finally:
        conn.close()


def _latest_trade_day(market: str = "SH") -> Optional[str]:
    dates = _list_trade_dates(1, market=market)
    return dates[-1] if dates else None


def _check_coverage(check: dict) -> dict[str, Any]:
    rule = _rule(check)
    window_n = int(rule.get("window_days") or 10)
    window_n = max(3, min(window_n, 20))
    listed_status = str(rule.get("listed_status") or "L")
    exclude_index = bool(rule.get("exclude_index", True))
    window = _list_trade_dates(window_n)
    threshold = _num(check.get("threshold"), 95.0)
    universe = listed_equity_sql(exclude_index=exclude_index)

    conn = get_connection()
    try:
        cur = conn.cursor()
        cur.execute(
            "SELECT COUNT(*) AS c FROM `core_instruments` "
            f"WHERE list_status = %s AND market IN ({','.join(['%s'] * len(CN_MARKETS))}) "
            f"AND {universe}",
            (listed_status, *CN_MARKETS),
        )
        listed = int(cur.fetchone()["c"] or 0)
        cur.execute(
            "SELECT COUNT(DISTINCT k.instrument_id) AS c "
            "FROM `market_daily_kline` k "
            "JOIN `core_instruments` i ON i.id = k.instrument_id "
            f"WHERE i.list_status = %s AND i.market IN ({','.join(['%s'] * len(CN_MARKETS))}) "
            f"AND {universe}",
            (listed_status, *CN_MARKETS),
        )
        covered = int(cur.fetchone()["c"] or 0)
        cur.execute(
            "SELECT i.symbol FROM `core_instruments` i "
            "LEFT JOIN `market_daily_kline` k ON k.instrument_id = i.id "
            f"WHERE i.list_status = %s AND i.market IN ({','.join(['%s'] * len(CN_MARKETS))}) "
            f"AND {universe} "
            "AND k.id IS NULL ORDER BY i.symbol LIMIT 30",
            (listed_status, *CN_MARKETS),
        )
        missing_sample = [r["symbol"] for r in cur.fetchall() if r.get("symbol")]

        gap_candidates: list[dict[str, Any]] = []
        if window:
            placeholders = ",".join(["%s"] * len(window))
            cur.execute(
                "SELECT k.instrument_id, i.symbol, "
                "GROUP_CONCAT(DATE_FORMAT(k.trade_date, '%%Y-%%m-%%d') ORDER BY k.trade_date) AS dates "
                "FROM `market_daily_kline` k "
                "JOIN `core_instruments` i ON i.id = k.instrument_id "
                f"WHERE k.trade_date IN ({placeholders}) "
                f"AND i.list_status = %s AND i.market IN ({','.join(['%s'] * len(CN_MARKETS))}) "
                f"AND {universe} "
                "GROUP BY k.instrument_id, i.symbol",
                (*window, listed_status, *CN_MARKETS),
            )
            expected = set(window)
            for r in cur.fetchall():
                have = set()
                raw_dates = r.get("dates") or ""
                for part in str(raw_dates).split(","):
                    p = part.strip()
                    if p:
                        have.add(p)
                missing = sorted(expected - have)
                if not missing:
                    continue
                hole = any(
                    any(h > m for h in have) for m in missing
                )
                tail = (not hole) and missing[-1] == window[-1]
                gap_candidates.append({
                    "instrument_id": int(r["instrument_id"]),
                    "symbol": r["symbol"],
                    "missing": missing,
                    "hole": hole,
                    "tail": tail,
                })
    finally:
        conn.close()

    coverage_pct = (100.0 * covered / listed) if listed else 100.0
    result, score = score_coverage(coverage_pct, threshold)
    # 窗口内「中间空洞」视为数据缺口，至少 warn，便于自动补全
    holes = [g for g in gap_candidates if g.get("hole")]
    tails = [g for g in gap_candidates if g.get("tail") and not g.get("hole")]
    if result == "pass" and holes:
        result = "warn"
        score = min(score, 94.0)

    details = {
        "listed": listed,
        "covered": covered,
        "coverage_pct": round(coverage_pct, 4),
        "missing_count": max(0, listed - covered),
        "missing_sample": missing_sample,
        "window": window,
        "gap_holes": len(holes),
        "gap_tails": len(tails),
        "gap_sample": (holes + tails)[:8],
    }
    return {
        "result": result,
        "score": score,
        "details": details,
        "gaps": holes + tails,
    }


def _check_freshness(check: dict) -> dict[str, Any]:
    threshold = _num(check.get("threshold"), 3.0)
    latest_cal = _latest_trade_day("SH")
    equity = a_share_listed_equity_sql("i")
    conn = get_connection()
    try:
        cur = conn.cursor()
        # 整表 MAX 会被港股、美股或 ETF 抬高。这里只认沪深京个股。
        cur.execute(
            "SELECT MAX(k.trade_date) AS d FROM `market_daily_kline` k "
            "JOIN `core_instruments` i ON i.id = k.instrument_id "
            f"WHERE {equity}"
        )
        row = cur.fetchone()
        raw_max = _row_value(row, "d")
        max_td = _to_ymd(raw_max) if raw_max else None
    finally:
        conn.close()

    lag = 0
    if latest_cal and max_td:
        window = _list_trade_dates(40)
        if max_td in window and latest_cal in window:
            lag = max(0, window.index(latest_cal) - window.index(max_td))
        else:
            try:
                d1 = datetime.strptime(max_td, "%Y-%m-%d").date()
                d2 = datetime.strptime(latest_cal, "%Y-%m-%d").date()
                lag = max(0, (d2 - d1).days)
            except ValueError:
                lag = 0
    elif latest_cal and not max_td:
        lag = int(threshold) + 1

    result, score = score_freshness(lag, threshold)
    details = {
        "max_trade_date": max_td,
        "latest_trade_day": latest_cal,
        "lag_days": lag,
        "threshold_days": threshold,
        "universe": "a_share_listed_equity",
    }
    gaps: list[dict[str, Any]] = []
    if result in ("fail", "warn") and max_td and latest_cal and max_td < latest_cal:
        gaps.append({
            "symbol": None,
            "missing": [max_td, latest_cal],
            "start_date": max_td,
            "end_date": latest_cal,
            "market_wide": True,
        })
    return {"result": result, "score": score, "details": details, "gaps": gaps}


def _check_completeness(check: dict) -> dict[str, Any]:
    rule = _rule(check)
    lookback = int(rule.get("lookback_days") or 5)
    lookback = max(1, min(lookback, 15))
    fields = rule.get("fields") or ["close", "vol"]
    threshold = _num(check.get("threshold"), 5.0)
    equity = a_share_listed_equity_sql("i")
    calendar_window = _list_trade_dates(lookback)
    conn = get_connection()
    try:
        cur = conn.cursor()
        if calendar_window:
            recent = list(calendar_window)
        else:
            cur.execute(
                "SELECT DISTINCT k.trade_date AS trade_date FROM `market_daily_kline` k "
                "JOIN `core_instruments` i ON i.id = k.instrument_id "
                f"WHERE {equity} "
                "ORDER BY k.trade_date DESC LIMIT %s",
                (lookback,),
            )
            recent = [_to_ymd(r["trade_date"]) for r in cur.fetchall()]
        start = recent[0] if calendar_window else (
            recent[-1] if recent else (date.today() - timedelta(days=lookback * 2)).isoformat()
        )
        cur.execute(
            "SELECT COUNT(*) AS total, "
            "SUM(CASE WHEN k.`close` IS NULL OR k.`close` = 0 THEN 1 ELSE 0 END) AS bad_close, "
            "SUM(CASE WHEN k.vol IS NULL OR k.vol = 0 THEN 1 ELSE 0 END) AS bad_vol "
            "FROM `market_daily_kline` k "
            "JOIN `core_instruments` i ON i.id = k.instrument_id "
            f"WHERE k.trade_date >= %s AND {equity}",
            (start,),
        )
        row = cur.fetchone()
        total = int(_row_value(row, "total") or 0)
        bad_close = int(_row_value(row, "bad_close") or 0)
        bad_vol = int(_row_value(row, "bad_vol") or 0)
    finally:
        conn.close()

    # 以 close 为主指标；vol=0 可能是停牌，计入但不单独决定 fail
    primary = bad_close if "close" in fields else bad_vol
    missing_pct = (100.0 * primary / total) if total else 0.0
    result, score = score_completeness(missing_pct, threshold)
    details = {
        "rows": total,
        "lookback_start": start,
        "lookback_dates": recent if "recent" in locals() else [],
        "null_or_zero_close": bad_close,
        "null_or_zero_vol": bad_vol,
        "missing_pct": round(missing_pct, 4),
        "fields": fields,
        "universe": "a_share_listed_equity",
    }
    return {"result": result, "score": score, "details": details, "gaps": []}


def _check_daily_basic_columns(check: dict) -> dict[str, Any]:
    """写后同一套口径：close / turnover_rate_f / source 硬门，ps_ttm 只 warn。"""
    rule = _rule(check)
    hard_threshold = _num(rule.get("hard_threshold") or check.get("threshold"), 0.99)
    warn_threshold = _num(rule.get("warn_threshold"), hard_threshold)
    trade_date = rule.get("trade_date") or _latest_trade_day("SH")
    if not trade_date:
        return {
            "result": "fail",
            "score": 0.0,
            "details": {"error": "no_trade_date"},
            "gaps": [],
        }
    conn = get_connection()
    try:
        verdict = assess_daily_basic_columns(
            conn,
            trade_date,
            hard_threshold=hard_threshold,
            warn_threshold=warn_threshold,
        )
    finally:
        conn.close()
    return {
        "result": verdict["result"],
        "score": verdict.get("score"),
        "details": verdict,
        "gaps": [],
    }


def _check_a_share_mirror_only(check: dict) -> dict[str, Any]:
    """全日样本上 triad mirror_only>0 则 fail；稀疏 mirror 不当硬失败。"""
    rule = _rule(check)
    full_day_min = int(rule.get("full_day_min") or 5000)
    trade_date = rule.get("trade_date") or _latest_trade_day("SH")
    if not trade_date:
        return {
            "result": "fail",
            "score": 0.0,
            "details": {"error": "no_trade_date"},
            "gaps": [],
        }
    conn = get_connection()
    try:
        verdict = assess_a_share_mirror_only(
            conn, trade_date, full_day_min=full_day_min
        )
    finally:
        conn.close()
    return {
        "result": verdict["result"],
        "score": verdict.get("score"),
        "details": verdict,
        "gaps": [],
    }


def _check_consistency(check: dict) -> dict[str, Any]:
    conn = get_connection()
    try:
        cur = conn.cursor()
        cur.execute(
            "SELECT COUNT(*) AS c FROM `core_instruments` "
            f"WHERE symbol NOT REGEXP '{SYMBOL_RE}'"
        )
        invalid = int(cur.fetchone()["c"] or 0)
        cur.execute(
            "SELECT COUNT(*) AS c FROM `core_instruments` i "
            "LEFT JOIN `market_daily_kline` k ON k.instrument_id = i.id "
            f"WHERE i.list_status = 'L' AND {listed_equity_sql('i')} "
            f"AND i.market IN ({','.join(['%s'] * len(CN_MARKETS))}) AND k.id IS NULL",
            CN_MARKETS,
        )
        listed_no_kline = int(cur.fetchone()["c"] or 0)
        cur.execute(
            "SELECT COUNT(*) AS c FROM `market_daily_kline` k "
            "LEFT JOIN `core_instruments` i ON i.id = k.instrument_id "
            "WHERE i.id IS NULL"
        )
        orphans = int(cur.fetchone()["c"] or 0)
        cur.execute(
            "SELECT symbol FROM `core_instruments` "
            f"WHERE symbol NOT REGEXP '{SYMBOL_RE}' ORDER BY symbol LIMIT 10"
        )
        invalid_sample = [r["symbol"] for r in cur.fetchall() if r.get("symbol")]
    finally:
        conn.close()

    # Python 侧再校验样本，避免正则漏网
    extra_invalid = 0
    for s in invalid_sample:
        try:
            parsed = parse_symbol(s)
            if parsed["suffix"] not in VALID_SUFFIXES:
                extra_invalid += 1
        except SymbolError:
            extra_invalid += 1

    result, score = score_consistency(invalid, listed_no_kline, orphans)
    details = {
        "invalid_symbol": invalid,
        "invalid_sample": invalid_sample,
        "listed_without_kline": listed_no_kline,
        "kline_orphan": orphans,
        "parse_fail_sample": extra_invalid,
    }
    return {"result": result, "score": score, "details": details, "gaps": []}


def _check_interruption(check: dict) -> dict[str, Any]:
    rule = _rule(check)
    minutes = int(rule.get("heartbeat_minutes") or _num(check.get("threshold"), 30))
    minutes = max(5, min(minutes, 24 * 60))
    conn = get_connection()
    try:
        cur = conn.cursor()
        cur.execute(
            "SELECT id, `type`, scope, heartbeat_at, started_at "
            "FROM `ops_jobs` WHERE `status` = 'running' "
            "AND (heartbeat_at IS NULL OR heartbeat_at < DATE_SUB(NOW(), INTERVAL %s MINUTE)) "
            "ORDER BY id ASC LIMIT 50",
            (minutes,),
        )
        stale = []
        for r in cur.fetchall():
            stale.append({
                "id": r["id"],
                "type": r.get("type"),
                "scope": r.get("scope"),
                "heartbeat_at": str(r.get("heartbeat_at") or ""),
                "started_at": str(r.get("started_at") or ""),
            })
    finally:
        conn.close()

    result, score = score_interruption(len(stale))
    details = {
        "stale_count": len(stale),
        "threshold_min": minutes,
        "stale_jobs": stale,
    }
    return {"result": result, "score": score, "details": details, "gaps": []}


CHECK_FUNCS = {
    "coverage": _check_coverage,
    "freshness": _check_freshness,
    "completeness": _check_completeness,
    "consistency": _check_consistency,
    "interruption": _check_interruption,
    "daily_basic_columns": _check_daily_basic_columns,
    "a_share_mirror_only": _check_a_share_mirror_only,
}


def _has_open_backfill(scope: str) -> bool:
    conn = get_connection()
    try:
        cur = conn.cursor()
        cur.execute(
            "SELECT id FROM `ops_jobs` "
            "WHERE `type` = 'backfill' AND scope = %s "
            "AND `status` IN ('pending', 'running') "
            "LIMIT 1",
            (scope,),
        )
        return cur.fetchone() is not None
    finally:
        conn.close()


def _pick_backfill_from_gaps(gaps: list[dict[str, Any]]) -> Optional[dict[str, Any]]:
    if not gaps:
        return None
    holes = [g for g in gaps if g.get("hole") and g.get("symbol") and g.get("missing")]
    tails = [g for g in gaps if g.get("tail") and g.get("symbol") and g.get("missing")]
    market = [g for g in gaps if g.get("market_wide")]
    chosen = (holes or tails or market or gaps)[0]
    if chosen.get("market_wide"):
        start = chosen.get("start_date") or (chosen.get("missing") or [None])[0]
        end = chosen.get("end_date") or (chosen.get("missing") or [None])[-1]
        if not start or not end:
            return None
        return {
            "ts_code": None,
            "start_date": start,
            "end_date": end,
            "reason": "freshness_lag",
        }
    missing = chosen.get("missing") or []
    if not missing or not chosen.get("symbol"):
        return None
    return {
        "ts_code": chosen["symbol"],
        "start_date": missing[0],
        "end_date": missing[-1],
        "reason": "hole" if chosen.get("hole") else "tail_gap",
    }


def _maybe_create_backfill(gaps: list[dict[str, Any]], trigger: str) -> Optional[dict[str, Any]]:
    scope = "daily_kline"
    if _has_open_backfill(scope):
        logger.info("skip auto backfill: pending/running backfill already exists for %s", scope)
        return {"skipped": True, "reason": "duplicate_open_backfill"}
    spec = _pick_backfill_from_gaps(gaps)
    if not spec:
        # coverage 缺整标的：用 missing_sample 的第一个，回填近 30 天
        return None
    from jobs.job_manager import append_log, create_job

    params = {
        "start_date": spec["start_date"],
        "end_date": spec["end_date"],
        "source": "quality_auto",
        "trigger": trigger,
        "reason": spec.get("reason"),
    }
    if spec.get("ts_code"):
        params["ts_code"] = spec["ts_code"]
    job = create_job("backfill", scope, params)
    msg = (
        f"来源=quality_auto trigger={trigger} reason={spec.get('reason')} "
        f"ts_code={spec.get('ts_code') or '*'} "
        f"{spec['start_date']}~{spec['end_date']}"
    )
    append_log(int(job["id"]), "INFO", msg)
    logger.info("auto backfill created job_id=%s %s", job["id"], msg)
    return {"job": job, "params": params, "log": msg}


def _maybe_backfill_missing_symbol(coverage_details: dict, trigger: str) -> Optional[dict[str, Any]]:
    sample = coverage_details.get("missing_sample") or []
    if not sample:
        return None
    if _has_open_backfill("daily_kline"):
        return {"skipped": True, "reason": "duplicate_open_backfill"}
    from jobs.job_manager import append_log, create_job

    window = _list_trade_dates(5)
    if len(window) < 2:
        end = date.today().isoformat()
        start = (date.today() - timedelta(days=14)).isoformat()
    else:
        start, end = window[0], window[-1]
    params = {
        "ts_code": sample[0],
        "start_date": start,
        "end_date": end,
        "source": "quality_auto",
        "trigger": trigger,
        "reason": "missing_instrument",
    }
    job = create_job("backfill", "daily_kline", params)
    msg = (
        f"来源=quality_auto trigger={trigger} reason=missing_instrument "
        f"ts_code={sample[0]} {start}~{end}"
    )
    append_log(int(job["id"]), "INFO", msg)
    return {"job": job, "params": params, "log": msg}


def _quality_alert_max_age_hours() -> int:
    raw = os.environ.get(QUALITY_ALERT_MAX_AGE_HOURS_ENV, "").strip()
    if not raw:
        return DEFAULT_QUALITY_ALERT_MAX_AGE_HOURS
    try:
        return int(raw)
    except ValueError:
        logger.warning("invalid %s=%r", QUALITY_ALERT_MAX_AGE_HOURS_ENV, raw)
        return DEFAULT_QUALITY_ALERT_MAX_AGE_HOURS


def _alert_recipient() -> str:
    return (
        os.environ.get("FIN_DATA_QUALITY_ALERT_TO")
        or os.environ.get("QUALITY_ALERT_EMAIL")
        or ""
    ).strip()


def _smtp_password_configured() -> bool:
    return bool(
        (os.environ.get("IMHUB_SMTP_PASS") or os.environ.get("EMAIL_PASSWORD") or "").strip()
    )


def quality_alert_block_reason() -> Optional[str]:
    """缺收件人或 SMTP 授权码时返回原因。这条路径不导入 strategies.redk。"""
    missing: list[str] = []
    if not _alert_recipient():
        missing.append("FIN_DATA_QUALITY_ALERT_TO or QUALITY_ALERT_EMAIL")
    if not _smtp_password_configured():
        missing.append("IMHUB_SMTP_PASS or EMAIL_PASSWORD")
    if not missing:
        return None
    return "; ".join(f"missing {item}" for item in missing)


def _send_email(subject: str, body: str, to: str) -> tuple[bool, str]:
    repo = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", ".."))
    lib = os.path.join(repo, "lib")
    if lib not in sys.path:
        sys.path.insert(0, lib)
    try:
        from email_sender import send_email_result
        ok, err = send_email_result(subject, body, to)
        return bool(ok), (err or "")
    except Exception as ex:  # noqa: BLE001
        logger.warning("quality alert email failed: %s", ex)
        return False, f"{ex.__class__.__name__}: {ex}"


def _maybe_alert(check: dict, result_id: int, outcome: dict) -> Optional[dict[str, Any]]:
    """为本轮新结果写一条告警。不读取、不重发已有 pending 行。

    渠道固定为 email，不经过 strategies.redk。收件人取
    ``FIN_DATA_QUALITY_ALERT_TO``，否则 ``QUALITY_ALERT_EMAIL``。SMTP 授权码取
    ``IMHUB_SMTP_PASS``，否则 ``EMAIL_PASSWORD``。缺任一配置时打 warning，
    状态写成 ``skipped_no_channel``，``sent_at`` 保持 NULL。
    配置齐全才发送：成功为 ``sent`` 并写 ``sent_at``；失败为 ``failed``，
    ``sent_at`` 仍为 NULL，错误追加到 message。
    同一 check/scope 当天已有告警则跳过。历史行不会被补发。
    """
    status = outcome.get("result")
    if status not in ("fail", "warn"):
        return None
    scope = check.get("scope") or ""
    check_id = int(check["id"])
    if has_alert_today(check_id, scope):
        return {"skipped": True, "reason": "dedup_same_day"}
    level = "error" if status == "fail" else "warn"
    score = outcome.get("score")
    message = (
        f"quality {check.get('check_type')} {status} "
        f"scope={scope} score={score} check={check.get('name')}"
    )
    to = _alert_recipient()
    channel = "email"
    block = quality_alert_block_reason()
    if block:
        logger.warning(
            "quality alert skipped_no_channel check=%s scope=%s: %s",
            check.get("name"),
            scope,
            block,
        )
        alert_id = insert_alert(
            result_id,
            level,
            message,
            channel=channel,
            status=ALERT_STATUS_SKIPPED_NO_CHANNEL,
        )
        return {
            "id": alert_id,
            "level": level,
            "message": message,
            "channel": channel,
            "status": ALERT_STATUS_SKIPPED_NO_CHANNEL,
            "error": block,
            "emailed": False,
        }
    alert_id = insert_alert(result_id, level, message, channel=channel, status="pending")
    try:
        ok, err = _send_email(
            f"[fin-data] 质量巡检{status}: {check.get('name')}",
            message + "\n\n" + str(outcome.get("details") or {}),
            to,
        )
    except Exception as ex:  # noqa: BLE001 - 发送失败记在行上，不中断巡检
        ok, err = False, f"{ex.__class__.__name__}: {ex}"
    if ok:
        mark_alert_sent(alert_id, "sent")
        alert_status = "sent"
        send_error = None
    else:
        send_error = err or "email send returned false"
        logger.warning("quality alert email failed id=%s: %s", alert_id, send_error)
        mark_alert_failure(alert_id, send_error)
        alert_status = "failed"
    return {
        "id": alert_id,
        "level": level,
        "message": message,
        "channel": channel,
        "status": alert_status,
        "error": send_error,
        "emailed": bool(ok),
    }


def run_daily_check(*, scope: Optional[str] = None) -> dict[str, Any]:
    """执行启用中的巡检规则，写 results，必要时自动补全 + 告警。"""
    expired_pending = 0
    expire_error = None
    relabeled_pending = 0
    channel_block = quality_alert_block_reason()
    try:
        if channel_block:
            logger.warning("quality alert channel is not configured: %s", channel_block)
            relabeled_pending = relabel_pending_no_channel()
            if relabeled_pending:
                logger.warning(
                    "relabeled %s pending quality alerts to skipped_no_channel without sending",
                    relabeled_pending,
                )
        else:
            max_age_hours = _quality_alert_max_age_hours()
            expired_pending = expire_stale_pending_alerts(max_age_hours=max_age_hours)
            if expired_pending:
                logger.info(
                    "expired %s pending quality alerts older than %sh without sending",
                    expired_pending,
                    max_age_hours,
                )
    except Exception as ex:  # noqa: BLE001 - 状态整理失败不能挡住本轮巡检
        logger.exception("quality alert backlog update failed: %s", ex)
        expire_error = str(ex)[:400]
    seeded = seed_default_checks()
    checks = list_checks(enabled_only=True)
    if scope:
        checks = [c for c in checks if c.get("scope") == scope]
    run_items: list[dict[str, Any]] = []
    all_gaps: list[dict[str, Any]] = []
    coverage_details: dict[str, Any] = {}
    any_bad = False

    for check in checks:
        ctype = check.get("check_type") or ""
        fn = CHECK_FUNCS.get(ctype)
        if not fn:
            logger.warning("unknown check_type=%s id=%s", ctype, check.get("id"))
            continue
        try:
            outcome = fn(check)
        except Exception as ex:  # noqa: BLE001
            logger.exception("check %s failed: %s", ctype, ex)
            outcome = {
                "result": "fail",
                "score": 0.0,
                "details": {"error": str(ex)[:400]},
                "gaps": [],
            }
        result_id = insert_result(
            int(check["id"]),
            check.get("scope") or "",
            outcome["result"],
            outcome.get("score"),
            outcome.get("details"),
        )
        alert = None
        try:
            alert = _maybe_alert(check, result_id, outcome)
        except Exception as ex:  # noqa: BLE001
            logger.warning("alert failed for %s: %s", ctype, ex)
        if outcome.get("result") in ("fail", "warn"):
            any_bad = True
        all_gaps.extend(outcome.get("gaps") or [])
        if ctype == "coverage":
            coverage_details = outcome.get("details") or {}
        run_items.append({
            "check_id": check["id"],
            "name": check.get("name"),
            "check_type": ctype,
            "scope": check.get("scope"),
            "result_id": result_id,
            "result": outcome["result"],
            "score": outcome.get("score"),
            "details": outcome.get("details"),
            "alert": alert,
        })

    backfill = None
    if any_bad:
        try:
            backfill = _maybe_create_backfill(all_gaps, trigger="quality_daily_check")
            if (not backfill) or backfill.get("skipped"):
                if coverage_details.get("missing_sample"):
                    backfill = _maybe_backfill_missing_symbol(
                        coverage_details, trigger="quality_daily_check"
                    )
        except Exception as ex:  # noqa: BLE001
            logger.exception("auto backfill failed: %s", ex)
            backfill = {"error": str(ex)[:400]}

    report = build_report()
    report["seeded"] = seeded
    report["ran"] = run_items
    report["auto_backfill"] = backfill
    report["expired_pending_alerts"] = expired_pending
    report["relabeled_pending_alerts"] = relabeled_pending
    report["channel_block"] = channel_block
    report["expire_error"] = expire_error
    return report


def build_report() -> dict[str, Any]:
    latest = latest_results_by_type()
    dims = {}
    for key in (
        "coverage",
        "freshness",
        "completeness",
        "consistency",
        "interruption",
        "daily_basic_columns",
        "a_share_mirror_only",
    ):
        item = latest.get(key)
        if not item:
            dims[key] = None
            continue
        dims[key] = {
            "result": item.get("result"),
            "score": item.get("score"),
            "status": item.get("result"),
            "scope": item.get("scope"),
            "run_at": item.get("run_at"),
            "details": item.get("details"),
            "result_id": item.get("id"),
            "threshold": item.get("threshold"),
        }
    run_ats = [d["run_at"] for d in dims.values() if d and d.get("run_at")]
    return {
        "run_at": max(run_ats) if run_ats else None,
        "dimensions": dims,
        "alerts_pending": count_pending_alerts(),
    }


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    out = run_daily_check()
    import json
    print(json.dumps(out, ensure_ascii=False, indent=2, default=str))
