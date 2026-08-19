#!/usr/bin/env python3
"""
白猪系统 API — 通过技能模块包装数据库查询
复用 white-pig-* 技能的数据库连接模式，不直接暴露原始 DB
字段名已对齐 bindip / aothuser / tokens / tokens_records 实际结构
"""

import sys
sys.path.insert(0, '/root/workspace/ai-agent-platform/lib')

import logging

from fastapi import APIRouter, Query
from fastapi.responses import JSONResponse

from api.common import internal_error

router = APIRouter(prefix="/api/white-pig", tags=["white-pig"])
logger = logging.getLogger("dashboard.white_pig")

import pymysql

def _get_connection():
    try:
        from database_config import create_mysql_connection
        return create_mysql_connection()
    except Exception as e:
        logger.exception("white-pig database connection failed")
        return None

TYPE_NAMES = {0: "普通限时卡", 1: "永久卡", 2: "流量卡", 3: "设备卡", 4: "测试卡", 5: "特殊"}
PERM_NAMES = {0: "普通", 2: "白猪2.0", 3: "多职业卡", 4: "高级卡"}
STATE_NAMES = {-1: "未激活", 0: "正常", 1: "关联卡", 2: "禁用", 3: "被关联卡", 4: "已回收"}

def _tn(t): return TYPE_NAMES.get(t, f"未知({t})")
def _pn(p): return PERM_NAMES.get(p, f"未知({p})")
def _sn(s): return STATE_NAMES.get(s, f"未知({s})")
def _acct(raw):
    """账号字段：数据库存的是 'None' 字符串而非 NULL，回退显示 aothkey"""
    if raw and raw != 'None' and raw.strip():
        return raw.strip()
    return None

# ─── 总览统计 ──────────────────────────────────────────
@router.get("/overview")
async def white_pig_overview():
    conn = _get_connection()
    if not conn:
        return JSONResponse({"error": "数据库连接失败"}, 503)
    try:
        cur = conn.cursor(pymysql.cursors.DictCursor)

        def _cnt(sql, *params):
            cur.execute(sql, params or None)
            row = cur.fetchone()
            return int(list(row.values())[0] or 0) if row else 0

        total_cards = _cnt("SELECT COUNT(*) FROM bindip")
        active_cards = _cnt("SELECT COUNT(*) FROM bindip WHERE state = 0")
        expiring_soon = _cnt("SELECT COUNT(*) FROM bindip WHERE DATE(expiredate) BETWEEN CURDATE() AND DATE_ADD(CURDATE(), INTERVAL 7 DAY) AND state = 0")
        expired = _cnt("SELECT COUNT(*) FROM bindip WHERE DATE(expiredate) < CURDATE() AND state = 0")

        # 卡类型分布
        cur.execute("SELECT iptype, COUNT(*) FROM bindip WHERE state = 0 GROUP BY iptype ORDER BY 2 DESC")
        type_dist = [{"type": r["iptype"], "typeName": _tn(r["iptype"]), "count": list(r.values())[1]} for r in cur.fetchall()]

        today_added = _cnt("SELECT COUNT(*) FROM bindip WHERE DATE(addtime) = CURDATE()")
        total_accounts = _cnt("SELECT COUNT(*) FROM aothuser")
        total_points = float(_cnt("SELECT COALESCE(SUM(tokens), 0) FROM tokens"))
        today_points_change = float(_cnt("SELECT COALESCE(SUM(tokens), 0) FROM tokens_records WHERE DATE(addtime) = CURDATE()"))

        # 权限等级分布
        cur.execute("SELECT bzmir, COUNT(*) FROM bindip WHERE state = 0 GROUP BY bzmir ORDER BY 2 DESC")
        perm_dist = [{"level": r["bzmir"], "levelName": _pn(r["bzmir"]), "count": list(r.values())[1]} for r in cur.fetchall()]

        cur.close(); conn.close()
        return {
            "totalCards": total_cards, "activeCards": active_cards,
            "expiringSoon": expiring_soon, "expired": expired,
            "todayAdded": today_added, "totalAccounts": total_accounts,
            "totalPoints": total_points, "todayPointsChange": today_points_change,
            "cardTypes": type_dist, "permissions": perm_dist,
        }
    except Exception as e:
        try:
            conn.close()
        except Exception:
            pass
        return internal_error(logger, "white-pig overview failed", error=e)

