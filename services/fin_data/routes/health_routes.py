"""/health 与 /health/dashboard 端点 — 健康检查 + 全量诊断看板。

/health         — 轻量探活（API + DB + 启动状态），负载均衡/systemd 用
/health/dashboard — 全量诊断：数据源新鲜度、cron 状态、上游端点健康、告警汇总
                     agent 巡检/运维排查一键入口
"""

import os
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

from fastapi import APIRouter
from fastapi.responses import JSONResponse

from core._runtime_state import startup_status
from core.db import get_connection
from core.db_connection import get_connection_pool_status
from core.symbol_utils import a_share_listed_equity_sql

router = APIRouter(tags=["system"])

# ---------------------------------------------------------------------------
# 数据源元信息：table + date_column + 中文名 + 期望新鲜度（天）
# ---------------------------------------------------------------------------
BEIJING_TZ = timezone(timedelta(hours=8))
STALE_THRESHOLD_DAYS = 3  # 超过 3 个自然日未更新 → stale
CRON_FAILURE_ALERT_THRESHOLD = max(
    1, int(os.getenv("FIN_DATA_CRON_ALERT_FAILURES", "3"))
)
THS_FLASH_SUCCESS_MAX_AGE_HOURS = max(
    0.25, float(os.getenv("FIN_DATA_THS_FLASH_SUCCESS_MAX_AGE_HOURS", "1"))
)
CRON_SUCCESS_AGE_POLICIES = {
    # 高频任务按 3 个失败周期告警；即使失败日志缺失，1 小时无成功也告警。
    "ths_flash": THS_FLASH_SUCCESS_MAX_AGE_HOURS,
}

DATA_SOURCES = [
    {"name": "ths_flash",           "table": "text_news_flash",     "date_col": "create_time", "label": "同花顺快讯",       "stale_days": 3, "fallback": ("ths_flash", "date")},
    {"name": "yp_topic",            "table": "flow_concept_topic",  "date_col": "date",        "label": "优品题材",         "stale_days": 3, "fallback": ("yp_topic_daily", "date")},
    {"name": "xuangubao_pool",      "table": "flow_stock_pool",     "date_col": "date",        "label": "选股通全池",       "stale_days": 3, "fallback": ("xuangubao_pool", "date")},
    {"name": "eastmoney_org_trade", "table": "flow_dragon_tiger",   "date_col": "trade_date",  "label": "机构交易席位",     "stale_days": 3, "fallback": ("eastmoney_org_trade", "date")},
    {"name": "emo_mover_interpret", "table": "text_opinion",        "date_col": "ts",          "label": "情绪异动解读",     "stale_days": 3, "fallback": ("emo_mover_interpret", "date"), "dual": True},
    {"name": "sentiment_popular",   "table": "flow_popularity",     "date_col": "date",        "label": "人气榜",           "stale_days": 3, "fallback": ("sentiment_popular", "date")},
    # 多资产表。新鲜度只看沪深京个股，并和交易日历比落后的开市日。
    {"name": "daily_kline",         "table": "market_daily_kline",  "date_col": "trade_date",  "label": "A股日线",          "stale_days": 3, "universe": "a_share_listed_equity"},
    {"name": "kline_stats",         "table": "market_kline_stats",    "date_col": "trade_date", "label": "红K线统计(A股)",   "stale_days": 3, "fallback": ("kline_stats", "date")},
    {"name": "hk_kline_stats",     "table": "market_hk_kline_stats", "date_col": "trade_date", "label": "红K线统计(港股)",  "stale_days": 3, "fallback": ("hk_kline_stats", "date")},
]

_DASHBOARD_CACHE_TTL_SECONDS = max(
    0,
    int(os.getenv("FIN_DATA_HEALTH_DASHBOARD_TTL_SECONDS", "30")),
)
_DASHBOARD_CACHE: dict[str, Any] = {"ts": 0.0, "data": None}


def _today_str() -> str:
    return datetime.now(BEIJING_TZ).strftime("%Y-%m-%d")


