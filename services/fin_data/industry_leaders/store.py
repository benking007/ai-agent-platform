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


# 上市地：A 股/北交所 与 港股（美股不入池）
LISTING_CN = "CN"
LISTING_HK = "HK"


def _now() -> str:
    return datetime.now(BEIJING_TZ).strftime("%Y-%m-%d %H:%M:%S")


def _today() -> str:
    return datetime.now(BEIJING_TZ).strftime("%Y-%m-%d")


def _norm_cn_code(code: str) -> str:
    """A 股/北交所：统一为 6 位数字代码（兼容带后缀）。"""
    if not code or not isinstance(code, str):
        return ""
    digits = "".join(c for c in str(code) if c.isdigit())
    if len(digits) >= 6:
        return digits[:6]
    return str(code).strip().upper()


def _norm_hk_code(code: str) -> str:
    """港股：5 位数字代码（前导零），兼容 700 / 00700 / 01801.HK / 01801.hk。"""
    if not code or not isinstance(code, str):
        return ""
    s = str(code).strip().upper()
    if ".HK" in s:
        s = s.split(".HK")[0].strip()
    digits = "".join(c for c in s if c.isdigit())
    if not digits:
        return ""
    if len(digits) > 5:
        digits = digits[-5:]
    return digits.zfill(5)


def normalize_stock(stock_code: str, listing: Optional[str] = None) -> tuple[str, str]:
    """
    返回 (规范化代码, listing)。
    listing 为 CN/HK 时强制按该市场解析；为 None 时自动推断（含 .HK 后缀 → HK；纯数字且≤5位 → HK）。
    """
    raw = (stock_code or "").strip()
    if not raw:
        return "", LISTING_CN
    lst = (listing or "").strip().upper() or None
    if lst == LISTING_HK:
        return _norm_hk_code(raw), LISTING_HK
    if lst == LISTING_CN:
        return _norm_cn_code(raw), LISTING_CN
    if ".HK" in raw or ".hk" in raw:
        return _norm_hk_code(raw), LISTING_HK
    digits = "".join(c for c in raw if c.isdigit())
    if digits and len(digits) <= 5:
        return _norm_hk_code(raw), LISTING_HK
    return _norm_cn_code(raw), LISTING_CN


