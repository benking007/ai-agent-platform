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
import re
from calendar import monthrange
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from typing import Any, Iterable

import httpx

import core.db_config  # noqa: F401 — 确保 .env 已注入（含 FRED_API_KEY）
from core.cn_pmi_fields import (
    CN_PMI_MANUFACTURING,
    CN_PMI_NEW_ORDERS,
    CN_PMI_PRODUCTION,
    DEFAULT_CN_PMI_FIELDS,
)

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
    ("t10y2y", "T10Y2Y", "d", "keep", "pp", False),
    # —— 阶段 2：财政 / 房地产 / 外部 / 金融条件 / 领先 ——
    ("fiscal_receipts", "MTSR133FMS", "m", "raw", "百万美元", False),
    ("fiscal_outlays", "MTSO133FMS", "m", "raw", "百万美元", False),
    ("fiscal_deficit", "MTSDS133FMS", "m", "raw", "百万美元", False),
    ("gov_debt", "GFDEBTN", "q", "raw", "百万美元", False),
    ("housing_start", "HOUST", "m", "raw", "千套", False),
    ("permits", "PERMIT", "m", "raw", "千套", False),
    ("new_home_sales", "HSN1F", "m", "raw", "千套", False),
    ("existing_home_sales", "EXHOSLUSM495S", "m", "raw", "套", True),
    ("case_shiller_20", "CSUSHPINSA", "m", "raw", "指数", False),
    ("mortgage_30y", "MORTGAGE30US", "w", "month_end", "%", False),
    ("trade_balance", "BOPGSTB", "m", "raw", "百万美元", False),
    ("current_account", "IEABC", "q", "raw", "百万美元", False),
    ("dxy_fred", "DTWEXBGS", "d", "keep", "指数", False),
    ("ig_spread", "BAMLC0A0CM", "d", "keep", "pp", False),
    ("hy_spread", "BAMLH0A0HYM2", "d", "keep", "pp", False),
    ("vix", "VIXCLS", "d", "keep", "指数", False),
    ("nfci", "NFCI", "w", "keep", "指数", False),
    ("sp500", "SP500", "d", "keep", "指数", False),
    ("nasdaq", "NASDAQCOM", "d", "keep", "指数", False),
    ("t10y3m", "T10Y3M", "d", "keep", "pp", False),
    ("oecd_cli_us", "USALOLITONOSTSAM", "m", "raw", "指数", True),
]

