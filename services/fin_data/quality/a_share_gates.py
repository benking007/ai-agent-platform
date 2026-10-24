#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""A 股日频 P1 硬门：daily_basic 列完整性 + 三表 mirror_only。

只读查库。写路径（incremental / 21:00 sink）用列完整性决定是否 fail-loud；
晚间 quality runner 同时跑这两项。不改读开关，不推进水位。

ps_ttm 已知上游会空大约几十行，只 warn，不单独把整天打成 FAILED。
close / turnover_rate_f（以及已存在的 source 列）低于 0.99 才硬失败。
"""

from __future__ import annotations

import logging
from datetime import date, datetime
from typing import Any, Callable, Optional

from core.db_connection import get_connection
from core.symbol_utils import a_share_listed_equity_sql

logger = logging.getLogger("fin-data.quality.a_share_gates")

HARD_FIELDS = ("close", "turnover_rate_f")
SOURCE_FIELD = "source"
WARN_FIELDS = ("ps_ttm",)
DEFAULT_HARD_THRESHOLD = 0.99
DEFAULT_WARN_THRESHOLD = 0.99
DEFAULT_FULL_DAY_MIRROR_N = 5000
EQUITY_UNIVERSE = "a_share_listed_equity"

TRIAD: dict[str, tuple[str, str]] = {
    "kline": ("mirror_a_daily", "market_daily_kline"),
    "basic": ("mirror_a_daily_basic", "market_daily_basic"),
    "adj": ("mirror_adj_factor", "market_adj_factor"),
}

ConnectionFactory = Callable[[], Any]


def to_iso_trade_date(raw: Any) -> str:
    if raw is None:
        raise ValueError("日期为空")
    if isinstance(raw, datetime):
        return raw.strftime("%Y-%m-%d")
    if isinstance(raw, date):
        return raw.isoformat()
    text = str(raw).strip()
    if len(text) == 10 and text[4] == "-":
        return text[:10]
    compact = text.replace("-", "")
    if len(compact) == 8 and compact.isdigit():
        return f"{compact[:4]}-{compact[4:6]}-{compact[6:8]}"
    raise ValueError(f"无法解析日期: {raw!r}")


def to_compact_trade_date(raw: Any) -> str:
    iso = to_iso_trade_date(raw)
    return iso.replace("-", "")


def _row_get(row: Any, key: str, index: int = 0) -> Any:
    if row is None:
        return None
    if isinstance(row, dict) or hasattr(row, "keys"):
        try:
            return row[key]
        except (KeyError, IndexError):
            pass
    try:
        return row[index]
    except (KeyError, IndexError, TypeError):
        return None


def _rate(non_null: int, total: int) -> Optional[float]:
    if total <= 0:
        return None
    return non_null / total


def score_column_rates(
    counts: dict[str, int],
    *,
    hard_fields: tuple[str, ...] = HARD_FIELDS,
    warn_fields: tuple[str, ...] = WARN_FIELDS,
    hard_threshold: float = DEFAULT_HARD_THRESHOLD,
    warn_threshold: float = DEFAULT_WARN_THRESHOLD,
) -> dict[str, Any]:
    """纯函数：根据非空计数打分。不碰库。

    ``ps_ttm`` 默认只在 ``warn_fields`` 里。即使低于阈值也不把整天打成
    hard_fail，避免已知的上游空值单独挡住水位。
    """
    total = int(counts.get("n") or 0)
    rates: dict[str, Optional[float]] = {}
    hard_failures: list[str] = []
    warnings: list[str] = []
    for field in (*hard_fields, *warn_fields):
        nn_key = f"{field}_nn"
        if nn_key not in counts:
            continue
        rate = _rate(int(counts[nn_key] or 0), total)
        rates[field] = None if rate is None else round(rate, 6)
        if rate is None:
            continue
        if field in hard_fields and rate < hard_threshold:
            hard_failures.append(field)
        elif field in warn_fields and rate < warn_threshold:
            warnings.append(field)

    if total <= 0:
        result = "fail"
        hard_fail = True
    elif hard_failures:
        result = "fail"
        hard_fail = True
    elif warnings:
        result = "warn"
        hard_fail = False
    else:
        result = "pass"
        hard_fail = False

    numeric_rates = [value for value in rates.values() if value is not None]
    score = round(min(numeric_rates) * 100.0, 4) if numeric_rates else 0.0
    if total <= 0:
        score = 0.0
    message = (
        f"daily_basic_columns: trade_date={counts.get('trade_date') or ''} "
        f"n={total} "
        + " ".join(
            f"{name}={rates[name] if rates[name] is not None else 'n/a'}"
            for name in rates
        )
        + f" hard_threshold={hard_threshold} hard_fail={int(hard_fail)}"
    )
    return {
        "result": result,
        "hard_fail": hard_fail,
        "score": score,
        "n": total,
        "rates": rates,
        "hard_failures": hard_failures,
        "warnings": warnings,
        "hard_fields": list(hard_fields),
        "warn_fields": list(warn_fields),
        "hard_threshold": hard_threshold,
        "warn_threshold": warn_threshold,
        "message": message,
        "ps_ttm_policy": "warn_only",
    }


def _has_column(conn: Any, table: str, column: str) -> bool:
    cur = conn.cursor() if hasattr(conn, "cursor") else conn
    try:
        cur.execute(f"SELECT `{column}` FROM `{table}` LIMIT 0")
        return True
    except Exception:
        try:
            if hasattr(conn, "rollback"):
                conn.rollback()
        except Exception:
            pass
        return False


def assess_daily_basic_columns(
    conn: Any,
    trade_date: str,
    *,
    hard_threshold: float = DEFAULT_HARD_THRESHOLD,
    warn_threshold: float = DEFAULT_WARN_THRESHOLD,
) -> dict[str, Any]:
    """统计某日沪深京个股 ``market_daily_basic`` 关键列非空率。"""
    iso = to_iso_trade_date(trade_date)
    include_source = _has_column(conn, "market_daily_basic", SOURCE_FIELD)
    hard_fields = HARD_FIELDS + ((SOURCE_FIELD,) if include_source else ())
    equity = a_share_listed_equity_sql("i")
    pieces = [
        "COUNT(*) AS n",
        "SUM(CASE WHEN mk.`close` IS NOT NULL THEN 1 ELSE 0 END) AS close_nn",
        "SUM(CASE WHEN mk.`ps_ttm` IS NOT NULL THEN 1 ELSE 0 END) AS ps_ttm_nn",
        "SUM(CASE WHEN mk.`turnover_rate_f` IS NOT NULL THEN 1 ELSE 0 END) "
        "AS turnover_rate_f_nn",
    ]
    if include_source:
        pieces.append(
            "SUM(CASE WHEN mk.`source` IS NOT NULL THEN 1 ELSE 0 END) AS source_nn"
        )
    sql = (
        f"SELECT {', '.join(pieces)} "
        "FROM `market_daily_basic` mk "
        "JOIN `core_instruments` i ON i.id = mk.instrument_id "
        f"WHERE mk.trade_date = %s AND {equity}"
    )
    cur = conn.cursor() if hasattr(conn, "cursor") else conn
    cur.execute(sql, (iso,))
    row = cur.fetchone() or {}
    counts = {
        "trade_date": iso,
        "n": int(_row_get(row, "n") or 0),
        "close_nn": int(_row_get(row, "close_nn", 1) or 0),
        "ps_ttm_nn": int(_row_get(row, "ps_ttm_nn", 2) or 0),
        "turnover_rate_f_nn": int(_row_get(row, "turnover_rate_f_nn", 3) or 0),
    }
    if include_source:
        counts["source_nn"] = int(_row_get(row, "source_nn", 4) or 0)
    verdict = score_column_rates(
        counts,
        hard_fields=hard_fields,
        warn_fields=WARN_FIELDS,
        hard_threshold=hard_threshold,
        warn_threshold=warn_threshold,
    )
    verdict["trade_date"] = iso
    verdict["universe"] = EQUITY_UNIVERSE
    verdict["source_tracked"] = include_source
    verdict["counts"] = counts
    if verdict["hard_fail"]:
        logger.error("alert=daily_basic_columns %s watermark_advanced=0", verdict["message"])
    elif verdict["result"] == "warn":
        logger.warning(
            "daily_basic_columns warn-only (ps_ttm sparse is expected) %s",
            verdict["message"],
        )
    else:
        logger.info("%s", verdict["message"])
    return verdict


def evaluate_daily_basic_column_gate(
    trade_date: str,
    *,
    connection_factory: Optional[ConnectionFactory] = None,
    hard_threshold: float = DEFAULT_HARD_THRESHOLD,
    warn_threshold: float = DEFAULT_WARN_THRESHOLD,
) -> dict[str, Any]:
    """写路径用：自己开关连接。查库失败也 hard_fail，避免静默跳过。"""
    factory = connection_factory or get_connection
    conn = None
    try:
        conn = factory()
        return assess_daily_basic_columns(
            conn,
            trade_date,
            hard_threshold=hard_threshold,
            warn_threshold=warn_threshold,
        )
    except Exception as ex:  # noqa: BLE001 - 门禁查失败必须 fail-loud
        logger.exception("daily_basic_columns gate query failed: %s", ex)
        iso = to_iso_trade_date(trade_date)
        return {
            "result": "fail",
            "hard_fail": True,
            "score": 0.0,
            "n": 0,
            "rates": {},
            "hard_failures": ["query"],
            "warnings": [],
            "hard_fields": list(HARD_FIELDS),
            "warn_fields": list(WARN_FIELDS),
            "hard_threshold": hard_threshold,
            "warn_threshold": warn_threshold,
            "message": f"daily_basic_columns: trade_date={iso} query_failed={ex}",
            "ps_ttm_policy": "warn_only",
            "trade_date": iso,
            "universe": EQUITY_UNIVERSE,
            "source_tracked": False,
            "counts": {"trade_date": iso, "n": 0},
            "error": str(ex)[:400],
        }
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass


def apply_column_gate_to_pull(pull: dict[str, Any], verdict: dict[str, Any]) -> dict[str, Any]:
    """21:00 / a_eod_bundle 拉取结果：列完整性硬失败时改成 canonical failed。"""
    if not verdict.get("hard_fail"):
        if verdict.get("result") == "warn":
            pull = dict(pull)
            pull["daily_basic_columns"] = verdict
        return pull
    updated = dict(pull)
    updated["canonical_status"] = "failed"
    updated["status"] = "fail:daily_basic_columns"
    updated["daily_basic_columns"] = verdict
    return updated


def assess_a_share_mirror_only(
    conn: Any,
    trade_date: str,
    *,
    full_day_min: int = DEFAULT_FULL_DAY_MIRROR_N,
) -> dict[str, Any]:
    """三表 mirror_only。只在 mirror 当日像全日（约 >=5000）时硬失败。

    10 月以后 mirror 经常只剩几十行，那种稀疏日不算全日样本，不 fail。
    """
    iso = to_iso_trade_date(trade_date)
    compact = to_compact_trade_date(trade_date)
    equity = a_share_listed_equity_sql("i")
    datasets: dict[str, dict[str, Any]] = {}
    hard_failures: list[str] = []
    warnings: list[str] = []
    cur = conn.cursor() if hasattr(conn, "cursor") else conn

    for kind, (mirror, market) in TRIAD.items():
        item: dict[str, Any] = {
            "kind": kind,
            "mirror": mirror,
            "market": market,
            "mirror_n": 0,
            "market_n": 0,
            "mirror_only": 0,
            "full_day": False,
        }
        try:
            cur.execute(
                f"SELECT COUNT(DISTINCT m.ts_code) AS c FROM `{mirror}` m "
                "JOIN `core_instruments` i ON i.symbol = m.ts_code "
                f"WHERE m.trade_date = %s AND {equity}",
                (compact,),
            )
            item["mirror_n"] = int(_row_get(cur.fetchone(), "c") or 0)
            cur.execute(
                f"SELECT COUNT(DISTINCT mk.instrument_id) AS c FROM `{market}` mk "
                "JOIN `core_instruments` i ON i.id = mk.instrument_id "
                f"WHERE mk.trade_date = %s AND {equity}",
                (iso,),
            )
            item["market_n"] = int(_row_get(cur.fetchone(), "c") or 0)
            cur.execute(
                f"SELECT COUNT(*) AS c FROM `{mirror}` m "
                "JOIN `core_instruments` i ON i.symbol = m.ts_code "
                f"LEFT JOIN `{market}` mk ON mk.instrument_id = i.id "
                "AND mk.trade_date = %s "
                f"WHERE m.trade_date = %s AND {equity} AND mk.instrument_id IS NULL",
                (iso, compact),
            )
            item["mirror_only"] = int(_row_get(cur.fetchone(), "c") or 0)
        except Exception as ex:  # noqa: BLE001 - 缺表记 warn，不把巡检整轮打崩
            try:
                if hasattr(conn, "rollback"):
                    conn.rollback()
            except Exception:
                pass
            item["error"] = str(ex)[:400]
            warnings.append(kind)
            datasets[kind] = item
            continue
        item["full_day"] = item["mirror_n"] >= full_day_min
        if item["full_day"] and item["mirror_only"] > 0:
            hard_failures.append(kind)
        datasets[kind] = item

    if hard_failures:
        result = "fail"
        hard_fail = True
        score = 0.0
    elif warnings:
        result = "warn"
        hard_fail = False
        score = 80.0
    elif any(item.get("full_day") for item in datasets.values()):
        result = "pass"
        hard_fail = False
        score = 100.0
    else:
        # 稀疏 mirror（国庆后常见）不是全日样本，不当硬失败。
        result = "pass"
        hard_fail = False
        score = 100.0

    message = (
        f"a_share_mirror_only: trade_date={iso} "
        + " ".join(
            f"{kind}(mirror={item.get('mirror_n')} market={item.get('market_n')} "
            f"only={item.get('mirror_only')})"
            for kind, item in datasets.items()
        )
        + f" full_day_min={full_day_min} hard_fail={int(hard_fail)}"
    )
    if hard_fail:
        logger.error("alert=a_share_mirror_only %s", message)
    elif result == "warn":
        logger.warning("%s", message)
    else:
        logger.info("%s", message)
    return {
        "result": result,
        "hard_fail": hard_fail,
        "score": score,
        "trade_date": iso,
        "compact_trade_date": compact,
        "full_day_min": full_day_min,
        "datasets": datasets,
        "hard_failures": hard_failures,
        "warnings": warnings,
        "universe": EQUITY_UNIVERSE,
        "message": message,
        "sparse_mirror_policy": "pass_unless_full_day",
    }