def _stale_days(latest_date_str: str, date_fmt: str = "YYYY-MM-DD") -> int:
    """计算 latest_date 距今多少天。无法解析返回 -1。"""
    try:
        if date_fmt == "YYYYMMDD" and len(latest_date_str) == 8:
            dt = datetime.strptime(latest_date_str, "%Y%m%d")
        else:
            dt = datetime.strptime(latest_date_str[:10], "%Y-%m-%d")
        return (datetime.now(BEIJING_TZ) - dt.replace(tzinfo=BEIJING_TZ)).days
    except (ValueError, TypeError):
        return -1


def _quote_ident(name: str) -> str:
    parts = [p for p in str(name).split(".") if p]
    if not parts:
        raise ValueError(f"invalid identifier: {name!r}")
    quoted = []
    for part in parts:
        if not part.replace("_", "").isalnum():
            raise ValueError(f"invalid identifier: {name!r}")
        quoted.append(f"`{part}`")
    return ".".join(quoted)


def _iso_day(value: Any) -> str:
    """把日期收成 YYYY-MM-DD。无法识别时保留前 10 位。"""
    if hasattr(value, "strftime"):
        return value.strftime("%Y-%m-%d")
    text = str(value or "").strip()
    compact = text.replace("-", "")[:8]
    if len(compact) == 8 and compact.isdigit():
        return f"{compact[:4]}-{compact[4:6]}-{compact[6:]}"
    return text[:10]


def a_share_equity_kline_max_sql() -> str:
    """A 股上市个股在 market_daily_kline 上的最新交易日。不含港股、美股、ETF。"""
    equity = a_share_listed_equity_sql("i")
    return (
        "SELECT MAX(k.`trade_date`) AS d "
        "FROM `market_daily_kline` k "
        "JOIN `core_instruments` i ON i.id = k.instrument_id "
        f"WHERE {equity}"
    )


def a_share_open_day_sql() -> str:
    """不晚于给定日的最近 A 股开市日。日历预填全年时不能用整表 MAX。"""
    return (
        "SELECT MAX(`trade_date`) AS d FROM `core_trade_calendar` "
        "WHERE `market` IN ('SH','SZ','BJ') AND `is_trade_day` = 1 "
        "AND `trade_date` <= %s"
    )


def a_share_session_lag_sql() -> str:
    """最新个股日之后、最近开市日之前（含）有多少个开市日。"""
    return (
        "SELECT COUNT(DISTINCT `trade_date`) AS n FROM `core_trade_calendar` "
        "WHERE `market` IN ('SH','SZ','BJ') AND `is_trade_day` = 1 "
        "AND `trade_date` > %s AND `trade_date` <= %s"
    )


def classify_a_share_daily_readiness(
    *,
    latest: Optional[str],
    latest_open: Optional[str],
    lag_sessions: Optional[int],
    natural_stale_days: int,
    threshold: int,
) -> str:
    """个股最新日相对最近开市日的就绪状态。

    有交易日历时按错过的开市日计数，长假不会因为自然日被标 stale。
    日历不可用时才退回自然日，并且仍然只用个股最新日，不用整表 MAX。
    """
    if not latest:
        return "missing"
    if latest_open is None or lag_sessions is None:
        if natural_stale_days < 0:
            return "missing"
        return "stale" if natural_stale_days > threshold else "ok"
    return "stale" if int(lag_sessions) > threshold else "ok"


