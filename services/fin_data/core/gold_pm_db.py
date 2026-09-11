# -*- coding: utf-8 -*-
"""贵金属快照 / ETF 持仓历史的读写（crawl 与 composite 端点共用）。

凭证走 core.db_config（.env），连接走 core.db.get_connection（pymysql）。
所有写入幂等：INSERT IGNORE / ON DUPLICATE KEY UPDATE。
"""

from __future__ import annotations

import logging
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from typing import Any, Iterable, Optional

log = logging.getLogger("fin-data.gold-pm-db")

BEIJING_TZ = timezone(timedelta(hours=8))

_BATCH = 500

SNAPSHOT_DAILY_FIELDS = (
    "gld_tons",
    "slv_tons",
    "dxy",
    "au_wh_kg",
    "ag_wh_kg",
)


def _num(value: Any) -> Optional[float]:
    if value is None:
        return None
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, (int, float)):
        if value != value:  # NaN
            return None
        return float(value)
    s = str(value).strip()
    if not s or s in {"-", "--", "None", "null"}:
        return None
    try:
        return float(s)
    except (TypeError, ValueError):
        return None


def to_iso_date(value: Any) -> Optional[str]:
    """把 DATE / datetime / YYYYMMDD / YYYY-MM-DD 归一成 YYYY-MM-DD。"""
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.strftime("%Y-%m-%d")
    if isinstance(value, date):
        return value.strftime("%Y-%m-%d")
    s = str(value).strip()
    if not s:
        return None
    if len(s) >= 10 and s[4:5] == "-" and s[7:8] == "-":
        return s[:10]
    digits = "".join(ch for ch in s if ch.isdigit())
    if len(digits) >= 8:
        return f"{digits[:4]}-{digits[4:6]}-{digits[6:8]}"
    for fmt in ("%d-%b-%Y", "%b %d, %Y", "%Y%m%d"):
        try:
            return datetime.strptime(s, fmt).strftime("%Y-%m-%d")
        except ValueError:
            continue
    return None


def to_yyyymmdd(value: Any) -> Optional[str]:
    iso = to_iso_date(value)
    return iso.replace("-", "") if iso else None


def _as_date(value: Any) -> Optional[date]:
    iso = to_iso_date(value)
    if not iso:
        return None
    try:
        return datetime.strptime(iso, "%Y-%m-%d").date()
    except ValueError:
        return None


def _now_naive() -> datetime:
    return datetime.now(BEIJING_TZ).replace(tzinfo=None)


def _get_conn():
    from core.db import get_connection

    return get_connection()


def _row_to_dict(row: Any) -> Optional[dict[str, Any]]:
    if row is None:
        return None
    if isinstance(row, dict):
        out = dict(row)
    else:
        out = {k: row[k] for k in row.keys()}
    for key, val in list(out.items()):
        if isinstance(val, Decimal):
            out[key] = float(val)
        elif isinstance(val, datetime):
            if key in {"trade_date", "cftc_as_of", "report_date"}:
                out[key] = val.strftime("%Y-%m-%d")
            else:
                out[key] = val.isoformat(sep=" ")
        elif isinstance(val, date):
            out[key] = val.strftime("%Y-%m-%d")
    return out


def warehouse_trade_date(warehouse: dict | None) -> Optional[str]:
    if not warehouse:
        return None
    au = warehouse.get("au") or {}
    ag = warehouse.get("ag") or {}
    return (
        to_iso_date(au.get("trade_date"))
        or to_iso_date(ag.get("trade_date"))
        or to_iso_date(warehouse.get("trade_date"))
    )


def resolve_snapshot_date(
    *,
    gld: dict | None = None,
    slv: dict | None = None,
    dxy: dict | None = None,
    warehouse: dict | None = None,
    override: str | None = None,
    observed_at: datetime | None = None,
) -> Optional[str]:
    """实时混合快照按北京时间观察日归档；ETF 的 as-of 单独写持仓历史。

    此日期不是各资产共同的交易日或收盘日。禁止用 --date 把现价回写旧日。
    """
    observed = observed_at or _now_naive()
    if observed.tzinfo is not None:
        observed = observed.astimezone(BEIJING_TZ)
    day = observed.date().isoformat()
    if override and to_iso_date(override) != day:
        raise ValueError("Live snapshot date must match its Beijing observation date")
    return day


