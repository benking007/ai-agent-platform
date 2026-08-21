#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""回填 bond_curve_credit：近 N 个交易日 × 5 条曲线全期限。

复用 backfill_cn_curve.py 的 downBzqxDetail xlsx 模式。
幂等 upsert。节假日/空表跳过（如实，不写最近日冒充）。约 30×5=150 请求。

用法（在 services/fin_data 下）：
  ./.venv/bin/python3 scripts/backfill_bond_credit.py
  ./.venv/bin/python3 scripts/backfill_bond_credit.py --days 30
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from datetime import date, datetime, timedelta, timezone
from io import BytesIO
from typing import Any

_HERE = os.path.dirname(os.path.abspath(__file__))
_FINDATA_ROOT = os.path.dirname(_HERE)
if _FINDATA_ROOT not in sys.path:
    sys.path.insert(0, _FINDATA_ROOT)

from core.db_config import (  # noqa: E402
    DB_CHARSET,
    DB_HOST,
    DB_NAME,
    DB_PORT,
    DB_USER,
    is_mysql,
)

BJ_TZ = timezone(timedelta(hours=8))
BASE = "https://yield.chinabond.com.cn/cbweb-mn/yc/downBzqxDetail"
SOURCE = "中债官网-到期"
CURVES: list[tuple[str, str]] = (
    ("cdb", "8a8b2ca037a7ca910137bfaa94fa5057"),
    ("mtn_aaa", "2c9081880fa9d507010fb8505b393fe7"),
    ("mtn_aaplus", "2c90818811d3f4ae0111e8b341f560e0"),
    ("mtn_aa", "2c9081e50a2f9606010a30acdae40176"),
    ("chengtou_aaa", "2c9081e91b55cc84011be3c53b710598"),
)


def _today() -> date:
    return datetime.now(BJ_TZ).date()


def last_weekdays(n: int, end: date | None = None) -> list[date]:
    d = end or _today()
    out: list[date] = []
    while len(out) < n:
        if d.weekday() < 5:
            out.append(d)
        d -= timedelta(days=1)
        if (end or _today()) - d > timedelta(days=120):
            break
    return list(reversed(out))


def dl_xlsx(yc_def_id: str, wt: str) -> dict[float, float]:
    import urllib.request
    import openpyxl

    url = (
        f"{BASE}?ycDefIds={yc_def_id}&zblx=txy&workTime={wt}"
        f"&dxbj=&qxlx=&yqqxN=&yqqxK=&wrjxCBFlag=0&locale=zh_CN"
    )
    req = urllib.request.Request(
        url,
        data=b"",
        headers={"User-Agent": "Mozilla/5.0", "Referer": "https://yield.chinabond.com.cn/"},
    )
    body = urllib.request.urlopen(req, timeout=20).read()
    if not body:
        return {}
    wb = openpyxl.load_workbook(BytesIO(body), data_only=True)
    try:
        ws = wb.active
        out: dict[float, float] = {}
        if ws is None:
            return out
        for row in ws.iter_rows(min_row=2, values_only=True):
            if not row or len(row) < 3 or row[1] is None:
                continue
            try:
                out[float(row[1])] = float(row[2])
            except (TypeError, ValueError):
                continue
        return out
    finally:
        wb.close()


def main() -> int:
    parser = argparse.ArgumentParser(description="回填 bond_curve_credit 近 N 交易日")
    parser.add_argument("--days", type=int, default=30, help="交易日个数（工作日近似）")
    args = parser.parse_args()
    if not is_mysql():
        print(f"DB_TYPE is not mysql, abort. host={DB_HOST} db={DB_NAME}")
        return 1
    import pymysql
    import pymysql.cursors
    from core.db_config import DB_PASSWORD

    days = last_weekdays(max(int(args.days), 1))
    print(f"target {len(days)} weekdays {days[0]} ~ {days[-1]} × {len(CURVES)} curves")
    now = datetime.now(BJ_TZ).replace(tzinfo=None)
    sql = (
        "INSERT INTO bond_curve_credit "
        "(`trade_date`, `curve_type`, `term`, `yield_val`, `source`, `collected_at`) "
        "VALUES (%s, %s, %s, %s, %s, %s) "
        "ON DUPLICATE KEY UPDATE "
        "`yield_val`=VALUES(`yield_val`), "
        "`source`=VALUES(`source`), "
        "`collected_at`=VALUES(`collected_at`)"
    )
    conn = pymysql.connect(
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
    ok_days = 0
    skip_holiday = 0
    errors = 0
    upserted = 0
    t0 = time.time()
    try:
        cur = conn.cursor()
        for i, d in enumerate(days):
            wt = d.isoformat()
            day_wrote = 0
            day_empty = 0
            for key, yc_id in CURVES:
                try:
                    pts = dl_xlsx(yc_id, wt)
                except Exception as exc:  # noqa: BLE001
                    errors += 1
                    print(f"{wt} {key}: ERR {exc}", flush=True)
                    time.sleep(0.4)
                    continue
                if not pts:
                    day_empty += 1
                    time.sleep(0.25)
                    continue
                for term, val in pts.items():
                    cur.execute(sql, (wt, key, float(term), float(val), SOURCE, now))
                    upserted += 1
                    day_wrote += 1
                time.sleep(0.25)
            if day_wrote == 0:
                skip_holiday += 1
                print(f"{wt}: SKIP empty/holiday", flush=True)
            else:
                ok_days += 1
            if (i + 1) % 5 == 0:
                conn.commit()
                print(
                    f"progress {i + 1}/{len(days)} ok_days={ok_days} "
                    f"skip={skip_holiday} err={errors} rows={upserted}",
                    flush=True,
                )
        conn.commit()
        cur.execute(
            "SELECT curve_type, COUNT(*) n, COUNT(DISTINCT trade_date) d "
            "FROM bond_curve_credit GROUP BY curve_type ORDER BY curve_type"
        )
        by_type = [dict(r) for r in (cur.fetchall() or [])]
        cur.execute(
            "SELECT COUNT(*) n, COUNT(DISTINCT trade_date) d, "
            "MIN(trade_date) mn, MAX(trade_date) mx FROM bond_curve_credit"
        )
        stat = dict(cur.fetchone() or {})
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()

    summary: dict[str, Any] = {
        "ok": True,
        "weekdays_tried": len(days),
        "ok_days": ok_days,
        "skip_holiday": skip_holiday,
        "errors": errors,
        "upserted": upserted,
        "by_type": by_type,
        "table": stat,
        "elapsed_s": round(time.time() - t0, 1),
        "note": "节假日/空表跳过，未把最近交易日冒充到假期日期",
    }
    print(json.dumps(summary, ensure_ascii=False, default=str))
    types_ok = {str(r.get("curve_type")) for r in by_type}
    need = {k for k, _ in CURVES}
    days_ok = all(int(r.get("d") or 0) >= 1 for r in by_type) if by_type else False
    return 0 if need.issubset(types_ok) and days_ok else 2


if __name__ == "__main__":
    raise SystemExit(main())