def _query_a_share_kline_meta(conn: Any) -> dict[str, Any]:
    """A 股日线健康：个股宇宙的 MAX，再对交易日历算落后几个开市日。"""
    latest = None
    try:
        row = conn.execute(a_share_equity_kline_max_sql()).fetchone()
        if row and row["d"]:
            latest = _iso_day(row["d"])
    except Exception:
        try:
            conn.rollback()
        except Exception:
            pass
        return {
            "value": None,
            "origin": "a_share_listed_equity",
            "table_used": "market_daily_kline",
            "new_latest": None,
            "note": "equity_query_failed",
            "latest_open_day": None,
            "lag_sessions": None,
            "calendar": "unavailable",
        }

    latest_open = None
    lag: Optional[int] = None
    calendar = "core_trade_calendar"
    note = None
    try:
        open_row = conn.execute(a_share_open_day_sql(), (_today_str(),)).fetchone()
        if open_row and open_row["d"]:
            latest_open = _iso_day(open_row["d"])
        if latest and latest_open:
            lag_row = conn.execute(
                a_share_session_lag_sql(), (latest, latest_open)
            ).fetchone()
            lag = int((lag_row["n"] if lag_row else 0) or 0)
        elif latest:
            calendar = "missing"
            note = "calendar_missing"
    except Exception:
        try:
            conn.rollback()
        except Exception:
            pass
        calendar = "missing"
        note = "calendar_missing"
        latest_open = None
        lag = None
    return {
        "value": latest,
        "origin": "a_share_listed_equity",
        "table_used": "market_daily_kline",
        "new_latest": latest,
        "note": note,
        "latest_open_day": latest_open,
        "lag_sessions": lag,
        "calendar": calendar,
    }


def _plain_sources() -> list[dict]:
    return [ds for ds in DATA_SOURCES if ds.get("universe") != "a_share_listed_equity"]


def _plain_latest_sql(sources: list[dict]) -> str:
    selects = []
    for ds in sources:
        selects.append(
            "SELECT "
            f"'{ds['name']}' AS name, "
            f"MAX({_quote_ident(ds['date_col'])}) AS d "
            f"FROM {_quote_ident(ds['table'])}"
        )
    return " UNION ALL ".join(selects)


def _query_latest_date(table: str, date_col: str, conn: Any | None = None) -> Optional[str]:
    """查某表最新日期列，表不存在或空返回 None。"""
    owns_conn = conn is None
    if conn is None:
        conn = get_connection()
    try:
        row = conn.execute(
            f"SELECT MAX({_quote_ident(date_col)}) AS d FROM {_quote_ident(table)}"
        ).fetchone()
        if row and row["d"]:
            return str(row["d"])
        return None
    except Exception:
        return None
    finally:
        if owns_conn:
            conn.close()


def _norm_ts(value: Optional[str]) -> str:
    """把日期/时间规范成可比较的字符串（至少到日）。"""
    s = str(value or "").strip()
    if not s:
        return ""
    return s.replace("T", " ")


def _parse_iso_datetime(value: Optional[str]) -> Optional[datetime]:
    raw = str(value or "").strip()
    if not raw:
        return None
    try:
        parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=BEIJING_TZ)
    return parsed.astimezone(BEIJING_TZ)


# partial: the run stopped before covering every scope; skipped_config: required
# configuration (e.g. a Tushare token) is missing. Neither counts as success.
UNSUCCESSFUL_CRON_STATUSES = ("failed", "partial", "skipped_config")