def snapshot_is_fresh(trade_date: Any, *, grace_days: int = 1) -> bool:
    d = _as_date(trade_date)
    if d is None:
        return False
    today = datetime.now(BEIJING_TZ).date()
    return (today - d).days <= grace_days


def snapshot_daily_complete(row: dict | None) -> bool:
    if not row:
        return False
    return all(row.get(k) is not None for k in SNAPSHOT_DAILY_FIELDS)


def upsert_etf_holdings(rows: Iterable[dict[str, Any]]) -> int:
    """写入 ETF 持仓历史。INSERT IGNORE 幂等。返回尝试写入行数。"""
    payload: list[tuple] = []
    for raw in rows:
        trade_date = to_iso_date(raw.get("trade_date") or raw.get("date") or raw.get("as_of"))
        product = str(raw.get("product") or "").strip().upper()
        tons = _num(raw.get("tons"))
        if not trade_date or product not in {"GLD", "SLV"} or tons is None:
            continue
        payload.append(
            (
                trade_date,
                product,
                tons,
                _num(raw.get("change_tons")),
                _num(raw.get("ounces")),
                _num(raw.get("nav_usd")),
                str(raw.get("source") or "")[:64],
            )
        )
    if not payload:
        return 0
    sql = (
        "INSERT IGNORE INTO gold_etf_holdings_history "
        "(trade_date, product, tons, change_tons, ounces, nav_usd, source) "
        "VALUES (%s, %s, %s, %s, %s, %s, %s)"
    )
    conn = _get_conn()
    try:
        inserted = 0
        for i in range(0, len(payload), _BATCH):
            chunk = payload[i : i + _BATCH]
            cur = conn.executemany(sql, chunk)
            inserted += int(getattr(cur, "rowcount", 0) or 0)
        conn.commit()
        return inserted
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def get_prev_etf_tons(product: str, before_date: Any) -> Optional[float]:
    """查 product 在 before_date 之前最近一条 tons。"""
    iso = to_iso_date(before_date)
    product = str(product or "").strip().upper()
    if not iso or product not in {"GLD", "SLV"}:
        return None
    conn = _get_conn()
    try:
        row = conn.execute(
            "SELECT tons FROM gold_etf_holdings_history "
            "WHERE product = %s AND trade_date < %s "
            "ORDER BY trade_date DESC LIMIT 1",
            (product, iso),
        ).fetchone()
        if not row:
            return None
        return _num(row["tons"] if isinstance(row, dict) else row[0])
    except Exception as exc:
        log.warning("get_prev_etf_tons failed product=%s date=%s err=%s", product, iso, exc)
        return None
    finally:
        conn.close()


def get_etf_holding(product: str, trade_date: Any | None = None) -> Optional[dict[str, Any]]:
    product = str(product or "").strip().upper()
    if product not in {"GLD", "SLV"}:
        return None
    iso = to_iso_date(trade_date) if trade_date else None
    conn = _get_conn()
    try:
        if iso:
            row = conn.execute(
                "SELECT trade_date, product, tons, change_tons, ounces, nav_usd, source "
                "FROM gold_etf_holdings_history "
                "WHERE product = %s AND trade_date = %s",
                (product, iso),
            ).fetchone()
            if row:
                return _row_to_dict(row)
        row = conn.execute(
            "SELECT trade_date, product, tons, change_tons, ounces, nav_usd, source "
            "FROM gold_etf_holdings_history "
            "WHERE product = %s ORDER BY trade_date DESC LIMIT 1",
            (product,),
        ).fetchone()
        return _row_to_dict(row)
    except Exception as exc:
        log.warning("get_etf_holding failed product=%s date=%s err=%s", product, iso, exc)
        return None
    finally:
        conn.close()


