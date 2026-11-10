"""data_mirror — 每日盘后增量任务（APScheduler 注册）。

策略：
  每个交易日 21:00（Asia/Shanghai）拉昨日（或周末时最近工作日）港股、申万行业日线落库。
  A 股三件套不在定时范围内，只在手动刷新时走这里。
  Tushare 的 daily / daily_basic / adj_factor / hk_daily 接口支持 trade_date= 单参，
  返回**全市场**所有股票该日的数据 —— 一次调用补齐一天，效率最高。

不持久化到 cron_tasks 表，直接 APScheduler in-memory 注册（每次服务启动重新装载）。
不影响现有 cron_tasks 业务 cron。

启动失败不阻塞服务（APScheduler 缺失 / token 缺失等场景下 mirror 仍可读穿透）。
"""

from __future__ import annotations

import logging
import os
import re
import time
from datetime import datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from routes.tushare.routes_util import call as _tushare_call
from routes.tushare.routes_util import df_to_records as _df_to_records

from ._cache import (
    AShareCanonicalWriteError,
    _upsert_mirror_result,
    ensure_mirror_tables_inner,
)
from ._schema import TABLE_COLS, TUSHARE_API

log = logging.getLogger("fin-data.data_mirror.cron")

# 每个 source 单次任务最大处理日数（一次回溯多少天）—— 默认拉昨日 + 前日两天 buffer
_CRON_BACKFILL_DAYS = int(os.environ.get("FIN_DATA_MIRROR_CRON_BACKFILL_DAYS", "2"))

# 按 source 保留每轮回溯日数。
# 2026-09-30 实测：0.3s 间隔连续 6 次调用成功；hk_daily 按日一次拉全市场，每轮仅 1 次请求。
_SOURCE_BACKFILL_DAYS = {
    "hk_daily": 1,
}

# 限频类错误的重试参数（仅对"频率超限/rate limit"重试，其余错误立即失败）
_RATE_LIMIT_RETRIES = int(os.environ.get("FIN_DATA_MIRROR_RATE_LIMIT_RETRIES", "2"))
_RATE_LIMIT_BASE_SLEEP = float(
    os.environ.get("FIN_DATA_MIRROR_RATE_LIMIT_BASE_SLEEP", "60")
)

# 21:00 跑（港股盘后数据当晚已齐）
_CRON_HOUR = int(os.environ.get("FIN_DATA_MIRROR_CRON_HOUR", "21"))
_CRON_MINUTE = int(os.environ.get("FIN_DATA_MIRROR_CRON_MINUTE", "0"))

# 定时任务只拉港股日线和申万行业（trade_date= 单参拉全市场）。
# 排除：
#   a_daily / a_daily_basic / adj_factor
#                    A 股日终三件套的唯一写入者是 ops_incremental_daily（D5，见
#                    docs/collection-task-architecture-review-20261110.md §8.4）。
#                    手动 /refresh?sources=a_daily 和 backfill_mirror --source 仍可用。
#   fund_nav         时间维度是 nav_date，不是 trade_date
#   *_fina_indicator 季度数据，end_date 主键，不是 trade_date
#   sw_sector_daily  申万行业日线本来 trade_date= 也支持，但 industry/market dossier
#                    主要走 ts_code+range 路径，加进 cron 价值有限；用户手动 refresh 即可
#   us_daily         通过 versioned ``us_daily_incremental`` 按目标交易日分页拉全市场，
#                    完整性校验后再推进全局 watermark，不能加入此 21:00 旧 cron。
#   FIN_DATA_MIRROR_CRON_SOURCES 可覆盖这份清单（逗号分隔）。ADR 0006 验收期内或回滚时
#   设成 a_daily,a_daily_basic,adj_factor,hk_daily,sw_sector_daily 恢复旧行为。
_DEFAULT_SOURCES = [
    item.strip()
    for item in os.environ.get("FIN_DATA_MIRROR_CRON_SOURCES", "hk_daily,sw_sector_daily").split(",")
    if item.strip() in TABLE_COLS
]

