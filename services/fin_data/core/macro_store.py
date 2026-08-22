# -*- coding: utf-8 -*-
"""宏观看板数据层：FRED 拉取 + 中国汇聚 + 幂等 upsert + 读库。

采集器与端点共用。失败如实返回，不伪造。修订时覆盖 value，
revision 标「修正值」，reported_at 更新为本次写入时间。
"""

from __future__ import annotations

import csv
import io
import logging
import os
from calendar import monthrange
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from typing import Any, Iterable

import httpx

import core.db_config  # noqa: F401 — 确保 .env 已注入（含 FRED_API_KEY）

log = logging.getLogger("fin-data.macro-store")

BJ_TZ = timezone(timedelta(hours=8))
FRED_API = "https://api.stlouisfed.org/fred/series/observations"
FRED_CSV = "https://fred.stlouisfed.org/graph/fredgraph.csv"
DEFAULT_START = "2015-01-01"

# (indicator, series_id, freq, transform, unit, optional)
# freq: m=monthly / q=quarterly / d=daily / w=weekly
# transform: raw / yoy / mom / chg / month_end
# optional=True：拉取失败只记 note，不视为硬失败
US_SERIES: list[tuple[str, str, str, str, str, bool]] = [
    ("gdp_qoq_ann", "A191RL1Q225SBEA", "q", "raw", "%", False),
    ("gdp_yoy", "A191RO1Q156NBEA", "q", "raw", "%", False),
    ("cpi_yoy", "CPIAUCSL", "m", "yoy", "%", False),
    ("core_cpi_yoy", "CPILFESL", "m", "yoy", "%", False),
    ("pce_yoy", "PCEPI", "m", "yoy", "%", False),
    ("core_pce_yoy", "PCEPILFE", "m", "yoy", "%", False),
    ("ppi_yoy", "PPIFIS", "m", "yoy", "%", False),
    ("nfp", "PAYEMS", "m", "chg", "千人", False),
    ("unemp_rate", "UNRATE", "m", "raw", "%", False),
    ("labor_force_part", "CIVPART", "m", "raw", "%", False),
    ("avg_hourly_yoy", "AHETPI", "m", "yoy", "%", False),
    ("ffr_target", "DFF", "d", "month_end", "%", False),
    ("fed_balance_sheet", "WALCL", "w", "month_end", "百万美元", False),
    ("ism_mfg", "NAPM", "m", "raw", "指数", True),
    ("ism_nfm", "NMFBAI", "m", "raw", "指数", True),
    ("retail_sales_mom", "RSAFS", "m", "mom", "%", False),
    ("industrial_prod_yoy", "INDPRO", "m", "yoy", "%", False),
    ("umich_sentiment", "UMCSENT", "m", "raw", "指数", False),
    ("t10y2y", "T10Y2Y", "d", "month_end", "pp", False),
]

BOND_MACRO_MAP = {
    "cpi": ("cpi_yoy", "%"),
    "ppi": ("ppi_yoy", "%"),
    "iavg": ("iavg_yoy", "%"),
    "retail": ("retail_yoy", "%"),
    "fai": ("fai_yoy", "%"),
    "m1": ("m1_yoy", "%"),
}


def _now() -> datetime:
    return datetime.now(BJ_TZ).replace(tzinfo=None)


def _as_float(v: Any) -> float | None:
    if v is None or v == "" or v == ".":
        return None
    if isinstance(v, Decimal):
        return float(v)
    try:
        n = float(v)
    except (TypeError, ValueError):
        return None
    if n != n:  # NaN
        return None
    return n


def _as_date(v: Any) -> date | None:
    if v is None:
        return None
    if isinstance(v, datetime):
        return v.date()
    if isinstance(v, date):
        return v
    s = str(v).strip()
    if not s:
        return None
    if len(s) >= 10 and s[4] == "-":
        try:
            return date.fromisoformat(s[:10])
        except ValueError:
            return None
    if len(s) == 8 and s.isdigit():
        try:
            return date(int(s[:4]), int(s[4:6]), int(s[6:8]))
        except ValueError:
            return None
    if len(s) == 6 and s.isdigit():
        try:
            return date(int(s[:4]), int(s[4:6]), 1)
        except ValueError:
            return None
    return None


def _quarter_start(q: str) -> date | None:
    s = str(q or "").strip().upper().replace("-", "")
    if len(s) >= 6 and s[4] == "Q" and s[5] in "1234":
        year = int(s[:4])
        qi = int(s[5])
        return date(year, (qi - 1) * 3 + 1, 1)
    return None


