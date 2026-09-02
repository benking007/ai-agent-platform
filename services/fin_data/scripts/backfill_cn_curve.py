#!/usr/bin/env python3
"""一次性：中债官网国债曲线 3 年历史回填（逐日 downBzqxDetail xlsx，2023-08-01 起）。
仅写 bond_curve_daily 的 cn_* 列（ON DUPLICATE KEY UPDATE 只更新 cn_*，不碰 us_*/tips）。
幂等可重跑。约 750 个交易日 × ~0.5s ≈ 8-12 分钟。
"""
import datetime
import re
import sys
import time
from io import BytesIO

sys.path.insert(0, "/root/workspace/ai-agent-platform/services/fin_data")
import logging

logging.disable(logging.WARNING)

import urllib.request

import openpyxl
import pymysql
import pymysql.cursors
from core.db_config import DB_CHARSET, DB_HOST, DB_NAME, DB_PASSWORD, DB_PORT, DB_USER
from core.db_connection import get_connection

GOV_ID = "2c9081e50a2f9606010a3068cae70001"
BASE = "https://yield.chinabond.com.cn/cbweb-mn/yc/downBzqxDetail"


def dl_xlsx(wt: str) -> dict:
    url = f"{BASE}?ycDefIds={GOV_ID}&zblx=txy&workTime={wt}&dxbj=&qxlx=&yqqxN=&yqqxK=&wrjxCBFlag=0&locale=zh_CN"
    req = urllib.request.Request(url, data=b"", headers={
        "User-Agent": "Mozilla/5.0", "Referer": "https://yield.chinabond.com.cn/"})
    body = urllib.request.urlopen(req, timeout=20).read()
    wb = openpyxl.load_workbook(BytesIO(body), data_only=True)
    ws = wb.active
    out: dict = {}
    for row in ws.iter_rows(min_row=2, values_only=True):
        if row and len(row) >= 3 and row[1] is not None:
            try:
                out[float(row[1])] = float(row[2])
            except (TypeError, ValueError):
                continue
    return out


def trading_days(start: datetime.date, end: datetime.date):
    d = start
    while d <= end:
        if d.weekday() < 5:  # 交易日近似（不含节假日，官网对节假日返回最近日，幂等覆盖无害）
            yield d
        d += datetime.timedelta(days=1)


def main() -> int:
    from core.db_config import is_mysql

    if not is_mysql():
        print("DB_TYPE is not mysql, abort")
        return 1
    start = datetime.date(2023, 8, 1)
    end = datetime.date.today()
    days = list(trading_days(start, end))
    print(f"target {len(days)} trading days {start} ~ {end}")

    ok = 0
    skipped = 0
    errors = 0
    pending: list[tuple[str, list[str], list[float]]] = []
    term_map = {1.0: "cn_1y", 2.0: "cn_2y", 5.0: "cn_5y", 10.0: "cn_10y", 30.0: "cn_30y"}
    for i, d in enumerate(days):
        wt = d.isoformat()
        try:
            m = dl_xlsx(wt)
        except Exception as exc:
            errors += 1
            print(f"{wt}: ERR {exc}")
            time.sleep(0.6)
            continue
        if not m:
            skipped += 1
            continue
        cols = []
        vals = []
        for term, col in term_map.items():
            v = m.get(term)
            if v is None:
                continue
            cols.append(col)
            vals.append(v)
        if not cols:
            skipped += 1
            continue
        pending.append((wt, cols, vals))
        ok += 1
        if (i + 1) % 50 == 0:
            print(f"fetch {i+1}/{len(days)} ok={ok} skip={skipped} err={errors}", flush=True)
        time.sleep(0.25)

    conn = get_connection(
        host=DB_HOST, port=DB_PORT, user=DB_USER, password=DB_PASSWORD,
        database=DB_NAME, charset=DB_CHARSET,
        cursorclass=pymysql.cursors.DictCursor, autocommit=False,
        connect_timeout=15, read_timeout=60, write_timeout=60,
    )
    try:
        cur = conn.cursor()
        for i, (wt, cols, vals) in enumerate(pending):
            placeholders = ", ".join([f"`{c}`=%s" for c in cols])
            cur.execute(
                f"INSERT INTO bond_curve_daily (`trade_date`, `source`, `collected_at`, {', '.join('`'+c+'`' for c in cols)}) "
                f"VALUES (%s, '中债官网-到期', NOW(), {', '.join(['%s']*len(cols))}) "
                f"ON DUPLICATE KEY UPDATE {placeholders}, `source`=VALUES(`source`)",
                (wt, *vals, *vals),
            )
            if (i + 1) % 50 == 0:
                conn.commit()
                print(f"write {i+1}/{len(pending)}", flush=True)
        conn.commit()
        cur.execute("SELECT COUNT(*) n, SUM(cn_10y IS NOT NULL) cn10 FROM bond_curve_daily")
        print("stat:", cur.fetchone())
    finally:
        conn.close()
    print(f"DONE ok={ok} skip={skipped} err={errors} in {time.time()-t0:.0f}s")
    return 0


t0 = time.time()
if __name__ == "__main__":
    sys.exit(main())