def upsert_snapshot(row: dict[str, Any]) -> str:
    """按 trade_date upsert 每日快照，返回实际写入的 YYYY-MM-DD。"""
    trade_date = to_iso_date(row.get("trade_date"))
    if not trade_date:
        raise ValueError("gold_pm_daily_snapshot 缺少 trade_date")
    collected_at = row.get("collected_at") or _now_naive()
    if isinstance(collected_at, str):
        pass
    elif isinstance(collected_at, datetime):
        collected_at = collected_at.replace(tzinfo=None)
    else:
        collected_at = _now_naive()
    params = (
        trade_date,
        _num(row.get("gld_tons")),
        _num(row.get("gld_tons_chg")),
        _num(row.get("slv_tons")),
        _num(row.get("slv_tons_chg")),
        _num(row.get("dxy")),
        _num(row.get("dxy_pct_chg")),
        _num(row.get("au_wh_kg")),
        _num(row.get("au_wh_chg_kg")),
        _num(row.get("ag_wh_kg")),
        _num(row.get("ag_wh_chg_kg")),
        _num(row.get("cftc_gold_net")),
        to_iso_date(row.get("cftc_as_of")),
        collected_at,
        str(row.get("source") or "")[:64],
    )
    sql = """
        INSERT INTO gold_pm_daily_snapshot (
            trade_date, gld_tons, gld_tons_chg, slv_tons, slv_tons_chg,
            dxy, dxy_pct_chg, au_wh_kg, au_wh_chg_kg, ag_wh_kg, ag_wh_chg_kg,
            cftc_gold_net, cftc_as_of, collected_at, `source`
        ) VALUES (
            %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s
        )
        ON DUPLICATE KEY UPDATE
            gld_tons = COALESCE(VALUES(gld_tons), gld_tons),
            gld_tons_chg = COALESCE(VALUES(gld_tons_chg), gld_tons_chg),
            slv_tons = COALESCE(VALUES(slv_tons), slv_tons),
            slv_tons_chg = COALESCE(VALUES(slv_tons_chg), slv_tons_chg),
            dxy = COALESCE(VALUES(dxy), dxy),
            dxy_pct_chg = COALESCE(VALUES(dxy_pct_chg), dxy_pct_chg),
            au_wh_kg = COALESCE(VALUES(au_wh_kg), au_wh_kg),
            au_wh_chg_kg = COALESCE(VALUES(au_wh_chg_kg), au_wh_chg_kg),
            ag_wh_kg = COALESCE(VALUES(ag_wh_kg), ag_wh_kg),
            ag_wh_chg_kg = COALESCE(VALUES(ag_wh_chg_kg), ag_wh_chg_kg),
            cftc_gold_net = COALESCE(VALUES(cftc_gold_net), cftc_gold_net),
            cftc_as_of = COALESCE(VALUES(cftc_as_of), cftc_as_of),
            collected_at = VALUES(collected_at),
            `source` = VALUES(`source`)
    """
    conn = _get_conn()
    try:
        conn.execute(sql, params)
        conn.commit()
        return trade_date
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def persist_live_bundle(
    *,
    gld: dict | None = None,
    slv: dict | None = None,
    dxy: dict | None = None,
    warehouse: dict | None = None,
    cftc: dict | None = None,
    source: str = "gold-market-extra",
    override_date: str | None = None,
    observed_at: datetime | None = None,
) -> Optional[str]:
    """把一次实时抓取结果写入快照 + 当日 ETF 历史。失败由 caller 决定是否忽略。"""
    gld = gld or {}
    slv = slv or {}
    dxy = dxy or {}
    warehouse = warehouse or {}
    au = warehouse.get("au") or {}
    ag = warehouse.get("ag") or {}
    observed_at = observed_at or _now_naive()
    trade_date = resolve_snapshot_date(
        gld=gld,
        slv=slv,
        dxy=dxy,
        warehouse=warehouse,
        override=override_date,
        observed_at=observed_at,
    )
    if not trade_date:
        log.warning("persist_live_bundle skipped: no trade_date")
        return None

    etf_rows: list[dict[str, Any]] = []
    if gld.get("tons") is not None and to_iso_date(gld.get("date")):
        etf_rows.append(
            {
                "trade_date": gld.get("date"),
                "product": "GLD",
                "tons": gld.get("tons"),
                "change_tons": gld.get("change_tons"),
                "ounces": gld.get("ounces"),
                "nav_usd": gld.get("nav_usd"),
                "source": str(gld.get("source") or "SPDR")[:64],
            }
        )
    if slv.get("tons") is not None and to_iso_date(slv.get("as_of")):
        etf_rows.append(
            {
                "trade_date": slv.get("as_of"),
                "product": "SLV",
                "tons": slv.get("tons"),
                "change_tons": slv.get("change_tons"),
                "ounces": slv.get("ounces"),
                "nav_usd": slv.get("net_assets_usd"),
                "source": str(slv.get("source") or "iShares")[:64],
            }
        )
    if etf_rows:
        upsert_etf_holdings(etf_rows)

    snap = {
        "trade_date": trade_date,
        "collected_at": observed_at.astimezone(BEIJING_TZ).replace(tzinfo=None)
        if observed_at.tzinfo
        else observed_at,
        "gld_tons": gld.get("tons") if gld.get("available") is not False else None,
        "gld_tons_chg": gld.get("change_tons"),
        "slv_tons": slv.get("tons") if slv.get("available") is not False else None,
        "slv_tons_chg": slv.get("change_tons"),
        "dxy": dxy.get("value") if dxy.get("available") is not False else None,
        "dxy_pct_chg": dxy.get("change_pct"),
        "au_wh_kg": au.get("vol_kg") if au.get("available") else None,
        "au_wh_chg_kg": au.get("vol_chg_kg") if au.get("available") else None,
        "ag_wh_kg": ag.get("vol_kg") if ag.get("available") else None,
        "ag_wh_chg_kg": ag.get("vol_chg_kg") if ag.get("available") else None,
        "cftc_gold_net": (cftc or {}).get("noncomm_net"),
        "cftc_as_of": (cftc or {}).get("report_date") or (cftc or {}).get("cftc_as_of"),
        "source": source,
    }
    return upsert_snapshot(snap)


