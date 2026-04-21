# -*- coding: utf-8 -*-
"""
industry_leaders CRUD 与查询。

设计原则：
- 所有写入都同步在 industry_leader_history 留痕。
- "在池"判断：end_date IS NULL。
- stock_code 统一为 6 位字符串，调用方传入带后缀也能容错。
"""

from __future__ import annotations

import json
from datetime import datetime, timezone, timedelta
from enum import IntEnum
from typing import Any, Optional

from .schema import get_connection

BEIJING_TZ = timezone(timedelta(hours=8))


class LeaderTier(IntEnum):
    ABSOLUTE = 1   # 绝对龙头
    SUB = 2        # 次龙头
    CANDIDATE = 3  # 候选


class LeaderTag:
    ABSOLUTE = "absolute"
    SUB = "sub"
    CANDIDATE = "candidate"
    FALLEN_ANGEL = "fallen_angel"  # 曾经的龙头但已退池


class LeaderSource:
    MANUAL = "manual"
    YP_TOPIC = "yp_topic"
    ORG_TRADE = "eastmoney_org_trade"
    KLINE_STATS = "kline_stats"
    XUANGUBAO = "xuangubao_pool"
    SENTIMENT = "sentiment_popular"


def _now() -> str:
    return datetime.now(BEIJING_TZ).strftime("%Y-%m-%d %H:%M:%S")


def _today() -> str:
    return datetime.now(BEIJING_TZ).strftime("%Y-%m-%d")


def _norm_code(code: str) -> str:
    if not code:
        return ""
    digits = "".join(c for c in str(code) if c.isdigit())
    return digits[:6] if len(digits) >= 6 else str(code).strip()


def _row_to_dict(row) -> dict:
    if row is None:
        return None
    d = dict(row)
    if d.get("extra_json"):
        try:
            d["extra"] = json.loads(d["extra_json"])
        except Exception:
            d["extra"] = None
    return d