def _month_end(d: date) -> date:
    return date(d.year, d.month, monthrange(d.year, d.month)[1])


def _fred_key() -> str:
    return (os.environ.get("FRED_API_KEY") or "").strip()


def fetch_fred_raw(series_id: str, start: str = DEFAULT_START) -> tuple[list[tuple[date, float]], str]:
    """返回 [(obs_date, value), source_note]。失败抛错。"""
    key = _fred_key()
    if key:
        try:
            return _fetch_fred_api(series_id, start, key), "FRED"
        except Exception as exc:  # noqa: BLE001
            log.warning("FRED API fail series=%s err=%s；降级 fredgraph.csv", series_id, exc)
    pts = _fetch_fred_csv(series_id, start)
    return pts, "fredgraph.csv"


def _fetch_fred_api(series_id: str, start: str, key: str) -> list[tuple[date, float]]:
    with httpx.Client(timeout=30.0) as client:
        resp = client.get(
            FRED_API,
            params={
                "series_id": series_id,
                "api_key": key,
                "file_type": "json",
                "observation_start": start,
                "sort_order": "asc",
            },
        )
        resp.raise_for_status()
        payload = resp.json()
    obs = payload.get("observations") if isinstance(payload, dict) else None
    if not isinstance(obs, list) or not obs:
        raise RuntimeError(f"FRED API 空观测 series={series_id}")
    out: list[tuple[date, float]] = []
    for row in obs:
        if not isinstance(row, dict):
            continue
        d = _as_date(row.get("date"))
        v = _as_float(row.get("value"))
        if d is not None and v is not None:
            out.append((d, v))
    if not out:
        raise RuntimeError(f"FRED API 无有效点 series={series_id}")
    return out


def _fetch_fred_csv(series_id: str, start: str) -> list[tuple[date, float]]:
    url = f"{FRED_CSV}?id={series_id}&cosd={start}"
    with httpx.Client(timeout=30.0, follow_redirects=True) as client:
        resp = client.get(url, headers={"User-Agent": "fin-data-macro/1.0"})
        resp.raise_for_status()
        text = resp.text
    if "DATE" not in text[:80] and "observation_date" not in text[:80]:
        raise RuntimeError(f"fredgraph.csv 非 CSV series={series_id}")
    reader = csv.DictReader(io.StringIO(text))
    out: list[tuple[date, float]] = []
    for row in reader:
        if not row:
            continue
        raw_d = row.get("DATE") or row.get("observation_date") or next(iter(row.values()), None)
        # value 列通常是 series_id
        raw_v = row.get(series_id) or row.get(series_id.upper())
        if raw_v is None:
            keys = [k for k in row.keys() if k and k.upper() not in {"DATE", "OBSERVATION_DATE"}]
            raw_v = row.get(keys[0]) if keys else None
        d = _as_date(raw_d)
        v = _as_float(raw_v)
        if d is not None and v is not None:
            out.append((d, v))
    if not out:
        raise RuntimeError(f"fredgraph.csv 无有效点 series={series_id}")
    return out


def _month_end_series(points: list[tuple[date, float]]) -> list[tuple[date, float]]:
    buckets: dict[tuple[int, int], tuple[date, float]] = {}
    for d, v in points:
        buckets[(d.year, d.month)] = (d, v)
    out = [(_month_end(d), v) for (_ym, (d, v)) in sorted(buckets.items())]
    return out


def _apply_transform(
    points: list[tuple[date, float]], freq: str, transform: str
) -> list[tuple[date, float]]:
    if transform == "month_end":
        return _month_end_series(points)
    pts = list(points)
    if transform == "raw":
        if freq in ("d", "w"):
            return _month_end_series(pts)
        return pts
    if transform == "chg":
        out: list[tuple[date, float]] = []
        for i in range(1, len(pts)):
            out.append((pts[i][0], pts[i][1] - pts[i - 1][1]))
        return out
    if transform == "mom":
        out = []
        for i in range(1, len(pts)):
            prev = pts[i - 1][1]
            if prev == 0:
                continue
            out.append((pts[i][0], (pts[i][1] / prev - 1.0) * 100.0))
        return out
    if transform == "yoy":
        lag = 4 if freq == "q" else 12
        out = []
        for i in range(lag, len(pts)):
            prev = pts[i - lag][1]
            if prev == 0:
                continue
            out.append((pts[i][0], (pts[i][1] / prev - 1.0) * 100.0))
        return out
    return pts