# 中国阶段 2：问财语义试探。额度受限 / 无行 → 如实空，不伪造。
CN_IWENCAI_SPECS: list[tuple[str, str, str]] = [
    ("fiscal_rev", "全国一般公共预算收入 同比 最新", "%"),
    ("fiscal_exp", "全国一般公共预算支出 同比 最新", "%"),
    ("gov_fund_rev", "政府性基金收入 同比 最新", "%"),
    ("export_yoy", "出口金额同比 最新", "%"),
    ("import_yoy", "进口金额同比 最新", "%"),
    ("house_sales_yoy", "商品房销售面积同比 最新", "%"),
    ("house_inv_yoy", "房地产开发投资同比 最新", "%"),
    ("pboc_assets", "央行总资产 最新", "亿"),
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


def _row_get(row: dict[str, Any], *names: str) -> Any:
    """大小写不敏感取值（tushare cn_pmi 响应列常为 MONTH / PMI020101）。"""
    if not row:
        return None
    lower = {str(k).lower(): v for k, v in row.items()}
    for name in names:
        if name.lower() in lower:
            return lower[name.lower()]
    return None


def _shift_month(d: date, months: int) -> date:
    y = d.year
    m = d.month + months
    while m > 12:
        y += 1
        m -= 12
    while m < 1:
        y -= 1
        m += 12
    return date(y, m, 1)


def _iter_months(n: int, end: date | None = None) -> list[date]:
    now = datetime.now(BJ_TZ)
    cur = end or date(now.year, now.month, 1)
    return [_shift_month(cur, -i) for i in range(max(1, int(n)))]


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
        resp = client.get(url, headers={"User-Agent": "fin-data-macro/1.0"}, timeout=12.0)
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
    if transform == "keep":
        return list(points)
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
    payload = [(ind[:32], d, v, unit, src, "初值", now, now) for ind, d, v, unit, src in items]
    conn = get_connection()
    try:
        if hasattr(conn, "executemany"):
            conn.executemany(sql, payload)
        else:
            for row in payload:
                conn.execute(sql, row)
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()
    return len(payload)


def read_series(table: str, indicator: str, limit: int = 240) -> list[dict[str, Any]]:
    if table not in {"us_macro_monthly", "cn_macro_monthly"}:
        return []
    try:
        from core.db import get_connection

        conn = get_connection()
        try:
            verified_pmi=(table=='cn_macro_monthly' and indicator in {'pmi','pmi_production','pmi_new_orders'})
            scope=" AND unit='指数' AND source='tushare/cn_pmi-v2'" if verified_pmi else ''
            rows = conn.execute(
                f"SELECT indicator, obs_date, value, unit, source, revision, reported_at, collected_at "
                f"FROM (SELECT indicator, obs_date, value, unit, source, revision, reported_at, collected_at "
                f"FROM {table} WHERE indicator=%s{scope} ORDER BY obs_date DESC LIMIT %s) t "
                f"ORDER BY obs_date ASC",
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
    overlay = _ingest_us_overlays()
    overlay.append(ingest_us_ism())
    overlay.append(ingest_oecd_cli())
    ok = [r for r in results if r.get("ok")]
    fail = [r for r in results if not r.get("ok")]
    return {
        "ok_count": len(ok),
        "fail_count": len(fail),
        "results": results,
        "overlays": overlay,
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
    if api_name=='cn_pmi':kwargs.setdefault('fields',DEFAULT_CN_PMI_FIELDS)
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
    return notes


# tushare cn_pmi：区间必须带 start_m/end_m；单月 YYYYMM01=YYYYMM01 常 0 行，回退 YYYYMM。
# 响应列大小写不定（实测常为 MONTH / PMI020101）。fields= 必须小写，代码与
# core.cn_pmi_fields.CANONICAL_COLUMNS 同一份。制造业 PMI 为 pmi010000，生产 pmi010400，新订单 pmi010500；
# pmi020101/020301/020202 是另外的非制造业指标，不能互为别名。
CN_PMI_FIELDS: list[tuple[str, tuple[str, ...]]] = [
    ("pmi", (CN_PMI_MANUFACTURING, CN_PMI_MANUFACTURING.upper())),
    ("pmi_production", (CN_PMI_PRODUCTION, CN_PMI_PRODUCTION.upper())),
    ("pmi_new_orders", (CN_PMI_NEW_ORDERS, CN_PMI_NEW_ORDERS.upper())),
]


def _pmi_rows_to_batch(rows: list[dict[str, Any]]) -> list[tuple[str, date, float, str, str]]:
    batch: list[tuple[str, date, float, str, str]] = []
    for row in rows:
        d = _as_date(_row_get(row, "MONTH", "month", "m"))
        if d is None:
            continue
        d = date(d.year, d.month, 1)
        for dest, keys in CN_PMI_FIELDS:
            v = _as_float(_row_get(row, *keys))
            if v is None:
                continue
            batch.append((dest, d, v, "指数", "tushare/cn_pmi-v2"))
    return batch


def ingest_cn_pmi(months: int = 36) -> dict[str, Any]:
    """按月拉取近 N 个月官方 PMI，幂等写入 cn_macro_monthly。"""
    batch: list[tuple[str, date, float, str, str]] = []
    fetched = 0
    empty_months = 0
    for d in _iter_months(months):
        ymd = d.strftime("%Y%m01")
        ym = d.strftime("%Y%m")
        rows = _tushare_records("cn_pmi", start_m=ymd, end_m=ymd)
        if not rows:
            rows = _tushare_records("cn_pmi", start_m=ym, end_m=ym)
        if not rows:
            empty_months += 1
            continue
        fetched += len(rows)
        batch.extend(_pmi_rows_to_batch(rows))
    pmi_n = len({(ind, dt) for ind, dt, *_ in batch if ind == "pmi"})
    if pmi_n < 30:
        start = _iter_months(months)[-1].strftime("%Y%m01")
        end = _iter_months(1)[0].strftime("%Y%m01")
        extra = _tushare_records("cn_pmi", start_m=start, end_m=end)
        batch.extend(_pmi_rows_to_batch(extra))
        fetched += len(extra)
    n = upsert_rows("cn_macro_monthly", batch) if batch else 0
    pmi_n = len({dt for ind, dt, *_ in batch if ind == "pmi"})
    return {
        "ok": pmi_n > 0,
        "source": "tushare/pmi",
        "rows": n,
        "pmi_months": pmi_n,
        "fetched": fetched,
        "empty_months": empty_months,
        "note": "制造业PMI pmi010000；pmi-v2字段及指数单位",
    }


TE_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
)
TE_HEADERS = {
    "User-Agent": TE_UA,
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
}
TE_ISM_PAGES: list[tuple[str, str]] = [
    ("ism_mfg", "https://tradingeconomics.com/united-states/manufacturing-pmi"),
    ("ism_nfm", "https://tradingeconomics.com/united-states/services-pmi"),
]
_TE_MONTHS = {
    "january": 1, "february": 2, "march": 3, "april": 4, "may": 5, "june": 6,
    "july": 7, "august": 8, "september": 9, "october": 10, "november": 11, "december": 12,
    "jan": 1, "feb": 2, "mar": 3, "apr": 4, "jun": 6, "jul": 7, "aug": 8,
    "sep": 9, "sept": 9, "oct": 10, "nov": 11, "dec": 12,
}
_TE_TO_FROM = re.compile(
    r"to\s+(\d+(?:\.\d+)?)\s+points\s+in\s+([A-Za-z]+)"
    r".{0,48}from\s+(\d+(?:\.\d+)?)\s+points\s+in\s+([A-Za-z]+)\s+of\s+(\d{4})",
    re.IGNORECASE | re.DOTALL,
)
_TE_TABLE_ROW = re.compile(
    r"(Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\s+(20\d{2})"
    r"</td>\s*<td[^>]*>\s*(\d+(?:\.\d+)?)",
    re.IGNORECASE,
)
OECD_CLI_URL = (
    "https://sdmx.oecd.org/public/rest/v1/data/OECD.SDD.STES,DSD_STES@DF_CLI,4.0/"
    "USA+CHN.LI.CPI.POP.M/all?startPeriod=2026-01&format=csvfile"
)


def _month_name_to_num(name: str) -> int | None:
    return _TE_MONTHS.get(str(name or "").strip().lower())


def _te_extract_text_region(html: str) -> str:
    """只取 meta description / #stats / #historical-desc，避开页眉导航数字。"""
    chunks: list[str] = []
    meta = re.search(
        r'name=["\']description["\']\s+content=["\']([^"\']+)["\']', html, re.IGNORECASE
    )
    if not meta:
        meta = re.search(
            r'content=["\']([^"\']+)["\']\s+name=["\']description["\']', html, re.IGNORECASE
        )
    if meta:
        chunks.append(meta.group(1))
    for block_id in ("stats", "historical-desc", "description"):
        m = re.search(
            rf'id=["\']{block_id}["\'][^>]*>([\s\S]{{0,4000}}?)</(?:div|section|h2)>',
            html,
            re.IGNORECASE,
        )
        if m:
            chunks.append(re.sub(r"<[^>]+>", " ", m.group(1)))
    return " \n ".join(chunks) if chunks else ""


def parse_te_pmi_points(html: str) -> list[tuple[date, float]]:
    """从 TE 指标页解析最新值 + 上期；有历史表则多取。失败返回空。"""
    if not html:
        return []
    region = _te_extract_text_region(html)
    points: dict[date, float] = {}
    m = _TE_TO_FROM.search(region)
    if m:
        latest_v = _as_float(m.group(1))
        prev_v = _as_float(m.group(3))
        latest_m = _month_name_to_num(m.group(2))
        prev_m = _month_name_to_num(m.group(4))
        year = int(m.group(5))
        if latest_v is not None and prev_v is not None and latest_m and prev_m:
            prev_d = date(year, prev_m, 1)
            latest_year = year if latest_m >= prev_m else year + 1
            latest_d = date(latest_year, latest_m, 1)
            points[prev_d] = prev_v
            points[latest_d] = latest_v
    # 仅在 <table> 内扫日期→数值，避开页眉导航数字
    for tb in re.findall(r"<table[\s\S]{0,20000}?</table>", html, re.IGNORECASE):
        if not re.search(r"20\d{2}", tb):
            continue
        for row in _TE_TABLE_ROW.finditer(tb):
            mon = _month_name_to_num(row.group(1))
            year = int(row.group(2))
            val = _as_float(row.group(3))
            if mon and val is not None:
                points[date(year, mon, 1)] = val
    return sorted(points.items(), key=lambda x: x[0])


def _fetch_te_html(url: str) -> str:
    with httpx.Client(timeout=20.0, follow_redirects=True) as client:
        resp = client.get(url, headers=TE_HEADERS)
        resp.raise_for_status()
        return resp.text or ""


def ingest_us_ism() -> dict[str, Any]:
    """解析 TradingEconomics 制造业/服务业 PMI 页，写入 ism_mfg / ism_nfm。失败空、不阻塞。"""
    notes: list[dict[str, Any]] = []
    total = 0
    for indicator, url in TE_ISM_PAGES:
        try:
            html = _fetch_te_html(url)
            pts = parse_te_pmi_points(html)
            rows = [(indicator, d, v, "%", "tradingeconomics") for d, v in pts]
            n = upsert_rows("us_macro_monthly", rows) if rows else 0
            total += n
            latest = pts[-1] if pts else None
            notes.append(
                {
                    "ok": n > 0,
                    "indicator": indicator,
                    "source": "tradingeconomics",
                    "rows": n,
                    "latest": {"date": latest[0].isoformat(), "value": latest[1]} if latest else None,
                    "url": url,
                }
            )
        except Exception as exc:  # noqa: BLE001
            log.warning("TE ISM parse skip indicator=%s err=%s", indicator, exc)
            notes.append(
                {
                    "ok": False,
                    "indicator": indicator,
                    "source": "tradingeconomics",
                    "rows": 0,
                    "error": str(exc)[:200],
                }
            )
    return {"ok": total > 0, "source": "tradingeconomics", "rows": total, "items": notes}


def ingest_oecd_cli() -> dict[str, Any]:
    """最后一次试 OECD SDMX CLI；9-key 结构错误则放弃，不覆盖 FRED 已有 oecd_cli_us。"""
    try:
        with httpx.Client(timeout=20.0, follow_redirects=True) as client:
            resp = client.get(
                OECD_CLI_URL,
                headers={"User-Agent": TE_UA, "Accept": "text/csv,*/*"},
            )
        if resp.status_code >= 400:
            return {
                "ok": False,
                "source": "oecd-sdmx",
                "rows": 0,
                "error": f"HTTP {resp.status_code} {(resp.text or '')[:160]}",
            }
        text = resp.text or ""
        if "REF_AREA" not in text[:200] and "LOCATION" not in text[:200]:
            return {
                "ok": False,
                "source": "oecd-sdmx",
                "rows": 0,
                "error": f"非 CSV 或结构错误：{text[:160]}",
            }
        reader = csv.DictReader(io.StringIO(text))
        have_us = {p["date"] for p in read_series("us_macro_monthly", "oecd_cli_us")}
        batch: list[tuple[str, date, float, str, str]] = []
        for row in reader:
            area = str(_row_get(row, "REF_AREA", "LOCATION", "area") or "").upper()
            d = _as_date(_row_get(row, "TIME_PERIOD", "TIME", "obs_date"))
            v = _as_float(_row_get(row, "OBS_VALUE", "value", "Value"))
            if d is None or v is None:
                continue
            d = date(d.year, d.month, 1)
            if area in {"USA", "US"}:
                if d.isoformat() in have_us:
                    continue
                batch.append(("oecd_cli_us", d, v, "指数", "oecd-sdmx"))
            elif area in {"CHN", "CN", "CHINA"}:
                batch.append(("oecd_cli_cn", d, v, "指数", "oecd-sdmx"))
        n = upsert_rows("us_macro_monthly", [r for r in batch if r[0] == "oecd_cli_us"]) if batch else 0
        n += upsert_rows("cn_macro_monthly", [r for r in batch if r[0] == "oecd_cli_cn"]) if batch else 0
        return {"ok": n > 0, "source": "oecd-sdmx", "rows": n}
    except Exception as exc:  # noqa: BLE001
        log.warning("OECD CLI skip err=%s", exc)
        return {"ok": False, "source": "oecd-sdmx", "rows": 0, "error": str(exc)[:200]}


def ingest_cn_all() -> dict[str, Any]:
    notes = _ingest_cn_from_bond() + _ingest_cn_from_tushare()
    notes.append(ingest_cn_pmi())
    notes.extend(_ingest_cn_from_iwencai())
    notes.extend(_ingest_cn_overlays())
    return {"notes": notes}


def ensure_us_if_empty(min_indicators: int = 28) -> list[str]:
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


def _iwencai_query(query: str) -> tuple[list[dict[str, Any]], str | None]:
    """同步问财。失败返回 ([], reason)，不抛、不伪造。"""
    try:
        from routes.iwencai_macro_routes import query_macro
    except Exception as exc:  # noqa: BLE001
        return [], f"问财模块不可用：{str(exc)[:80]}"
    try:
        payload = query_macro(query=query, page=1, limit=5)
    except Exception as exc:  # noqa: BLE001
        return [], f"问财额度受限或调用失败：{str(exc)[:120]}"
    if not isinstance(payload, dict):
        return [], "问财响应无法解析"
    if "datas" not in payload:
        return [], "问财额度受限"
    datas = payload.get("datas")
    if not isinstance(datas, list) or not datas:
        return [], "问财未返回有效行"
    rows = [row for row in datas if isinstance(row, dict)]
    if not rows:
        return [], "问财未返回有效行"
    return rows, None


def _iwencai_point(row: dict[str, Any]) -> tuple[date | None, float | None]:
    raw_d = row.get("时间") if row.get("时间") is not None else row.get("date")
    raw_v = row.get("指标值") if row.get("指标值") is not None else row.get("value")
    return _as_date(raw_d), _as_float(raw_v)


def _ingest_cn_from_iwencai() -> list[dict[str, Any]]:
    notes: list[dict[str, Any]] = []
    have = latest_map("cn_macro_monthly")
    for indicator, query, unit in CN_IWENCAI_SPECS:
        if have.get(indicator) and have[indicator].get("value") is not None:
            notes.append({"ok": True, "indicator": indicator, "source": "问财/库", "skipped": "已有"})
            continue
        rows, err = _iwencai_query(query)
        if err:
            notes.append({"ok": False, "indicator": indicator, "source": "问财", "error": err})
            continue
        batch: list[tuple[str, date, float, str, str]] = []
        for row in rows:
            d, v = _iwencai_point(row)
            if d is None or v is None:
                continue
            batch.append((indicator, date(d.year, d.month, 1), v, unit, "问财"))
        if not batch:
            notes.append({"ok": False, "indicator": indicator, "source": "问财", "error": "问财未返回有效行"})
            continue
        n = upsert_rows("cn_macro_monthly", batch)
        notes.append({"ok": n > 0, "indicator": indicator, "source": "问财", "rows": n})
    return notes


def _sql_rows(sql: str, args: tuple[Any, ...] = ()) -> list[dict[str, Any]]:
    try:
        from core.db import get_connection

        conn = get_connection()
        try:
            rows = conn.execute(sql, args).fetchall()
        finally:
            conn.close()
    except Exception as exc:  # noqa: BLE001
        log.warning("macro sql fail err=%s", exc)
        return []
    out: list[dict[str, Any]] = []
    for row in rows or []:
        out.append(dict(row) if not isinstance(row, dict) else row)
    return out


def _ingest_dxy_from_gold() -> dict[str, Any]:
    rows = _sql_rows(
        "SELECT trade_date, dxy FROM gold_pm_daily_snapshot "
        "WHERE dxy IS NOT NULL ORDER BY trade_date ASC"
    )
    batch: list[tuple[str, date, float, str, str]] = []
    for row in rows:
        d = _as_date(row.get("trade_date"))
        v = _as_float(row.get("dxy"))
        if d is None or v is None:
            continue
        batch.append(("dxy", d, v, "指数", "gold-extra"))
    n = upsert_rows("us_macro_monthly", batch) if batch else 0
    return {"ok": n > 0, "indicator": "dxy", "source": "gold-extra", "rows": n}


def _ingest_usdcny_from_cache() -> dict[str, Any]:
    rows = _sql_rows(
        "SELECT price, fetched_at, source FROM realtime_quote_cache WHERE symbol='USDCNY'"
    )
    if not rows:
        return {"ok": False, "indicator": "usdcny", "source": "quote-cache", "error": "库空"}
    row = rows[0]
    v = _as_float(row.get("price"))
    d = _as_date(row.get("fetched_at")) or datetime.now(BJ_TZ).date()
    if v is None:
        return {"ok": False, "indicator": "usdcny", "source": "quote-cache", "error": "无有效价"}
    src = str(row.get("source") or "quote-cache")[:32]
    n = upsert_rows("cn_macro_monthly", [("usdcny", d, v, "CNY", src)])
    return {"ok": n > 0, "indicator": "usdcny", "source": src, "rows": n}


def _ingest_us_overlays() -> list[dict[str, Any]]:
    notes = [_ingest_dxy_from_gold()]
    return notes


def _ingest_cn_10y() -> dict[str, Any]:
    rows = _sql_rows(
        "SELECT trade_date, cn_10y FROM bond_curve_daily "
        "WHERE cn_10y IS NOT NULL ORDER BY trade_date ASC"
    )
    batch: list[tuple[str, date, float, str, str]] = []
    for row in rows:
        d = _as_date(row.get("trade_date"))
        v = _as_float(row.get("cn_10y"))
        if d is None or v is None:
            continue
        batch.append(("cn_10y", d, v, "%", "中债官网"))
    n = upsert_rows("cn_macro_monthly", batch) if batch else 0
    return {"ok": n > 0, "indicator": "cn_10y", "source": "中债官网", "rows": n}


def _ingest_cn_credit_spread() -> dict[str, Any]:
    rows = _sql_rows(
        "SELECT c.trade_date, c.yield_val AS credit, d.cn_10y AS gov "
        "FROM bond_curve_credit c "
        "JOIN bond_curve_daily d ON c.trade_date=d.trade_date "
        "WHERE c.curve_type='mtn_aaa' AND ABS(c.term-10)<0.01 "
        "AND d.cn_10y IS NOT NULL ORDER BY c.trade_date ASC"
    )
    batch: list[tuple[str, date, float, str, str]] = []
    for row in rows:
        d = _as_date(row.get("trade_date"))
        credit = _as_float(row.get("credit"))
        gov = _as_float(row.get("gov"))
        if d is None or credit is None or gov is None:
            continue
        batch.append(("cn_credit_spread", d, (credit - gov) * 100.0, "bp", "中债利差"))
    n = upsert_rows("cn_macro_monthly", batch) if batch else 0
    return {"ok": n > 0, "indicator": "cn_credit_spread", "source": "中债利差", "rows": n}


def _ingest_cn_hs300() -> dict[str, Any]:
    now = datetime.now(BJ_TZ)
    end = now.strftime("%Y%m%d")
    rows = _tushare_records("index_daily", ts_code="000300.SH", start_date="20180101", end_date=end)
    batch: list[tuple[str, date, float, str, str]] = []
    for row in rows:
        d = _as_date(row.get("trade_date"))
        v = _as_float(row.get("close"))
        if d is None or v is None:
            continue
        batch.append(("hs300", d, v, "点", "tushare"))
    n = upsert_rows("cn_macro_monthly", batch) if batch else 0
    return {"ok": n > 0, "indicator": "hs300", "source": "tushare", "rows": n}


def _ingest_cn_overlays() -> list[dict[str, Any]]:
    return [
        _ingest_cn_10y(),
        _ingest_cn_credit_spread(),
        _ingest_cn_hs300(),
        _ingest_usdcny_from_cache(),
    ]


def percentile_1y(table: str, indicator: str) -> dict[str, Any]:
    """最近约 1 年样本的当前值分位（0-100）。样本不足返回 None。"""
    pts = read_series(table, indicator, limit=400)
    if not pts:
        return {"indicator": indicator, "percentile": None, "n": 0, "value": None, "note": "库空"}
    latest = pts[-1]
    latest_d = _as_date(latest.get("date"))
    if latest_d is None:
        return {"indicator": indicator, "percentile": None, "n": 0, "value": None, "note": "日期无效"}
    cutoff = latest_d - timedelta(days=365)
    window = [p for p in pts if (_as_date(p.get("date")) or date.min) >= cutoff]
    vals = [float(p["value"]) for p in window if p.get("value") is not None]
    cur = _as_float(latest.get("value"))
    if cur is None or len(vals) < 8:
        return {
            "indicator": indicator,
            "percentile": None,
            "n": len(vals),
            "value": cur,
            "date": latest.get("date"),
            "note": f"样本不足 n={len(vals)}",
        }
    below = sum(1 for v in vals if v <= cur)
    pct = round(100.0 * below / len(vals), 1)
    return {
        "indicator": indicator,
        "percentile": pct,
        "n": len(vals),
        "value": cur,
        "date": latest.get("date"),
        "unit": latest.get("unit") or "",
        "note": f"1年分位 n={len(vals)}，{latest.get('date')}",
    }


def recently_touched(table: str, days: int = 7) -> list[dict[str, Any]]:
    """近 N 日 collected_at / reported_at 有写入的指标（不伪造）。"""
    if table not in {"us_macro_monthly", "cn_macro_monthly"}:
        return []
    cutoff = _now() - timedelta(days=max(1, int(days)))
    try:
        from core.db import get_connection

        conn = get_connection()
        try:
            rows = conn.execute(
                f"SELECT indicator, MAX(obs_date) AS obs_date, "
                f"MAX(collected_at) AS collected_at, MAX(reported_at) AS reported_at "
                f"FROM {table} "
                f"WHERE collected_at>=%s OR reported_at>=%s "
                f"GROUP BY indicator",
                (cutoff, cutoff),
            ).fetchall()
        finally:
            conn.close()
    except Exception as exc:  # noqa: BLE001
        log.warning("macro recently_touched fail table=%s err=%s", table, exc)
        return []
    out: list[dict[str, Any]] = []
    for row in rows or []:
        data = dict(row) if not isinstance(row, dict) else row
        key = str(data.get("indicator") or "").strip()
        if not key:
            continue
        d = _as_date(data.get("obs_date"))
        out.append(
            {
                "indicator": key,
                "obs_date": d.isoformat() if d else None,
                "collected_at": str(data.get("collected_at") or ""),
                "reported_at": str(data.get("reported_at") or ""),
            }
        )
    return out


def inversion_monitor(indicator: str) -> dict[str, Any]:
    """收益率曲线倒挂：当前值、深度、连续倒挂天数。读日频 keep 序列。"""
    pts = read_series("us_macro_monthly", indicator, limit=900)
    if not pts:
        return {
            "indicator": indicator,
            "inverted": None,
            "current": None,
            "depth": None,
            "days": None,
            "since": None,
            "note": "库空",
        }
    latest = pts[-1]
    cur = _as_float(latest.get("value"))
    if cur is None:
        return {
            "indicator": indicator,
            "inverted": None,
            "current": None,
            "depth": None,
            "days": None,
            "since": None,
            "note": "无有效值",
        }
    inverted = cur < 0
    depth = round(abs(cur), 4) if inverted else 0.0
    days = 0
    since = None
    if inverted:
        for p in reversed(pts):
            v = _as_float(p.get("value"))
            if v is None or v >= 0:
                break
            days += 1
            since = p.get("date")
    return {
        "indicator": indicator,
        "inverted": inverted,
        "current": cur,
        "depth": depth,
        "days": days,
        "since": since,
        "date": latest.get("date"),
        "unit": latest.get("unit") or "pp",
        "note": (
            f"倒挂 {days} 天，深度 {depth}pp，自 {since}"
            if inverted
            else f"未倒挂，当前 {cur}pp，{latest.get('date')}"
        ),
    }