def get_latest_snapshot() -> Optional[dict[str, Any]]:
    conn = _get_conn()
    try:
        row = conn.execute(
            "SELECT trade_date, gld_tons, gld_tons_chg, slv_tons, slv_tons_chg, "
            "dxy, dxy_pct_chg, au_wh_kg, au_wh_chg_kg, ag_wh_kg, ag_wh_chg_kg, "
            "cftc_gold_net, cftc_as_of, collected_at, `source` "
            "FROM gold_pm_daily_snapshot ORDER BY trade_date DESC LIMIT 1"
        ).fetchone()
        return _row_to_dict(row)
    except Exception as exc:
        log.warning("get_latest_snapshot failed: %s", exc)
        return None
    finally:
        conn.close()


def get_latest_cftc() -> Optional[dict[str, Any]]:
    """最新非空 CFTC 净多（快照表）。"""
    conn = _get_conn()
    try:
        row = conn.execute(
            "SELECT cftc_gold_net, cftc_as_of, trade_date "
            "FROM gold_pm_daily_snapshot "
            "WHERE cftc_gold_net IS NOT NULL "
            "ORDER BY COALESCE(cftc_as_of, trade_date) DESC LIMIT 1"
        ).fetchone()
        return _row_to_dict(row)
    except Exception as exc:
        log.warning("get_latest_cftc failed: %s", exc)
        return None
    finally:
        conn.close()