def upsert_rows(
    table: str,
    rows: Iterable[tuple[str, date, float, str, str]],
) -> int:
    """rows: (indicator, obs_date, value, unit, source)。返回写入行数。"""
    if table not in {"us_macro_monthly", "cn_macro_monthly"}:
        raise ValueError(table)
    items = [(ind, d, float(v), (unit or "")[:8], (src or "")[:32]) for ind, d, v, unit, src in rows]
    if not items:
        return 0
    from core.db import get_connection

    now = _now()
    sql = (
        f"INSERT INTO {table} "
        "(`indicator`, `obs_date`, `value`, `unit`, `source`, `revision`, `reported_at`, `collected_at`) "
        "VALUES (%s, %s, %s, %s, %s, %s, %s, %s) "
        "ON DUPLICATE KEY UPDATE "
        "`revision`=IF(ABS(`value`-VALUES(`value`))>0.00005, '修正值', `revision`), "
        "`reported_at`=IF(ABS(`value`-VALUES(`value`))>0.00005, VALUES(`reported_at`), `reported_at`), "
        "`value`=VALUES(`value`), "
        "`unit`=VALUES(`unit`), "
        "`source`=VALUES(`source`), "
        "`collected_at`=VALUES(`collected_at`)"
    )
    conn = get_connection()
    n = 0
    try:
        for ind, d, v, unit, src in items:
            conn.execute(sql, (ind[:32], d, v, unit, src, "初值", now, now))
            n += 1
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()
    return n


def read_series(table: str, indicator: str, limit: int = 240) -> list[dict[str, Any]]:
    if table not in {"us_macro_monthly", "cn_macro_monthly"}:
        return []
    try:
        from core.db import get_connection

        conn = get_connection()
        try:
            rows = conn.execute(
                f"SELECT indicator, obs_date, value, unit, source, revision, reported_at, collected_at "
                f"FROM {table} WHERE indicator=%s ORDER BY obs_date ASC LIMIT %s",
                (indicator, int(limit)),
            ).fetchall()
        finally:
            conn.close()
    except Exception as exc:  # noqa: BLE001
        log.warning("macro read fail table=%s ind=%s err=%s", table, indicator, exc)
        return []
    out: list[dict[str, Any]] = []
    for row in rows or []:
        data = dict(row) if not isinstance(row, dict) else row
        d = _as_date(data.get("obs_date"))
        v = _as_float(data.get("value"))
        if d is None or v is None:
            continue
        out.append(
            {
                "indicator": str(data.get("indicator") or indicator),
                "date": d.isoformat(),
                "value": v,
                "unit": str(data.get("unit") or ""),
                "source": str(data.get("source") or ""),
                "revision": str(data.get("revision") or ""),
                "reported_at": str(data.get("reported_at") or ""),
                "collected_at": str(data.get("collected_at") or ""),
            }
        )
    return out


def latest_map(table: str) -> dict[str, dict[str, Any]]:
    if table not in {"us_macro_monthly", "cn_macro_monthly"}:
        return {}
    try:
        from core.db import get_connection

        conn = get_connection()
        try:
            rows = conn.execute(
                f"SELECT t.indicator, t.obs_date, t.value, t.unit, t.source, t.revision "
                f"FROM {table} t "
                f"INNER JOIN (SELECT indicator, MAX(obs_date) AS obs_date FROM {table} GROUP BY indicator) m "
                f"ON t.indicator=m.indicator AND t.obs_date=m.obs_date"
            ).fetchall()
        finally:
            conn.close()
    except Exception as exc:  # noqa: BLE001
        log.warning("macro latest map fail table=%s err=%s", table, exc)
        return {}
    out: dict[str, dict[str, Any]] = {}
    for row in rows or []:
        data = dict(row) if not isinstance(row, dict) else row
        key = str(data.get("indicator") or "").strip()
        if key:
            d = _as_date(data.get("obs_date"))
            out[key] = {
                "indicator": key,
                "date": d.isoformat() if d else None,
                "value": _as_float(data.get("value")),
                "unit": str(data.get("unit") or ""),
                "source": str(data.get("source") or ""),
                "revision": str(data.get("revision") or ""),
            }
    return out


def count_indicators(table: str) -> tuple[int, int]:
    """返回 (指标数, 总行数)。"""
    if table not in {"us_macro_monthly", "cn_macro_monthly"}:
        return 0, 0
    try:
        from core.db import get_connection

        conn = get_connection()
        try:
            row = conn.execute(
                f"SELECT COUNT(DISTINCT indicator) AS n_ind, COUNT(*) AS n_row FROM {table}"
            ).fetchone()
        finally:
            conn.close()
    except Exception as exc:  # noqa: BLE001
        log.warning("macro count fail table=%s err=%s", table, exc)
        return 0, 0
    data = dict(row) if row and not isinstance(row, dict) else (row or {})
    return int(data.get("n_ind") or 0), int(data.get("n_row") or 0)