def _norm_code(code: str) -> str:
    """兼容旧代码：仅按 A 股规则规范化（策略层 A 股字段）。"""
    c, _ = normalize_stock(code, LISTING_CN)
    return c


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
    listing: Optional[str] = None,
    db_path: Optional[str] = None,
) -> dict:
    """新增龙头股入池。若同一 (industry, stock, listing, start_date) 已存在则忽略。"""
    code, lst = normalize_stock(stock_code, listing)
    if not code:
        raise ValueError("empty stock_code after normalize")
    start = start_date or _today()
    now = _now()
    extra_json = json.dumps(extra, ensure_ascii=False) if extra else None

    conn = get_connection(db_path)
    try:
        cur = conn.execute(
            """INSERT OR IGNORE INTO industry_leaders
               (industry_code, stock_code, stock_name, listing, tier, tag, source, reason, score,
                start_date, end_date, extra_json, created_at, updated_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, ?, ?, ?)""",
            (
                industry_code, code, stock_name, lst, int(tier), tag, source,
                reason, float(score), start, extra_json, now, now,
            ),
        )
        if cur.rowcount > 0:
            leader_id = cur.lastrowid
            _log_history(
                conn, leader_id, industry_code, code, "added",
                to_value={
                    "listing": lst, "tier": int(tier), "tag": tag, "source": source,
                    "score": float(score), "reason": reason,
                },
            )
        else:
            row = conn.execute(
                """SELECT id FROM industry_leaders
                   WHERE industry_code=? AND stock_code=? AND listing=? AND start_date=?""",
                (industry_code, code, lst, start),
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
    listing: Optional[str] = None,
    limit: int = 200,
    offset: int = 0,
    db_path: Optional[str] = None,
) -> list[dict]:
    """列出龙头池：默认仅返回在池标的（end_date IS NULL）。listing=CN|HK 筛选上市地。"""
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
    if listing in (LISTING_CN, LISTING_HK):
        where.append("listing=?")
        params.append(listing)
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
    listing: Optional[str] = None,
    db_path: Optional[str] = None,
) -> list[dict]:
    """反查：某只股票被列为哪些行业的龙头。listing 指定 CN/HK；未指定则同时尝试 A 股与港股规范化。"""
    pairs: list[tuple[str, str]] = []
    if listing in (LISTING_CN, LISTING_HK):
        c, lst = normalize_stock(stock_code, listing)
        if c:
            pairs.append((c, lst))
    else:
        raw = (stock_code or "").strip()
        digits = "".join(c for c in raw if c.isdigit())
        c1, l1 = normalize_stock(stock_code, LISTING_CN)
        if c1:
            pairs.append((c1, l1))
        # 仅当明显为港股写法时才追加 HK 查询，避免 6 位 A 股被误截成 5 位港股码
        if ".HK" in raw or ".hk" in raw or (digits and len(digits) <= 5):
            c2, l2 = normalize_stock(stock_code, LISTING_HK)
            if c2 and (c2, l2) not in pairs:
                pairs.append((c2, l2))

    if not pairs:
        return []

    or_clauses = ["(l.stock_code=? AND l.listing=?)"] * len(pairs)
    params: list[Any] = []
    for c, lst in pairs:
        params.extend([c, lst])
    where_sql = " OR ".join(or_clauses)
    if active_only:
        where_sql = f"({where_sql}) AND l.end_date IS NULL"

    sql = f"""
        SELECT l.*, c.name AS industry_name, c.level AS industry_level
        FROM industry_leaders l
        LEFT JOIN industry_categories c ON c.code = l.industry_code
        WHERE {where_sql}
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
    listing: Optional[str] = None,
    limit: int = 100,
    db_path: Optional[str] = None,
) -> list[dict]:
    where, params = [], []
    if leader_id is not None:
        where.append("leader_id=?")
        params.append(leader_id)
    if stock_code:
        if listing in (LISTING_CN, LISTING_HK):
            c, lst = normalize_stock(stock_code, listing)
            where.append("(stock_code=? AND listing=?)")
            params.extend([c, lst])
        else:
            c1, l1 = normalize_stock(stock_code, LISTING_CN)
            c2, l2 = normalize_stock(stock_code, LISTING_HK)
            or_parts = []
            if c1:
                or_parts.append("(stock_code=? AND listing=?)")
                params.extend([c1, l1])
            if c2 and (c2, l2) != (c1, l1):
                or_parts.append("(stock_code=? AND listing=?)")
                params.extend([c2, l2])
            if or_parts:
                where.append("(" + " OR ".join(or_parts) + ")")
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


def diff_pool(
    from_date: str,
    to_date: str,
    industry_code: Optional[str] = None,
    listing: Optional[str] = None,
    include_silent: bool = True,
    db_path: Optional[str] = None,
) -> dict:
    """
    对比两个日期之间的池子变化（基于 industry_leader_history）。
    输出：
      - added:    在 (from, to] 期间新入池
      - removed:  在 (from, to] 期间退池（end_date in 区间）
      - promoted: 在区间内升 tier
      - demoted:  在区间内降 tier
      - silent:   from 之前已在池且 to 仍在池，但区间内无任何 history 事件
    所有结果按 industry_code 聚合便于阅读。
    """
    conn = get_connection(db_path)
    try:
        # 1) added：history 中区间内 change_type='added'
        params: list = [from_date, to_date]
        sql = ("SELECT h.id AS h_id, h.leader_id, h.industry_code AS industry_code, "
               "h.stock_code AS stock_code, h.change_type, h.created_at, h.to_value, "
               "l.listing AS listing, l.stock_name AS stock_name "
               "FROM industry_leader_history h "
               "LEFT JOIN industry_leaders l ON l.id=h.leader_id "
               "WHERE h.change_type='added' AND substr(h.created_at,1,10) > ? "
               "AND substr(h.created_at,1,10) <= ?")
        if industry_code:
            sql += " AND h.industry_code=?"
            params.append(industry_code)
        added = [dict(r) for r in conn.execute(sql, params).fetchall()]
        if listing:
            added = [r for r in added if (r.get("listing") or "CN") == listing]

        # 2) removed：industry_leaders 中 end_date 在区间
        params = [from_date, to_date]
        sql = ("SELECT id, industry_code, stock_code, stock_name, listing, tier, score, end_date "
               "FROM industry_leaders WHERE end_date > ? AND end_date <= ?")
        if industry_code:
            sql += " AND industry_code=?"
            params.append(industry_code)
        if listing:
            sql += " AND listing=?"
            params.append(listing)
        removed = [dict(r) for r in conn.execute(sql, params).fetchall()]

        # 3) promoted / demoted
        params = [from_date, to_date]
        sql = ("SELECT h.id AS h_id, h.leader_id, h.industry_code AS industry_code, "
               "h.stock_code AS stock_code, h.change_type, h.created_at, "
               "h.from_value, h.to_value, l.listing AS listing, "
               "l.stock_name AS stock_name "
               "FROM industry_leader_history h "
               "LEFT JOIN industry_leaders l ON l.id=h.leader_id "
               "WHERE h.change_type IN ('promoted','demoted') "
               "AND substr(h.created_at,1,10) > ? AND substr(h.created_at,1,10) <= ?")
        if industry_code:
            sql += " AND h.industry_code=?"
            params.append(industry_code)
        rows = [dict(r) for r in conn.execute(sql, params).fetchall()]
        if listing:
            rows = [r for r in rows if (r.get("listing") or "CN") == listing]
        promoted = [r for r in rows if r["change_type"] == "promoted"]
        demoted  = [r for r in rows if r["change_type"] == "demoted"]

        silent: list[dict] = []
        if include_silent:
            # 4) silent: from 之前已在池且 to 仍在池，且区间内无 history
            params = [from_date, to_date]
            sql = ("SELECT id, industry_code, stock_code, stock_name, listing, tier, score "
                   "FROM industry_leaders WHERE start_date <= ? "
                   "AND (end_date IS NULL OR end_date > ?)")
            if industry_code:
                sql += " AND industry_code=?"
                params.append(industry_code)
            if listing:
                sql += " AND listing=?"
                params.append(listing)
            survivors = [dict(r) for r in conn.execute(sql, params).fetchall()]

            params = [from_date, to_date]
            sql = ("SELECT DISTINCT leader_id FROM industry_leader_history "
                   "WHERE substr(created_at,1,10) > ? AND substr(created_at,1,10) <= ?")
            if industry_code:
                sql += " AND industry_code=?"
                params.append(industry_code)
            changed_ids = {r["leader_id"] for r in conn.execute(sql, params).fetchall()}
            silent = [s for s in survivors if s["id"] not in changed_ids]

        return {
            "from": from_date, "to": to_date,
            "industry_code": industry_code, "listing": listing,
            "added":    added,
            "removed":  removed,
            "promoted": promoted,
            "demoted":  demoted,
            "silent":   silent,
            "summary": {
                "added": len(added), "removed": len(removed),
                "promoted": len(promoted), "demoted": len(demoted),
                "silent": len(silent) if include_silent else None,
            },
        }
    finally:
        conn.close()