def update_snapshot_cftc(noncomm_net: Any, report_date: Any, source: str = "cftc_socrata") -> None:
    """把 CFTC 最新一条回写到最近一行完整快照，不单独插稀疏行。"""
    net = _num(noncomm_net)
    as_of = to_iso_date(report_date)
    if net is None:
        return
    latest = get_latest_snapshot()
    if not latest or not latest.get("trade_date"):
        return
    upsert_snapshot(
        {
            "trade_date": latest["trade_date"],
            "cftc_gold_net": net,
            "cftc_as_of": as_of,
            "source": latest.get("source") or source,
        }
    )


COT_CREATE_SQL = """
CREATE TABLE IF NOT EXISTS `gold_cot_weekly` (
  `report_date` DATE NOT NULL,
  `noncomm_long` DECIMAL(14,2) NULL,
  `noncomm_short` DECIMAL(14,2) NULL,
  `noncomm_net` DECIMAL(14,2) NULL,
  `open_interest` DECIMAL(14,2) NULL,
  `net_pct_in_window` DECIMAL(6,2) NULL,
  `weekly_net_change` DECIMAL(14,2) NULL,
  `window_samples` INT NULL,
  `source` VARCHAR(64) NOT NULL DEFAULT 'socrata',
  `updated_at` DATETIME NOT NULL,
  PRIMARY KEY (`report_date`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='COMEX 黄金 CFTC COT 周持仓历史'
"""


def init_cot_table() -> None:
    """幂等建表。走裸 pymysql，避开 _adapt_sql 把 DATE 类型误加成 `DATE`。"""
    import pymysql
    import pymysql.cursors

    from core.db_config import (
        DB_CHARSET,
        DB_HOST,
        DB_NAME,
        DB_PASSWORD,
        DB_PORT,
        DB_USER,
    )
    from core.db_connection import get_connection

    raw = get_connection(
        host=DB_HOST,
        port=DB_PORT,
        user=DB_USER,
        password=DB_PASSWORD,
        database=DB_NAME,
        charset=DB_CHARSET,
        cursorclass=pymysql.cursors.DictCursor,
        autocommit=False,
        connect_timeout=15,
        read_timeout=60,
        write_timeout=60,
    )
    try:
        cur = raw.cursor()
        cur.execute(COT_CREATE_SQL)
        raw.commit()
    except Exception:
        raw.rollback()
        raise
    finally:
        raw.close()


def upsert_cot_weekly(rows: Iterable[dict[str, Any]]) -> int:
    """写入 COT 周序列。ON DUPLICATE KEY UPDATE 幂等。返回尝试写入行数。"""
    payload: list[tuple] = []
    now = _now_naive()
    for raw in rows:
        report_date = to_iso_date(raw.get("report_date"))
        if not report_date:
            continue
        payload.append(
            (
                report_date,
                _num(raw.get("noncomm_long")),
                _num(raw.get("noncomm_short")),
                _num(raw.get("noncomm_net")),
                _num(raw.get("open_interest")),
                _num(raw.get("net_pct_in_window")),
                _num(raw.get("weekly_net_change")),
                int(raw["window_samples"]) if raw.get("window_samples") is not None else None,
                str(raw.get("source") or "socrata")[:64],
                now,
            )
        )
    if not payload:
        return 0
    sql = """
        INSERT INTO gold_cot_weekly (
            report_date, noncomm_long, noncomm_short, noncomm_net, open_interest,
            net_pct_in_window, weekly_net_change, window_samples, source, updated_at
        ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
        ON DUPLICATE KEY UPDATE
            noncomm_long = COALESCE(VALUES(noncomm_long), noncomm_long),
            noncomm_short = COALESCE(VALUES(noncomm_short), noncomm_short),
            noncomm_net = COALESCE(VALUES(noncomm_net), noncomm_net),
            open_interest = COALESCE(VALUES(open_interest), open_interest),
            net_pct_in_window = COALESCE(VALUES(net_pct_in_window), net_pct_in_window),
            weekly_net_change = COALESCE(VALUES(weekly_net_change), weekly_net_change),
            window_samples = COALESCE(VALUES(window_samples), window_samples),
            source = VALUES(source),
            updated_at = VALUES(updated_at)
    """
    conn = _get_conn()
    try:
        affected = 0
        for i in range(0, len(payload), _BATCH):
            chunk = payload[i : i + _BATCH]
            cur = conn.executemany(sql, chunk)
            affected += int(getattr(cur, "rowcount", 0) or 0)
        conn.commit()
        return affected
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def get_cot_series(days: int = 1100) -> list[dict[str, Any]]:
    """按 report_date 升序返回窗口内完整序列，供分位 / 周变计算。"""
    days = max(int(days or 1100), 1)
    cutoff = (datetime.now(BEIJING_TZ).date() - timedelta(days=days)).strftime("%Y-%m-%d")
    conn = _get_conn()
    try:
        rows = conn.execute(
            "SELECT report_date, noncomm_long, noncomm_short, noncomm_net, "
            "open_interest, net_pct_in_window, weekly_net_change, window_samples, "
            "source, updated_at "
            "FROM gold_cot_weekly WHERE report_date >= %s "
            "ORDER BY report_date ASC",
            (cutoff,),
        ).fetchall()
        out: list[dict[str, Any]] = []
        for row in rows or []:
            item = _row_to_dict(row)
            if item:
                out.append(item)
        return out
    except Exception as exc:
        log.warning("get_cot_series failed days=%s err=%s", days, exc)
        return []
    finally:
        conn.close()