def ingest_fred_one(spec: tuple[str, str, str, str, str, bool]) -> dict[str, Any]:
    indicator, series_id, freq, transform, unit, optional = spec
    try:
        raw, src = fetch_fred_raw(series_id)
        pts = _apply_transform(raw, freq, transform)
        rows = [(indicator, d, v, unit, src) for d, v in pts]
        n = upsert_rows("us_macro_monthly", rows)
        return {"indicator": indicator, "series_id": series_id, "ok": True, "rows": n, "source": src}
    except Exception as exc:  # noqa: BLE001
        msg = str(exc)[:200]
        log.warning("FRED ingest skip indicator=%s series=%s err=%s", indicator, series_id, msg)
        return {
            "indicator": indicator,
            "series_id": series_id,
            "ok": False,
            "rows": 0,
            "optional": optional,
            "error": msg,
        }


def ingest_us_all() -> dict[str, Any]:
    results = [ingest_fred_one(spec) for spec in US_SERIES]
    ok = [r for r in results if r.get("ok")]
    fail = [r for r in results if not r.get("ok")]
    return {
        "ok_count": len(ok),
        "fail_count": len(fail),
        "results": results,
    }


def _ingest_cn_from_bond() -> list[dict[str, Any]]:
    notes: list[dict[str, Any]] = []
    try:
        from core.db import get_connection

        conn = get_connection()
        try:
            rows = conn.execute(
                "SELECT trade_date, indicator, value, unit, source "
                "FROM bond_macro_daily WHERE indicator IN (%s,%s,%s,%s,%s,%s) "
                "ORDER BY trade_date ASC",
                ("cpi", "ppi", "iavg", "retail", "fai", "m1"),
            ).fetchall()
        finally:
            conn.close()
    except Exception as exc:  # noqa: BLE001
        log.warning("bond_macro_daily read fail err=%s", exc)
        return [{"ok": False, "source": "问财/库", "error": str(exc)[:200]}]
    batch: list[tuple[str, date, float, str, str]] = []
    for row in rows or []:
        data = dict(row) if not isinstance(row, dict) else row
        mapped = BOND_MACRO_MAP.get(str(data.get("indicator") or ""))
        d = _as_date(data.get("trade_date"))
        v = _as_float(data.get("value"))
        if not mapped or d is None or v is None:
            continue
        dest, default_unit = mapped
        unit = str(data.get("unit") or default_unit)[:8] or default_unit
        src = str(data.get("source") or "问财")[:32]
        batch.append((dest, date(d.year, d.month, 1), v, unit, src))
    n = upsert_rows("cn_macro_monthly", batch) if batch else 0
    notes.append({"ok": n > 0, "source": "问财/库", "rows": n, "indicators": sorted({b[0] for b in batch})})
    return notes


def _tushare_records(api_name: str, **kwargs: Any) -> list[dict[str, Any]]:
    try:
        from clients.tushare_client_pool import call
        from routes.tushare.routes_util import df_to_records
    except Exception as exc:  # noqa: BLE001
        log.warning("tushare import fail err=%s", exc)
        return []
    try:
        df = call(api_name, **kwargs)
        return df_to_records(df)
    except Exception as exc:  # noqa: BLE001
        log.warning("tushare call fail api=%s err=%s", api_name, exc)
        return []