def _cron_health_snapshot(
    source_id: str,
    recent_statuses: list[str],
    last_success_at: Optional[str],
    *,
    now: Optional[datetime] = None,
) -> dict[str, Any]:
    """Build deterministic alert semantics from completed cron log rows."""
    failure_threshold = CRON_FAILURE_ALERT_THRESHOLD
    consecutive_failures = 0
    for status in recent_statuses:
        if status not in UNSUCCESSFUL_CRON_STATUSES:
            break
        consecutive_failures += 1

    current = now or datetime.now(BEIJING_TZ)
    if current.tzinfo is None:
        current = current.replace(tzinfo=BEIJING_TZ)
    last_success = _parse_iso_datetime(last_success_at)
    success_age_hours = None
    if last_success is not None:
        success_age_hours = max(
            0.0, (current.astimezone(BEIJING_TZ) - last_success).total_seconds() / 3600
        )

    max_success_age_hours = CRON_SUCCESS_AGE_POLICIES.get(source_id)
    reasons: list[str] = []
    if consecutive_failures >= failure_threshold:
        reasons.append(
            f"连续失败 {consecutive_failures} 次（阈值 {failure_threshold}）"
        )
    if (
        max_success_age_hours is not None
        and success_age_hours is not None
        and success_age_hours > max_success_age_hours
    ):
        reasons.append(
            f"距上次成功 {success_age_hours:.1f} 小时"
            f"（阈值 {max_success_age_hours:g} 小时）"
        )

    if reasons:
        status = "alert"
    elif recent_statuses and recent_statuses[0] in UNSUCCESSFUL_CRON_STATUSES:
        status = "degraded"
    elif recent_statuses:
        status = "ok"
    else:
        status = "unknown"
    return {
        "status": status,
        "consecutive_failures": consecutive_failures,
        "last_success_at": last_success_at,
        "success_age_hours": (
            round(success_age_hours, 2) if success_age_hours is not None else None
        ),
        "policy": {
            "max_consecutive_failures": failure_threshold,
            "max_success_age_hours": max_success_age_hours,
        },
        "reasons": reasons,
    }


def _resolve_latest(
    ds: dict,
    primary: Optional[str],
    conn: Any,
) -> dict[str, Any]:
    """新表优先；老表仅回退。emo 双表取较新值，新表不齐时标注。"""
    fb = ds.get("fallback")
    # 非 dual：仅 primary 为空时查 fallback，避免 8 源各多 1 次 RDS。
    # dual（emo）：必须同时取较新，始终查 fallback。
    need_fallback = bool(fb) and (bool(ds.get("dual")) or not primary)
    fallback_val = _query_latest_date(fb[0], fb[1], conn) if need_fallback else None
    if ds.get("dual"):
        if primary and fallback_val:
            if _norm_ts(fallback_val) > _norm_ts(primary):
                return {
                    "value": fallback_val,
                    "origin": "fallback",
                    "table_used": fb[0],
                    "new_latest": primary,
                    "note": "new_incomplete",
                }
            return {
                "value": primary,
                "origin": "new",
                "table_used": ds["table"],
                "new_latest": primary,
                "note": None,
            }
        if primary:
            return {
                "value": primary,
                "origin": "new",
                "table_used": ds["table"],
                "new_latest": primary,
                "note": None,
            }
        if fallback_val:
            return {
                "value": fallback_val,
                "origin": "fallback",
                "table_used": fb[0],
                "new_latest": None,
                "note": "new_incomplete",
            }
        return {"value": None, "origin": None, "table_used": ds["table"], "new_latest": None, "note": None}
    if primary:
        return {
            "value": primary,
            "origin": "new",
            "table_used": ds["table"],
            "new_latest": primary,
            "note": None,
        }
    if fallback_val:
        return {
            "value": fallback_val,
            "origin": "fallback",
            "table_used": fb[0],
            "new_latest": None,
            "note": "fallback",
        }
    return {"value": None, "origin": None, "table_used": ds["table"], "new_latest": None, "note": None}


def _query_latest_dates(conn: Any) -> dict[str, dict[str, Any]]:
    """批量查数据源最新时间：新表优先，老表回退。

    A 股日线不走整表 MAX。港股红 K 等其余源仍按自己的表。
    """
    if not DATA_SOURCES:
        return {}

    plain = _plain_sources()
    result: dict[str, dict[str, Any]] = {}
    try:
        if plain:
            rows = conn.execute(_plain_latest_sql(plain)).fetchall()
            by_name = {
                str(row["name"]): str(row["d"]) if row["d"] else None for row in rows
            }
            result = {
                ds["name"]: _resolve_latest(ds, by_name.get(ds["name"]), conn)
                for ds in plain
            }
    except Exception:
        # 某个表缺失时 UNION 会整体失败；回落到逐表查询，保持旧行为。
        try:
            conn.rollback()
        except Exception:
            pass
        result = {
            ds["name"]: _resolve_latest(
                ds, _query_latest_date(ds["table"], ds["date_col"], conn), conn
            )
            for ds in plain
        }
    for ds in DATA_SOURCES:
        if ds.get("universe") == "a_share_listed_equity":
            result[ds["name"]] = _query_a_share_kline_meta(conn)
    return result