def get_latest_cot() -> Optional[dict[str, Any]]:
    conn = _get_conn()
    try:
        row = conn.execute(
            "SELECT report_date, noncomm_long, noncomm_short, noncomm_net, "
            "open_interest, net_pct_in_window, weekly_net_change, window_samples, "
            "source, updated_at "
            "FROM gold_cot_weekly ORDER BY report_date DESC LIMIT 1"
        ).fetchone()
        return _row_to_dict(row)
    except Exception as exc:
        log.warning("get_latest_cot failed: %s", exc)
        return None
    finally:
        conn.close()


def count_cot() -> int:
    conn = _get_conn()
    try:
        row = conn.execute("SELECT COUNT(*) AS n FROM gold_cot_weekly").fetchone()
        if not row:
            return 0
        return int(row["n"] if isinstance(row, dict) else row[0])
    except Exception as exc:
        log.warning("count_cot failed: %s", exc)
        return 0
    finally:
        conn.close()


def get_etf_history(product: str, days: int = 90) -> list[dict[str, Any]]:
    """product=GLD/SLV，按 trade_date 升序返回最近 days 条持仓。"""
    product = str(product or "").strip().upper()
    days = max(1, min(int(days or 90), 500))
    if product not in {"GLD", "SLV"}:
        return []
    conn = _get_conn()
    try:
        rows = conn.execute(
            "SELECT trade_date, tons, change_tons "
            "FROM gold_etf_holdings_history "
            "WHERE product = %s "
            "ORDER BY trade_date DESC LIMIT %s",
            (product, days),
        ).fetchall()
        rows = list(reversed(list(rows or [])))
        out: list[dict[str, Any]] = []
        for row in rows or []:
            item = _row_to_dict(row)
            if item:
                out.append(item)
        return out
    except Exception as exc:
        log.warning("get_etf_history failed product=%s days=%s err=%s", product, days, exc)
        return []
    finally:
        conn.close()


def holdings_stats() -> dict[str, Any]:
    conn = _get_conn()
    try:
        row = conn.execute(
            "SELECT COUNT(*) AS n, MAX(trade_date) AS max_date, "
            "SUM(product = 'GLD') AS gld_n, SUM(product = 'SLV') AS slv_n "
            "FROM gold_etf_holdings_history"
        ).fetchone()
        return _row_to_dict(row) or {"n": 0, "max_date": None, "gld_n": 0, "slv_n": 0}
    finally:
        conn.close()