# 21:00 与港股、申万混跑。只有这三份的 canonical 非 ok 才算 A 股这一份没成功。
A_SHARE_CANONICAL_SOURCES = frozenset({"a_daily", "a_daily_basic", "adj_factor"})


def a_share_canonical_failures(pulls: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """A 股三源里 canonical_status 不是 ok 的拉取。港股、申万、美股不在这里。"""
    failures: list[dict[str, Any]] = []
    for item in pulls:
        source = str(item.get("source") or "")
        if source not in A_SHARE_CANONICAL_SOURCES:
            continue
        if item.get("canonical_status") != "ok":
            failures.append(item)
    return failures


def _a_share_verdict(pulls: list[dict[str, Any]]) -> dict[str, Any]:
    """A 股摘要。本函数不推进水位；调用方也不要因为 mirror 已写入就把 A 当成成功。"""
    failures = a_share_canonical_failures(pulls)
    attempted = any(
        str(item.get("source") or "") in A_SHARE_CANONICAL_SOURCES for item in pulls
    )
    return {
        "ok": not failures,
        "attempted": attempted,
        "failures": [
            {
                "source": item.get("source"),
                "trade_date": item.get("trade_date"),
                "canonical_status": item.get("canonical_status"),
                "status": item.get("status"),
            }
            for item in failures
        ],
        "watermark_advanced": False,
    }


def a_share_refresh_status_code(
    summary: dict[str, Any], sources: list[str] | None
) -> int:
    """纯 A 股刷新在 canonical 非 ok 时不能返回成功。

    和港股、申万混跑时仍是 200：那两份已经写完，整轮不因此失败。
    响应里的 ``a_share.ok`` 仍然是 false。
    """
    verdict = summary.get("a_share") or {}
    if not verdict.get("attempted") or verdict.get("ok"):
        return 200
    requested = list(sources) if sources else list(_DEFAULT_SOURCES)
    if requested and all(item in A_SHARE_CANONICAL_SOURCES for item in requested):
        return 503
    return 200


def _recent_weekdays(n: int) -> list[str]:
    """从今天往回回溯，取最近 n 个工作日 yyyymmdd。倒序（最近的在前）。"""
    out: list[str] = []
    d = datetime.now(ZoneInfo("Asia/Shanghai"))
    while len(out) < n:
        if d.weekday() < 5:
            out.append(d.strftime("%Y%m%d"))
        d -= timedelta(days=1)
    return out


def _is_rate_limit(ex: Exception) -> bool:
    """判断是否为 Tushare 服务端限频（频率超限 / rate limit）。"""
    s = str(ex)
    return ("频率超限" in s) or ("限频" in s) or ("rate limit" in s.lower())


def pull_one_day_detailed(
    source: str,
    trade_date: str,
    page_size: int | None = None,
    max_pages: int = 10,
) -> dict[str, Any]:
    """Pull one market day and expose received/write counts to quality gates.

    The legacy ``_pull_one_day`` wrapper below keeps its two-tuple contract.
    Phase 2a consumes this richer result so a zero-row upstream response can
    never be mistaken for an idempotent zero-row update.
    With page_size, fetch until a short page, then upsert all pages once.
    Reaching max_pages without a short page fails without writing partial data.
    """
    if page_size is not None and (page_size <= 0 or max_pages <= 0):
        raise ValueError("page_size and max_pages must be positive")
    api_name = TUSHARE_API[source]
    table, cols = TABLE_COLS[source]
    attempt = 0
    rows_raw: list[dict[str, Any]] = []
    page_rows: list[int] = []
    dropped_rows = 0

    def filter_dirty_rows(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
        nonlocal dropped_rows
        # The string guard also rejects float NaN and None before string operations.
        valid = [
            row
            for row in rows
            if isinstance(code := row.get("ts_code"), str)
            and code.strip()
            and code.lower() != "nan"
            and re.fullmatch(r"[A-Za-z0-9.\-^_]+", code)
        ]
        count = len(rows) - len(valid)
        if count:
            dropped_rows += count
            log.warning(
                "cron pull dropped dirty rows source=%s trade_date=%s count=%d",
                source,
                trade_date,
                count,
            )
        return valid

    while True:
        try:
            if page_size is None:
                df = _tushare_call(api_name, trade_date=trade_date)
                rows_raw = _df_to_records(df)
            else:
                while not page_rows or page_rows[-1] >= page_size:
                    if len(page_rows) >= max_pages:
                        raise RuntimeError(f"pagination exceeded max_pages={max_pages}")
                    df = _tushare_call(
                        api_name,
                        trade_date=trade_date,
                        offset=len(page_rows) * page_size,
                        limit=page_size,
                    )
                    page = _df_to_records(df)
                    rows_raw.extend(page)
                    page_rows.append(len(page))
                    attempt = 0
            rows_raw = filter_dirty_rows(rows_raw)
            rows = [{c: r.get(c) for c in cols} for r in rows_raw]
            result = _upsert_mirror_result(table, cols, rows)
            if result.canonical_status == "ok":
                status = "ok"
            else:
                status = f"mirror_ok:canonical_{result.canonical_status}"
                log.warning(
                    "cron mirror committed with canonical status=%s source=%s "
                    "trade_date=%s mirror=%d canonical=%d run=%s audits=%s",
                    result.canonical_status,
                    source,
                    trade_date,
                    result.mirror_written,
                    result.canonical_written,
                    result.ingest_run_id,
                    result.audit_ids,
                )
            pull = {
                "source": source,
                "trade_date": trade_date,
                "rows_received": len(rows_raw),
                "dropped_rows": dropped_rows,
                **({"page_rows": page_rows} if page_size is not None else {}),
                "mirror_written": result.mirror_written,
                "canonical_written": result.canonical_written,
                "canonical_status": result.canonical_status,
                "ingest_run_id": result.ingest_run_id,
                "status": status,
            }
            if source == "a_daily_basic" and result.canonical_status == "ok":
                from quality.a_share_gates import (
                    apply_column_gate_to_pull,
                    evaluate_daily_basic_column_gate,
                )

                gate = evaluate_daily_basic_column_gate(trade_date)
                pull = apply_column_gate_to_pull(pull, gate)
                if pull.get("canonical_status") != "ok":
                    log.error(
                        "alert=daily_basic_columns source=%s trade_date=%s "
                        "watermark_advanced=0 %s",
                        source,
                        trade_date,
                        gate.get("message"),
                    )
            return pull
        except AShareCanonicalWriteError as ex:
            # mirror 已回滚。状态以 fail 开头，任务不得推进水位，也不得记成功。
            log.error(
                "cron a-share canonical failed source=%s trade_date=%s "
                "mirror_committed=0 err=%s",
                source,
                trade_date,
                ex,
            )
            return {
                "source": source,
                "trade_date": trade_date,
                "rows_received": len(rows_raw),
                "dropped_rows": dropped_rows,
                **({"page_rows": page_rows} if page_size is not None else {}),
                "mirror_written": 0,
                "canonical_written": 0,
                "canonical_status": ex.canonical_status,
                "ingest_run_id": None,
                "status": f"fail:{type(ex).__name__}",
            }
        except Exception as ex:  # noqa: BLE001
            if _is_rate_limit(ex) and attempt < _RATE_LIMIT_RETRIES:
                attempt += 1
                sleep_s = _RATE_LIMIT_BASE_SLEEP * attempt
                log.warning(
                    "cron pull rate-limited source=%s trade_date=%s retry=%d sleep=%.0fs",
                    source,
                    trade_date,
                    attempt,
                    sleep_s,
                )
                time.sleep(sleep_s)
                continue
            log.warning(
                "cron pull fail source=%s trade_date=%s err=%r", source, trade_date, ex
            )
            rows_raw = filter_dirty_rows(rows_raw)
            return {
                "source": source,
                "trade_date": trade_date,
                "rows_received": len(rows_raw) if page_size is not None else 0,
                "dropped_rows": dropped_rows,
                **({"page_rows": page_rows} if page_size is not None else {}),
                "mirror_written": 0,
                "canonical_written": 0,
                "canonical_status": "not_attempted",
                "ingest_run_id": None,
                "status": f"fail:{ex.__class__.__name__}",
            }


def _pull_one_day(source: str, trade_date: str) -> tuple[int, str]:
    """Legacy two-tuple wrapper. The 21:00 refresh uses ``pull_one_day_detailed``."""

    result = pull_one_day_detailed(source, trade_date)
    return int(result["mirror_written"]), str(result["status"])


def run_daily_refresh(
    sources: list[str] | None = None, backfill_days: int | None = None
) -> dict[str, Any]:
    """主入口：刷新最近 N 个工作日的所有 source。手动调用 + cron 都用这个函数。

    各源仍是 ``{source: [{trade_date, rows, status, canonical_status}, ...]}``。
    A 股三源的 ``canonical_status`` 不是 ``ok`` 时，另附 ``a_share.ok=false`` 并告警。
    不因此中断港股、申万，也不推进 A 股 ``ALL`` 水位。
    """
    sources = sources or _DEFAULT_SOURCES
    backfill_days = backfill_days or _CRON_BACKFILL_DAYS
    ensure_mirror_tables_inner()

    # 值是各源的日列表。末尾另放 a_share 摘要，HTTP 层会把它拆出去，避免和源列表混在一起。
    summary: dict[str, Any] = {}
    pulls: list[dict[str, Any]] = []
    for source in sources:
        summary[source] = []
        src_days = _SOURCE_BACKFILL_DAYS.get(source, backfill_days)
        dates = _recent_weekdays(src_days)
        for d in dates:
            result = pull_one_day_detailed(source, d)
            pulls.append(result)
            day = {
                "trade_date": d,
                "rows": int(result["mirror_written"]),
                "status": result["status"],
                "canonical_status": result["canonical_status"],
            }
            if source in A_SHARE_CANONICAL_SOURCES:
                day["a_share_ok"] = result["canonical_status"] == "ok"
            summary[source].append(day)
            log.info(
                "cron refresh source=%s trade_date=%s rows=%d status=%s canonical=%s",
                source,
                d,
                day["rows"],
                day["status"],
                day["canonical_status"],
            )
    verdict = _a_share_verdict(pulls)
    summary["a_share"] = verdict
    if verdict["attempted"] and not verdict["ok"]:
        # 不抛。港股和申万已经在上面写完，不能因为 A 股 sink 把整轮打成失败。
        # 本路径没有 ALL 水位；这里显式记 watermark_advanced=0，避免被当成干净成功。
        log.error(
            "alert=a_share_canonical status=not_ok failures=%s "
            "hk_sw_continued=1 watermark_advanced=0",
            verdict["failures"],
        )
    return summary


# ─── APScheduler 注册入口 ──────────────────────────────────────────────────


def register_cron(scheduler: Any) -> bool:
    """把 daily refresh 任务注册到现有 APScheduler。

    返回 True 表示注册成功。失败 → False（不抛，让服务继续启动）。
    """
    enabled = os.environ.get("FIN_DATA_MIRROR_CRON_ENABLED", "1").strip().lower()
    if enabled in {"0", "false", "no", "off"}:
        log.warning(
            "data_mirror cron disabled by FIN_DATA_MIRROR_CRON_ENABLED=%s", enabled
        )
        return False
    try:
        from apscheduler.triggers.cron import CronTrigger

        scheduler.add_job(
            run_daily_refresh,
            CronTrigger(
                day_of_week="mon-fri",
                hour=_CRON_HOUR,
                minute=_CRON_MINUTE,
                timezone="Asia/Shanghai",
            ),
            id="data_mirror_daily_refresh",
            replace_existing=True,
            misfire_grace_time=3600,  # 错过 1 小时内仍可补跑
        )
        log.info(
            "data_mirror cron registered: mon-fri %02d:%02d Asia/Shanghai",
            _CRON_HOUR,
            _CRON_MINUTE,
        )
        return True
    except Exception as ex:  # noqa: BLE001
        log.warning("data_mirror cron register failed: %r", ex)
        return False