def _query_cron_status(
    conn: Any | None = None, *, now: Optional[datetime] = None
) -> list[dict]:
    """查所有 cron 任务及其最近执行状态、连续失败和最近成功。"""
    owns_conn = conn is None
    if conn is None:
        conn = get_connection()
    try:
        rows = conn.execute(
            "SELECT "
            "t.id, t.source_id, t.label, t.enabled, t.cron_expr, "
            "l.started_at AS last_run_at, "
            "l.finished_at AS last_finished_at, "
            "l.status AS last_status, "
            "l.error_msg AS last_error, "
            "(SELECT COALESCE(l3.finished_at, l3.started_at) "
            " FROM cron_logs l3 JOIN cron_tasks t3 ON t3.id = l3.task_id "
            " WHERE t3.source_id = t.source_id AND l3.status = 'success' "
            " ORDER BY l3.id DESC LIMIT 1) AS last_success_at "
            "FROM cron_tasks t "
            "LEFT JOIN cron_logs l ON l.id = ("
            "  SELECT l2.id FROM cron_logs l2 "
            "  WHERE l2.task_id = t.id "
            "  ORDER BY l2.id DESC LIMIT 1"
            ") "
            "ORDER BY t.id"
        ).fetchall()
        if not rows:
            return []

        result = []
        for row in rows:
            recent_rows = conn.execute(
                "SELECT l4.status FROM cron_logs l4 "
                "JOIN cron_tasks t4 ON t4.id = l4.task_id "
                "WHERE t4.source_id = ? AND l4.status IN ('success', 'failed', 'partial', 'skipped_config') "
                "ORDER BY l4.id DESC LIMIT ?",
                (row["source_id"], CRON_FAILURE_ALERT_THRESHOLD + 1),
            ).fetchall()
            recent_statuses = [str(item["status"]) for item in recent_rows]
            cron_health = _cron_health_snapshot(
                str(row["source_id"]),
                recent_statuses,
                row["last_success_at"],
                now=now,
            )
            entry = {
                "id": row["id"],
                "source_id": row["source_id"],
                "label": row["label"] or "",
                "enabled": bool(row["enabled"]),
                "cron_expr": row["cron_expr"],
                "last_run_at": row["last_run_at"],
                "last_finished_at": row["last_finished_at"],
                "last_status": row["last_status"] or "never",
                "last_error": (row["last_error"] or "")[:300] if row["last_error"] else None,
                "health": cron_health,
            }
            result.append(entry)
        return result
    except Exception:
        return []
    finally:
        if owns_conn:
            conn.close()


def _get_dashboard_cache(now_ts: float) -> Optional[dict]:
    cached = _DASHBOARD_CACHE.get("data")
    cache_ts = float(_DASHBOARD_CACHE.get("ts") or 0)
    if (
        _DASHBOARD_CACHE_TTL_SECONDS > 0
        and isinstance(cached, dict)
        and now_ts - cache_ts < _DASHBOARD_CACHE_TTL_SECONDS
    ):
        result = dict(cached)
        result["latency_ms"] = round((time.time() - now_ts) * 1000, 1)
        result["cache"] = {
            "hit": True,
            "age_seconds": round(now_ts - cache_ts, 1),
            "ttl_seconds": _DASHBOARD_CACHE_TTL_SECONDS,
        }
        return result
    return None


def _set_dashboard_cache(data: dict, ts: float) -> None:
    if _DASHBOARD_CACHE_TTL_SECONDS <= 0:
        return
    _DASHBOARD_CACHE["ts"] = ts
    _DASHBOARD_CACHE["data"] = dict(data)


