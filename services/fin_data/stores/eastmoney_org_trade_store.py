"""机构买卖（东财）数据访问。"""

import json
from datetime import datetime
from typing import Optional

from core import new_read
from core.db_config import FIN_DATA_LEGACY_WRITE
from core.db_connection import get_connection


def upsert_eastmoney_org_trade_day(
    date_str: str,
    items: list[dict],
    db_path: Optional[str] = None,
) -> int:
    """
    按日替换机构买卖数据：先删除该 date 下所有行，再按 items 顺序插入并写 rank。
    items 为东财接口 result.data 中的元素。
    """
    if not items:
        return 0
    from core.db import BEIJING_TZ, _dual, init_db

    n = 0
    ok = True
    if FIN_DATA_LEGACY_WRITE or db_path is not None:
        init_db(db_path)
        conn = get_connection(db_path)
        ok = False
        try:
            conn.execute("DELETE FROM eastmoney_org_trade WHERE date = ?", (date_str,))
            created_at = datetime.now(BEIJING_TZ).strftime("%Y-%m-%dT%H:%M:%S+08:00")
            rows: list[tuple] = []
            for idx, it in enumerate(items):
                secucode = (it.get("SECUCODE") or "").strip()
                security_code = (it.get("SECURITY_CODE") or "").strip()
                security_name_abbr = (it.get("SECURITY_NAME_ABBR") or "").strip()
                if not secucode or not security_code or not security_name_abbr:
                    continue
                close_price = it.get("CLOSE_PRICE")
                change_rate = it.get("CHANGE_RATE")
                buy_amt = it.get("BUY_AMT")
                sell_amt = it.get("SELL_AMT")
                net_buy_amt = it.get("NET_BUY_AMT")
                explanation = it.get("EXPLANATION") or ""
                market = it.get("MARKET") or ""
                buy_count = it.get("BUY_COUNT")
                sell_count = it.get("SELL_COUNT")
                raw_json = json.dumps(it, ensure_ascii=False)
                rows.append(
                    (
                        date_str,
                        secucode,
                        security_code,
                        security_name_abbr,
                        close_price,
                        change_rate,
                        buy_amt,
                        sell_amt,
                        net_buy_amt,
                        explanation,
                        market,
                        buy_count,
                        sell_count,
                        idx,
                        raw_json,
                        created_at,
                    )
                )
            if not rows:
                conn.commit()
                n = 0
                ok = True
            else:
                conn.executemany(
                    """
                    INSERT INTO eastmoney_org_trade (
                        date, secucode, security_code, security_name_abbr,
                        close_price, change_rate, buy_amt, sell_amt, net_buy_amt,
                        explanation, market, buy_count, sell_count,
                        rank, raw_json, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    rows,
                )
                conn.commit()
                n = len(rows)
                ok = True
        finally:
            conn.close()
    if ok:
        _dual("dragon_tiger", "write_dragon_tiger", date_str, items, db_path=db_path)
    return n


def list_eastmoney_org_trade_dates(
    db_path: Optional[str] = None,
) -> list[str]:
    """机构买卖已有数据的日期列表，按日期降序。"""
    from core.db import _try_new, init_db

    hit = _try_new(db_path, new_read.list_dragon_tiger_dates)
    if hit is not None:
        return hit
    init_db(db_path)
    conn = get_connection(db_path)
    try:
        cur = conn.execute(
            "SELECT DISTINCT date FROM eastmoney_org_trade ORDER BY date DESC"
        )
        return [r[0] for r in cur.fetchall()]
    finally:
        conn.close()


def list_eastmoney_org_trade_by_date(
    date_str: str,
    db_path: Optional[str] = None,
) -> list[dict]:
    """
    按日期返回机构买卖列表，按净买入排序（rank 升序）。
    字段统一为 symbol/name/net_buy_amt 等，便于前端展示。
    """
    from core.db import _try_new, init_db

    hit = _try_new(db_path, new_read.list_dragon_tiger_by_date, date_str)
    if hit is not None:
        return hit
    init_db(db_path)
    conn = get_connection(db_path)
    try:
        cur = conn.execute(
            """
            SELECT date, secucode, security_code, security_name_abbr,
                   close_price, change_rate, buy_amt, sell_amt, net_buy_amt,
                   explanation, market, buy_count, sell_count, rank, raw_json
            FROM eastmoney_org_trade
            WHERE date = ?
            ORDER BY rank ASC
            """,
            (date_str,),
        )
        rows = cur.fetchall()
        out: list[dict] = []
        for r in rows:
            d = {
                "date": r["date"],
                "secucode": r["secucode"],
                "security_code": r["security_code"],
                "security_name_abbr": r["security_name_abbr"],
                "symbol": r["secucode"],
                "name": r["security_name_abbr"],
                "close_price": r["close_price"],
                "change_rate": r["change_rate"],
                "buy_amt": r["buy_amt"],
                "sell_amt": r["sell_amt"],
                "net_buy_amt": r["net_buy_amt"],
                "explanation": r["explanation"],
                "market": r["market"],
                "buy_count": r["buy_count"],
                "sell_count": r["sell_count"],
                "rank": r["rank"],
            }
            raw = r["raw_json"]
            if raw:
                try:
                    d["raw"] = json.loads(raw)
                except Exception:
                    d["raw"] = None
            out.append(d)
        return out
    finally:
        conn.close()


def search_eastmoney_org_trade(
    keyword: str,
    limit: int = 100,
    db_path: Optional[str] = None,
) -> list[dict]:
    """
    按股票代码、简称、上榜原因模糊匹配。
    """
    if not keyword or not keyword.strip():
        return []
    from core.db import _try_new, init_db

    hit = _try_new(db_path, new_read.search_dragon_tiger, keyword, limit)
    if hit is not None:
        return hit
    init_db(db_path)
    conn = get_connection(db_path)
    try:
        kw = f"%{keyword.strip()}%"
        cur = conn.execute(
            """
            SELECT date, secucode, security_code, security_name_abbr,
                   close_price, change_rate, buy_amt, sell_amt, net_buy_amt,
                   explanation, market, buy_count, sell_count, rank
            FROM eastmoney_org_trade
            WHERE security_code LIKE ?
               OR security_name_abbr LIKE ?
               OR explanation LIKE ?
            ORDER BY date DESC, net_buy_amt DESC
            LIMIT ?
            """,
            (kw, kw, kw, limit),
        )
        rows = cur.fetchall()
        out: list[dict] = []
        for r in rows:
            out.append(
                {
                    "date": r["date"],
                    "secucode": r["secucode"],
                    "security_code": r["security_code"],
                    "security_name_abbr": r["security_name_abbr"],
                    "symbol": r["secucode"],
                    "name": r["security_name_abbr"],
                    "close_price": r["close_price"],
                    "change_rate": r["change_rate"],
                    "buy_amt": r["buy_amt"],
                    "sell_amt": r["sell_amt"],
                    "net_buy_amt": r["net_buy_amt"],
                    "explanation": r["explanation"],
                    "market": r["market"],
                    "buy_count": r["buy_count"],
                    "sell_count": r["sell_count"],
                    "rank": r["rank"],
                }
            )
        return out
    finally:
        conn.close()


def count_eastmoney_org_trade_by_date(
    date_str: str,
    db_path: Optional[str] = None,
) -> int:
    """某日机构买卖条数。"""
    from core.db import _try_new, init_db

    hit = _try_new(db_path, new_read.count_dragon_tiger_by_date, date_str)
    if hit is not None:
        return hit
    init_db(db_path)
    conn = get_connection(db_path)
    try:
        cur = conn.execute(
            "SELECT COUNT(*) FROM eastmoney_org_trade WHERE date = ?",
            (date_str,),
        )
        row = cur.fetchone()
        return int(row[0]) if row else 0
    finally:
        conn.close()