# ─── 卡片搜索 ──────────────────────────────────────────
@router.get("/cards/search")
async def search_cards(
    q: str = Query("", description="搜索关键词"),
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
):
    conn = _get_connection()
    if not conn:
        return JSONResponse({"error": "数据库连接失败"}, 503)
    try:
        cur = conn.cursor(pymysql.cursors.DictCursor)
        offset = (page - 1) * page_size

        if q:
            like = f"%{q}%"
            cur.execute("SELECT COUNT(*) as cnt FROM bindip WHERE aothkey LIKE %s OR bindacct LIKE %s OR bindip LIKE %s OR memo LIKE %s", (like, like, like, like))
            total = cur.fetchone()["cnt"] or 0
            cur.execute(
                "SELECT ID, bindacct, bindip, iptype, bzmir, state, addtime, expiredate, memo, aothkey FROM bindip "
                "WHERE aothkey LIKE %s OR bindacct LIKE %s OR bindip LIKE %s OR memo LIKE %s ORDER BY addtime DESC LIMIT %s OFFSET %s",
                (like, like, like, like, page_size, offset))
        else:
            cur.execute("SELECT COUNT(*) as cnt FROM bindip")
            total = cur.fetchone()["cnt"] or 0
            cur.execute(
                "SELECT ID, bindacct, bindip, iptype, bzmir, state, addtime, expiredate, memo, aothkey FROM bindip "
                "ORDER BY addtime DESC LIMIT %s OFFSET %s", (page_size, offset))

        rows = cur.fetchall()
        cards = []
        for r in rows:
            cards.append({
                "id": r["ID"],
                "aothkey": r.get("aothkey", "") or "",
                "account": r["aothkey"] or f"ID:{r['ID']}",  # aothkey = 账号
                "bindacct": _acct(r["bindacct"]),  # bindacct = 关联账号
                "ip": r["bindip"],
                "typeName": _tn(r["iptype"]),
                "levelName": _pn(r["bzmir"]),
                "state": r["state"],
                "stateName": _sn(r["state"]),
                "addTime": r["addtime"].isoformat() if r["addtime"] else None,
                "expiredate": r["expiredate"].isoformat() if r["expiredate"] else None,
                "memo": r.get("memo", "") or "",
            })

        cur.close(); conn.close()
        return {"cards": cards, "total": total, "page": page, "pageSize": page_size,
                "totalPages": max(1, (total + page_size - 1) // page_size)}
    except Exception as e:
        try:
            conn.close()
        except Exception:
            pass
        return internal_error(logger, "white-pig card search failed", error=e)

# ─── 积分流水 ──────────────────────────────────────────
@router.get("/points/records")
async def points_records(
    aothkey: str = Query("", description="账号aothkey筛选"),
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
):
    conn = _get_connection()
    if not conn:
        return JSONResponse({"error": "数据库连接失败"}, 503)
    try:
        cur = conn.cursor(pymysql.cursors.DictCursor)
        offset = (page - 1) * page_size

        if aothkey:
            cur.execute("SELECT COUNT(*) as cnt FROM tokens_records WHERE aothkey LIKE %s", (f"%{aothkey}%",))
            total = cur.fetchone()["cnt"] or 0
            cur.execute(
                "SELECT r.ID, r.aothkey, r.tokens, r.memo, r.addtime FROM tokens_records r "
                "WHERE r.aothkey LIKE %s ORDER BY r.addtime DESC LIMIT %s OFFSET %s",
                (f"%{aothkey}%", page_size, offset))
        else:
            cur.execute("SELECT COUNT(*) as cnt FROM tokens_records")
            total = cur.fetchone()["cnt"] or 0
            cur.execute(
                "SELECT r.ID, r.aothkey, r.tokens, r.memo, r.addtime FROM tokens_records r "
                "ORDER BY r.addtime DESC LIMIT %s OFFSET %s", (page_size, offset))

        records = []
        for r in cur.fetchall():
            records.append({
                "id": r["ID"],
                "aothkey": r["aothkey"],
                "amount": float(r["tokens"] or 0),
                "memo": r.get("memo", ""),
                "time": r["addtime"].isoformat() if r.get("addtime") else None,
            })

        cur.close(); conn.close()
        return {"records": records, "total": total, "page": page, "pageSize": page_size}
    except Exception as e:
        try:
            conn.close()
        except Exception:
            pass
        return internal_error(logger, "white-pig points records failed", error=e)

# ─── 活跃卡片顶部列表 ──────────────────────────────────
@router.get("/cards/top-active")
async def top_active_cards(limit: int = Query(10, ge=1, le=100)):
    """最近更新的活跃卡片"""
    conn = _get_connection()
    if not conn:
        return JSONResponse({"error": "数据库连接失败"}, 503)
    try:
        cur = conn.cursor(pymysql.cursors.DictCursor)
        cur.execute(
            "SELECT ID, bindacct, bindip, iptype, bzmir, state, addtime, expiredate, memo, aothkey FROM bindip "
            "WHERE state = 0 ORDER BY expiredate ASC LIMIT %s", (limit,))
        rows = cur.fetchall()
        cards = []
        for r in rows:
            cards.append({
                "id": r["ID"],
                "aothkey": r.get("aothkey", "") or "",
                "account": r["aothkey"] or f"ID:{r['ID']}",  # aothkey = 账号
                "bindacct": _acct(r["bindacct"]),  # bindacct = 关联账号
                "ip": r["bindip"],
                "typeName": _tn(r["iptype"]),
                "levelName": _pn(r["bzmir"]),
                "state": r["state"],
                "stateName": _sn(r["state"]),
                "addTime": r["addtime"].isoformat() if r["addtime"] else None,
                "expiredate": r["expiredate"].isoformat() if r["expiredate"] else None,
                "memo": r.get("memo", "") or "",
            })
        cur.close(); conn.close()
        return {"cards": cards}
    except Exception as e:
        try:
            conn.close()
        except Exception:
            pass
        return internal_error(logger, "white-pig top active cards failed", error=e)