def _build_warnings(
    sources: list[dict],
    cron_jobs: list[dict],
    endpoint_health: dict,
) -> list[str]:
    """汇总所有告警为一句话列表。"""
    warnings: list[str] = []

    # 数据源 stale
    for s in sources:
        if s["status"] == "stale" and s.get("lag_sessions") is not None:
            warnings.append(
                f"{s['label']}({s['name']}) 数据 stale: 最新 {s['latest_date']}，"
                f"最近开市日 {s.get('latest_open_day')}，"
                f"落后 {s['lag_sessions']} 个交易日"
            )
        elif s["status"] == "stale":
            warnings.append(
                f"{s['label']}({s['name']}) 数据 stale: 最新 {s['latest_date']}，"
                f"距今 {s['stale_days_actual']} 天"
            )
        elif s["status"] == "missing":
            warnings.append(f"{s['label']}({s['name']}) 无数据（表为空或不存在）")

    # cron 达到连续失败/成功超时阈值
    for cj in cron_jobs:
        health = cj.get("health") or {}
        if health.get("status") == "alert":
            warnings.append(
                f"cron [{cj['source_id']}] 停滞告警: "
                + "；".join(str(reason) for reason in health.get("reasons") or [])
                + (f"；{cj['last_error'][:80]}" if cj["last_error"] else "")
            )
        elif cj["last_status"] == "never" and cj["enabled"]:
            warnings.append(f"cron [{cj['source_id']}] 从未执行过")

    # 上游端点最近失败
    for source, snap in endpoint_health.items():
        if snap.get("status") == "fail":
            age = snap.get("age_seconds", 0)
            if age < 3600:  # 1 小时内的失败
                warnings.append(
                    f"上游 {source} 最近调用失败"
                    + (f": {snap.get('last_error', '')[:80]}" if snap.get("last_error") else "")
                )

    return warnings


# ============================================================================
#  端点
# ============================================================================

@router.get("/health")
def health_check():
    """200: 正常；503: 启动时有组件失败。"""
    try:
        from cron.scheduler import get_registration_health

        scheduler_registration = get_registration_health()
    except Exception as exc:  # noqa: BLE001 - health must remain callable
        scheduler_registration = {
            "status": "unavailable",
            "error": str(exc)[:300],
        }
    checks = {
        "api": True,
        "database": False,
        "startup": startup_status.get("ok", False),
        "scheduler_registration": scheduler_registration.get("status") != "degraded",
    }
    db_error = None
    try:
        with get_connection() as conn:
            conn.execute("SELECT 1").fetchone()
        checks["database"] = True
    except Exception as e:
        db_error = str(e)

    healthy = all(checks.values())
    result = {
        "status": "ok" if healthy else "degraded",
        "started_at": startup_status.get("started_at"),
        "checks": checks,
        "database_pool": get_connection_pool_status(),
        "startup_errors": startup_status.get("errors") or [],
        "scheduler_registration": scheduler_registration,
    }
    if db_error:
        result["db_error"] = db_error
    if not healthy:
        return JSONResponse(status_code=503, content=result)
    return result