def _ingest_cn_from_tushare() -> list[dict[str, Any]]:
    notes: list[dict[str, Any]] = []
    now = datetime.now(BJ_TZ)
    end_q = f"{now.year}Q{((now.month - 1) // 3) + 1}"
    end_m = now.strftime("%Y%m")

    gdp_rows = _tushare_records("cn_gdp", start_q="2018Q1", end_q=end_q)
    batch: list[tuple[str, date, float, str, str]] = []
    for row in gdp_rows:
        d = _quarter_start(str(row.get("quarter") or ""))
        v = _as_float(row.get("gdp_yoy"))
        if d is None or v is None:
            continue
        batch.append(("gdp_yoy", d, v, "%", "tushare"))
    n = upsert_rows("cn_macro_monthly", batch) if batch else 0
    notes.append({"ok": n > 0, "source": "tushare/gdp", "rows": n})

    m_rows = _tushare_records("cn_m", start_m="201801", end_m=end_m)
    batch = []
    for row in m_rows:
        d = _as_date(row.get("month"))
        if d is None:
            continue
        d = date(d.year, d.month, 1)
        m2 = _as_float(row.get("m2_yoy"))
        m1 = _as_float(row.get("m1_yoy"))
        if m2 is not None:
            batch.append(("m2_yoy", d, m2, "%", "tushare"))
        if m1 is not None:
            batch.append(("m1_yoy", d, m1, "%", "tushare"))
    n = upsert_rows("cn_macro_monthly", batch) if batch else 0
    notes.append({"ok": n > 0, "source": "tushare/m", "rows": n})

    sf_rows = _tushare_records("sf_month", start_m="201801", end_m=end_m)
    batch = []
    for row in sf_rows:
        d = _as_date(row.get("month"))
        if d is None:
            continue
        d = date(d.year, d.month, 1)
        v = None
        for key in ("stk_yoy", "yoy", "inc_yoy", "sf_yoy"):
            v = _as_float(row.get(key))
            if v is not None:
                break
        if v is None:
            continue
        batch.append(("sf_yoy", d, v, "%", "tushare"))
    n = upsert_rows("cn_macro_monthly", batch) if batch else 0
    notes.append({"ok": n > 0 or not sf_rows, "source": "tushare/sf", "rows": n, "skipped": n == 0})

    pmi_rows = _tushare_records("cn_pmi", start_m="201801", end_m=end_m)
    batch = []
    for row in pmi_rows:
        d = _as_date(row.get("month"))
        v = _as_float(row.get("pmi010000") or row.get("pmi"))
        if d is None or v is None:
            continue
        batch.append(("pmi", date(d.year, d.month, 1), v, "指数", "tushare"))
    n = upsert_rows("cn_macro_monthly", batch) if batch else 0
    notes.append({"ok": n > 0, "source": "tushare/pmi", "rows": n})
    return notes


def ingest_cn_all() -> dict[str, Any]:
    notes = _ingest_cn_from_bond() + _ingest_cn_from_tushare()
    return {"notes": notes}


def ensure_us_if_empty(min_indicators: int = 8) -> list[str]:
    n_ind, _ = count_indicators("us_macro_monthly")
    if n_ind >= min_indicators:
        return []
    log.info("us_macro_monthly 指标不足 (%s<%s)，实时拉 FRED 并落库", n_ind, min_indicators)
    pack = ingest_us_all()
    notes = [f"实时拉 FRED 并落库：成功 {pack['ok_count']} / 失败 {pack['fail_count']}"]
    for r in pack.get("results") or []:
        if not r.get("ok"):
            notes.append(f"{r.get('indicator')}: {r.get('error') or '跳过'}")
    return notes


def ensure_cn_if_empty(min_indicators: int = 5) -> list[str]:
    n_ind, _ = count_indicators("cn_macro_monthly")
    if n_ind >= min_indicators:
        return []
    log.info("cn_macro_monthly 指标不足 (%s<%s)，汇聚中国宏观并落库", n_ind, min_indicators)
    pack = ingest_cn_all()
    return [f"中国宏观汇聚：{pack.get('notes')}"]


def pack_indicator(
    table: str,
    indicator: str,
    label: str,
    country: str,
    season_note: str,
) -> dict[str, Any]:
    pts = read_series(table, indicator)
    if not pts:
        return {
            "indicator": indicator,
            "label": label,
            "country": country,
            "points": [],
            "latest": None,
            "prev": None,
            "mom": None,
            "yoy": None,
            "unit": "",
            "note": f"库空；{season_note}",
        }
    latest = pts[-1]
    prev = pts[-2] if len(pts) >= 2 else None
    mom = None
    if prev and latest.get("value") is not None and prev.get("value") is not None:
        mom = round(float(latest["value"]) - float(prev["value"]), 4)
    yoy = None
    lag = 4 if indicator.startswith("gdp") else 12
    if len(pts) > lag:
        base = pts[-(lag + 1)]
        if base.get("value") is not None and latest.get("value") is not None:
            yoy = round(float(latest["value"]) - float(base["value"]), 4)
    src = latest.get("source") or ""
    rev = latest.get("revision") or ""
    note = f"库，{latest.get('date')}；{season_note}"
    if src:
        note += f"；{src}"
    if rev:
        note += f"；{rev}"
    return {
        "indicator": indicator,
        "label": label,
        "country": country,
        "points": [{"date": p["date"], "value": p["value"]} for p in pts],
        "latest": {"date": latest["date"], "value": latest["value"]},
        "prev": {"date": prev["date"], "value": prev["value"]} if prev else None,
        "mom": mom,
        "yoy": yoy,
        "unit": latest.get("unit") or "",
        "note": note,
    }