def _log_history(
    conn,
    leader_id: int,
    industry_code: str,
    stock_code: str,
    change_type: str,
    from_value: Optional[dict] = None,
    to_value: Optional[dict] = None,
    note: Optional[str] = None,
) -> None:
    conn.execute(
        """INSERT INTO industry_leader_history
           (leader_id, industry_code, stock_code, change_type, from_value, to_value, note, created_at)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
        (
            leader_id,
            industry_code,
            stock_code,
            change_type,
            json.dumps(from_value, ensure_ascii=False) if from_value else None,
            json.dumps(to_value, ensure_ascii=False) if to_value else None,
            note,
            _now(),
        ),
    )


# ---------- 行业 ----------

def add_industry(
    code: str,
    name: str,
    parent_code: Optional[str] = None,
    level: int = 1,
    source: str = "manual",
    description: Optional[str] = None,
    db_path: Optional[str] = None,
) -> dict:
    """新增或更新行业（按 code upsert）。"""
    now = _now()
    conn = get_connection(db_path)
    try:
        conn.execute(
            """INSERT INTO industry_categories
               (code, name, parent_code, level, source, description, created_at, updated_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?)
               ON CONFLICT(code) DO UPDATE SET
                 name=excluded.name,
                 parent_code=excluded.parent_code,
                 level=excluded.level,
                 source=excluded.source,
                 description=excluded.description,
                 updated_at=excluded.updated_at""",
            (code, name, parent_code, level, source, description, now, now),
        )
        conn.commit()
        return get_industry(code, db_path=db_path)
    finally:
        conn.close()


def list_industries(
    level: Optional[int] = None,
    parent_code: Optional[str] = None,
    db_path: Optional[str] = None,
) -> list[dict]:
    conn = get_connection(db_path)
    try:
        where = []
        params: list[Any] = []
        if level is not None:
            where.append("level=?")
            params.append(level)
        if parent_code:
            where.append("parent_code=?")
            params.append(parent_code)
        sql = "SELECT * FROM industry_categories"
        if where:
            sql += " WHERE " + " AND ".join(where)
        sql += " ORDER BY level ASC, code ASC"
        rows = conn.execute(sql, params).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


def get_industry(code: str, db_path: Optional[str] = None) -> Optional[dict]:
    conn = get_connection(db_path)
    try:
        row = conn.execute(
            "SELECT * FROM industry_categories WHERE code=?", (code,)
        ).fetchone()
        return dict(row) if row else None
    finally:
        conn.close()


# ---------- 龙头股 ----------

def add_leader(
    industry_code: str,
    stock_code: str,
    stock_name: str,
    tier: int = LeaderTier.CANDIDATE,
    tag: str = LeaderTag.CANDIDATE,
    source: str = LeaderSource.MANUAL,
    reason: Optional[str] = None,
    score: float = 0.0,
    start_date: Optional[str] = None,
    extra: Optional[dict] = None,
    db_path: Optional[str] = None,
) -> dict:
    """新增龙头股入池。若同一 (industry, stock, start_date) 已存在则忽略。"""
    code = _norm_code(stock_code)
    start = start_date or _today()
    now = _now()
    extra_json = json.dumps(extra, ensure_ascii=False) if extra else None

    conn = get_connection(db_path)
    try:
        cur = conn.execute(
            """INSERT OR IGNORE INTO industry_leaders
               (industry_code, stock_code, stock_name, tier, tag, source, reason, score,
                start_date, end_date, extra_json, created_at, updated_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, ?, ?, ?)""",
            (
                industry_code, code, stock_name, int(tier), tag, source,
                reason, float(score), start, extra_json, now, now,
            ),
        )
        if cur.rowcount > 0:
            leader_id = cur.lastrowid
            _log_history(
                conn, leader_id, industry_code, code, "added",
                to_value={
                    "tier": int(tier), "tag": tag, "source": source,
                    "score": float(score), "reason": reason,
                },
            )
        else:
            row = conn.execute(
                """SELECT id FROM industry_leaders
                   WHERE industry_code=? AND stock_code=? AND start_date=?""",
                (industry_code, code, start),
            ).fetchone()
            leader_id = row["id"] if row else None
        conn.commit()
    finally:
        conn.close()

    return get_leader(leader_id, db_path=db_path) if leader_id else None


def get_leader(leader_id: int, db_path: Optional[str] = None) -> Optional[dict]:
    conn = get_connection(db_path)
    try:
        row = conn.execute(
            "SELECT * FROM industry_leaders WHERE id=?", (leader_id,)
        ).fetchone()
        return _row_to_dict(row)
    finally:
        conn.close()


def update_leader(
    leader_id: int,
    tier: Optional[int] = None,
    tag: Optional[str] = None,
    reason: Optional[str] = None,
    score: Optional[float] = None,
    extra: Optional[dict] = None,
    db_path: Optional[str] = None,
) -> Optional[dict]:
    """更新龙头属性（升降级、改备注、刷新评分等），自动记录历史。"""
    conn = get_connection(db_path)
    try:
        before = conn.execute(
            "SELECT * FROM industry_leaders WHERE id=?", (leader_id,)
        ).fetchone()
        if not before:
            return None
        before = dict(before)

        sets, params, change_type = [], [], "score_updated"
        if tier is not None and int(tier) != before["tier"]:
            sets.append("tier=?")
            params.append(int(tier))
            change_type = "promoted" if int(tier) < before["tier"] else "demoted"
        if tag is not None and tag != before["tag"]:
            sets.append("tag=?")
            params.append(tag)
        if reason is not None:
            sets.append("reason=?")
            params.append(reason)
        if score is not None:
            sets.append("score=?")
            params.append(float(score))
        if extra is not None:
            sets.append("extra_json=?")
            params.append(json.dumps(extra, ensure_ascii=False))

        if not sets:
            return _row_to_dict(before)

        sets.append("updated_at=?")
        params.append(_now())
        params.append(leader_id)
        conn.execute(
            f"UPDATE industry_leaders SET {', '.join(sets)} WHERE id=?", params
        )
        _log_history(
            conn, leader_id, before["industry_code"], before["stock_code"],
            change_type, from_value=before, to_value={
                "tier": tier, "tag": tag, "score": score, "reason": reason,
            },
        )
        conn.commit()
    finally:
        conn.close()

    return get_leader(leader_id, db_path=db_path)


def remove_leader(
    leader_id: int,
    end_date: Optional[str] = None,
    note: Optional[str] = None,
    db_path: Optional[str] = None,
) -> bool:
    """退池：写 end_date，并降级为 fallen_angel。"""
    end = end_date or _today()
    now = _now()
    conn = get_connection(db_path)
    try:
        before = conn.execute(
            "SELECT * FROM industry_leaders WHERE id=?", (leader_id,)
        ).fetchone()
        if not before:
            return False
        before = dict(before)
        conn.execute(
            """UPDATE industry_leaders
               SET end_date=?, tag=?, updated_at=?
               WHERE id=?""",
            (end, LeaderTag.FALLEN_ANGEL, now, leader_id),
        )
        _log_history(
            conn, leader_id, before["industry_code"], before["stock_code"],
            "removed", from_value=before,
            to_value={"end_date": end, "tag": LeaderTag.FALLEN_ANGEL},
            note=note,
        )
        conn.commit()
        return True
    finally:
        conn.close()


def list_leaders(
    industry_code: Optional[str] = None,
    tier: Optional[int] = None,
    tag: Optional[str] = None,
    active: Optional[bool] = True,
    limit: int = 200,
    offset: int = 0,
    db_path: Optional[str] = None,
) -> list[dict]:
    """列出龙头池：默认仅返回在池标的（end_date IS NULL）。"""
    where, params = [], []
    if industry_code:
        where.append("industry_code=?")
        params.append(industry_code)
    if tier is not None:
        where.append("tier=?")
        params.append(int(tier))
    if tag:
        where.append("tag=?")
        params.append(tag)
    if active is True:
        where.append("end_date IS NULL")
    elif active is False:
        where.append("end_date IS NOT NULL")

    sql = "SELECT * FROM industry_leaders"
    if where:
        sql += " WHERE " + " AND ".join(where)
    sql += " ORDER BY tier ASC, score DESC, updated_at DESC LIMIT ? OFFSET ?"
    params.extend([limit, offset])

    conn = get_connection(db_path)
    try:
        rows = conn.execute(sql, params).fetchall()
        return [_row_to_dict(r) for r in rows]
    finally:
        conn.close()


def list_active_leaders_by_industry(
    industry_code: str,
    db_path: Optional[str] = None,
) -> list[dict]:
    """供 strategies 调用：取某行业当前在池龙头，按 tier+score 排序。"""
    return list_leaders(
        industry_code=industry_code, active=True, limit=500, db_path=db_path,
    )


def list_industries_by_stock(
    stock_code: str,
    active_only: bool = True,
    db_path: Optional[str] = None,
) -> list[dict]:
    """反查：某只股票被列为哪些行业的龙头。"""
    code = _norm_code(stock_code)
    where = ["l.stock_code=?"]
    params: list[Any] = [code]
    if active_only:
        where.append("l.end_date IS NULL")

    sql = f"""
        SELECT l.*, c.name AS industry_name, c.level AS industry_level
        FROM industry_leaders l
        LEFT JOIN industry_categories c ON c.code = l.industry_code
        WHERE {' AND '.join(where)}
        ORDER BY l.tier ASC, l.score DESC
    """
    conn = get_connection(db_path)
    try:
        rows = conn.execute(sql, params).fetchall()
        return [_row_to_dict(r) for r in rows]
    finally:
        conn.close()


def get_leader_history(
    leader_id: Optional[int] = None,
    stock_code: Optional[str] = None,
    limit: int = 100,
    db_path: Optional[str] = None,
) -> list[dict]:
    where, params = [], []
    if leader_id is not None:
        where.append("leader_id=?")
        params.append(leader_id)
    if stock_code:
        where.append("stock_code=?")
        params.append(_norm_code(stock_code))
    sql = "SELECT * FROM industry_leader_history"
    if where:
        sql += " WHERE " + " AND ".join(where)
    sql += " ORDER BY id DESC LIMIT ?"
    params.append(limit)

    conn = get_connection(db_path)
    try:
        rows = conn.execute(sql, params).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()