@router.get("/health/dashboard")
def health_dashboard():
    """全量诊断看板：服务状态 + 数据源新鲜度 + cron 状态 + 上游健康 + 告警。"""
    t0 = time.time()
    cached = _get_dashboard_cache(t0)
    if cached is not None:
        return cached

    # 1. 服务基本信息
    started_at = startup_status.get("started_at")
    uptime_seconds = None
    if started_at:
        try:
            st = datetime.fromisoformat(started_at)
            uptime_seconds = round((datetime.now(BEIJING_TZ) - st).total_seconds())
        except Exception:
            pass

    try:
        from cron.scheduler import get_registration_health

        scheduler_registration = get_registration_health()
    except Exception as exc:  # noqa: BLE001 - dashboard must remain callable
        scheduler_registration = {
            "status": "unavailable",
            "error": str(exc)[:300],
        }

    service = {
        "status": "ok" if startup_status.get("ok") else "degraded",
        "started_at": started_at,
        "uptime_seconds": uptime_seconds,
        "database_pool": get_connection_pool_status(),
        "startup_errors": startup_status.get("errors") or [],
        "scheduler_registration": scheduler_registration,
    }

    db_check = False
    latest_by_source: dict[str, dict[str, Any]] = {}
    cron_jobs: list[dict] = []
    try:
        conn = get_connection()
        try:
            conn.execute("SELECT 1").fetchone()
            db_check = True
            latest_by_source = _query_latest_dates(conn)
            cron_jobs = _query_cron_status(conn)
        finally:
            conn.close()
    except Exception:
        db_check = False

    # 2. 数据源新鲜度（新表最新时间；老表仅回退）
    sources = []
    for ds in DATA_SOURCES:
        meta = latest_by_source.get(ds["name"]) or {}
        latest = meta.get("value")
        fmt = ds.get("date_fmt", "YYYY-MM-DD")
        sd = _stale_days(str(latest), fmt) if latest else -1
        threshold = ds.get("stale_days", STALE_THRESHOLD_DAYS)

        if ds.get("universe") == "a_share_listed_equity":
            status = classify_a_share_daily_readiness(
                latest=latest,
                latest_open=meta.get("latest_open_day"),
                lag_sessions=meta.get("lag_sessions"),
                natural_stale_days=sd,
                threshold=threshold,
            )
        elif latest is None:
            status = "missing"
        elif sd > threshold:
            status = "stale"
        else:
            status = "ok"

        entry = {
            "name": ds["name"],
            "label": ds["label"],
            "table": ds["table"],
            "table_used": meta.get("table_used") or ds["table"],
            "latest_date": latest,
            "origin": meta.get("origin"),
            "status": status,
            "stale_days_actual": sd if sd >= 0 else None,
            "stale_threshold_days": threshold,
        }
        if ds.get("universe") == "a_share_listed_equity":
            entry["universe"] = "a_share_listed_equity"
            entry["latest_open_day"] = meta.get("latest_open_day")
            entry["lag_sessions"] = meta.get("lag_sessions")
            entry["calendar"] = meta.get("calendar")
        if meta.get("new_latest") is not None:
            entry["new_latest"] = meta.get("new_latest")
        if meta.get("note"):
            entry["note"] = meta.get("note")
        sources.append(entry)

    # 4. 上游端点健康（来自 aspd_health 进程内快照）
    try:
        from clients.aspd_health import snapshot as aspd_snapshot
        endpoint_health = aspd_snapshot()
    except ImportError:
        endpoint_health = {}

    # 5. 汇总告警
    warnings = _build_warnings(sources, cron_jobs, endpoint_health)
    cron_alerts_by_source: dict[str, dict[str, Any]] = {}
    for job in cron_jobs:
        if (job.get("health") or {}).get("status") != "alert":
            continue
        source_id = str(job["source_id"])
        cron_alerts_by_source.setdefault(
            source_id,
            {
                "task_id": job["id"],
                "source_id": source_id,
                "label": job["label"],
                "last_run_at": job["last_run_at"],
                "last_error": job["last_error"],
                "health": job["health"],
            },
        )
    cron_alerts = list(cron_alerts_by_source.values())
    if scheduler_registration.get("status") == "degraded":
        warnings.append("scheduler cron 注册不完整")

    elapsed_ms = round((time.time() - t0) * 1000, 1)
    result = {
        "generated_at": datetime.now(BEIJING_TZ).strftime("%Y-%m-%dT%H:%M:%S+08:00"),
        "latency_ms": elapsed_ms,
        "service": service,
        "database": {"connected": db_check},
        "data_sources": sources,
        "cron_jobs": cron_jobs,
        "cron_alerts": cron_alerts,
        "endpoint_health": endpoint_health,
        "warnings": warnings,
        "warnings_count": len(warnings),
        "cache": {"hit": False, "ttl_seconds": _DASHBOARD_CACHE_TTL_SECONDS},
    }
    _set_dashboard_cache(result, t0)
    return result
