# -*- coding: utf-8 -*-
"""
龙头自动归集器：从 fin-data 既有数据源识别"行业 → 龙头候选"并写入池子。

设计取舍：
- 因 fin-data 主库未维护"股票↔行业"主映射，importer 采用两条路线：
  1) yp_topic 走"题材 = 行业"路线，把 plate_code/plate_name 直接当作 IND_EXT_<plate_code>
     行业写入 industry_categories（source=yp_topic），并按 rank 给候选打分。
  2) org_trade / kline_stats / xuangubao 三类没有自带行业，采用"评分校准器"模式：
     仅对**已经在某些 industry_leaders 行业池里**（被任意 IND_* 收录）的标的，
     按其原行业逐一加分，不会无中生有。
- 所有写入统一走 _upsert_candidate，并通过 store.add_leader / update_leader 自动留痕。
"""

from __future__ import annotations

import logging
from typing import Optional

from .schema import get_connection
from .store import (
    LeaderSource,
    LeaderTag,
    LeaderTier,
    LISTING_CN,
    add_industry,
    add_leader,
    update_leader,
    remove_leader,
    list_leaders,
    list_industries_by_stock,
    _log_history,
    _norm_code,
    _now,
)


log = logging.getLogger("fin-data.industry_leaders.importer")


# 各数据源默认权重（可后续做成配置）
SOURCE_WEIGHTS = {
    LeaderSource.MANUAL: 100,
    LeaderSource.YP_TOPIC: 70,
    LeaderSource.ORG_TRADE: 60,
    LeaderSource.KLINE_STATS: 50,
    LeaderSource.XUANGUBAO: 40,
    LeaderSource.SENTIMENT: 30,
}


# ---------- 评分/降级/退池策略参数（建议作为常量便于回测调参） ----------
DECAY_PER_DAY = 2.0          # 每个交易日 score 自然衰减
DECAY_FLOOR = 0.0            # 最低不衰减到负
DEMOTE_TIER1_BELOW = 200.0   # tier1 降为 tier2 阈值（与升级阈值对称）
DEMOTE_TIER2_BELOW = 120.0   # tier2 降为 tier3 阈值
RETIRE_SOFT_BELOW = 60.0     # 候选 score 跌破并连续 N 日未触发 → 软退池
RETIRE_SILENT_DAYS = 60      # "未触发"窗口（按 history.created_at）

# 多源共振自动入池门槛
ADMIT_WINDOW_DAYS = 5        # 滚动窗口（自然日，不区分交易日）
ADMIT_MIN_SOURCES = 2        # 至少 2 个不同 source 命中
ADMIT_MIN_SCORE = 30.0       # 累计 score_delta 阈值
ADMIT_DEFAULT_INDUSTRY = "IND_EXT_AUTO"  # 找不到所属行业时的兜底专题


# ---------- 共用入口 ----------

def _upsert_candidate(
    industry_code: str,
    industry_name: str,
    stock_code: str,
    stock_name: str,
    source: str,
    reason: str,
    score_delta: float,
    db_path: Optional[str] = None,
) -> dict:
    """统一入口：保证行业存在 → 入池或累加评分。"""
    add_industry(industry_code, industry_name, source=source, db_path=db_path)
    code = _norm_code(stock_code)
    if not code:
        return {"skipped": True, "reason": "empty stock_code"}

    existing = list_leaders(
        industry_code=industry_code, active=True, limit=2000, db_path=db_path,
    )
    hit = next((x for x in existing if x["stock_code"] == code), None)
    if hit:
        new_score = float(hit.get("score") or 0) + float(score_delta)
        if new_score >= 200:
            new_tier = LeaderTier.ABSOLUTE
        elif new_score >= 120:
            new_tier = LeaderTier.SUB
        else:
            new_tier = hit["tier"]
        return update_leader(
            hit["id"], tier=new_tier, score=new_score,
            reason=f"{hit.get('reason') or ''} | {reason}".strip(" |"),
            db_path=db_path,
        )
    return add_leader(
        industry_code=industry_code,
        stock_code=code,
        stock_name=stock_name,
        tier=LeaderTier.CANDIDATE,
        tag=LeaderTag.CANDIDATE,
        source=source,
        reason=reason,
        score=float(score_delta),
        db_path=db_path,
    )


def _bump_score_for_existing(
    stock_code: str,
    stock_name: str,
    source: str,
    reason: str,
    score_delta: float,
    db_path: Optional[str] = None,
    enable_auto_admit: bool = True,
    auto_admit_industry: str = ADMIT_DEFAULT_INDUSTRY,
    auto_admit_industry_name: str = "自动共振池",
    date_str: Optional[str] = None,
) -> list[dict]:
    """
    "评分校准器"模式：仅对该股票已被收录的 IND_* 行业逐一加分，不创建新行业。
    若不在任何 IND_* 池中，且 enable_auto_admit=True，则尝试触发"多源共振入池"
    （写一条 pending 到 history，N 日内多源累计达标后自动入 ADMIT_DEFAULT_INDUSTRY）。
    返回 [{"industry_code": ..., "leader": ..., "auto_admit": bool}]。
    """
    rows = list_industries_by_stock(
        stock_code, active_only=True, listing=LISTING_CN, db_path=db_path,
    )
    out: list[dict] = []
    for r in rows:
        ind = r["industry_code"]
        ind_name = r.get("industry_name") or ind
        upd = _upsert_candidate(
            industry_code=ind, industry_name=ind_name,
            stock_code=stock_code, stock_name=stock_name,
            source=source, reason=reason, score_delta=score_delta,
            db_path=db_path,
        )
        if upd:
            out.append({"industry_code": ind, "leader": upd, "auto_admit": False})

    if not rows and enable_auto_admit:
        admitted = _try_auto_admit(
            stock_code=stock_code, stock_name=stock_name,
            industry_code=auto_admit_industry,
            industry_name=auto_admit_industry_name,
            new_source=source, new_delta=score_delta,
            date_str=date_str or "",
            db_path=db_path,
        )
        if admitted:
            out.append({"industry_code": auto_admit_industry, "leader": admitted, "auto_admit": True})
    return out


# ---------- 评分衰减 / 自动降级 / 软退池 / ST 检测 ----------

def daily_decay(
    date_str: str,
    decay: float = DECAY_PER_DAY,
    skip_sources: tuple[str, ...] = (LeaderSource.MANUAL,),
    db_path: Optional[str] = None,
) -> dict:
    """
    每个交易日给所有在池龙头 score 衰减 `decay` 分。
    手工入池（source=manual）默认不衰减，因人工赋值代表长期判断。
    幂等保护：通过在 history 写一条 'decayed' 记录避免同日重复扣分。
    """
    conn = get_connection(db_path)
    try:
        already = conn.execute(
            "SELECT 1 FROM industry_leader_history "
            "WHERE change_type='decayed' AND substr(created_at,1,10)=? LIMIT 1",
            (date_str,),
        ).fetchone()
        if already:
            return {"date": date_str, "skipped": True, "reason": "already decayed today"}

        sql = "SELECT * FROM industry_leaders WHERE end_date IS NULL"
        if skip_sources:
            placeholders = ",".join("?" * len(skip_sources))
            sql += f" AND source NOT IN ({placeholders})"
            params: list = list(skip_sources)
        else:
            params = []
        rows = conn.execute(sql, params).fetchall()

        n = 0
        now = _now()
        for r in rows:
            old = float(r["score"] or 0)
            new = max(DECAY_FLOOR, old - float(decay))
            if new == old:
                continue
            conn.execute(
                "UPDATE industry_leaders SET score=?, updated_at=? WHERE id=?",
                (new, now, r["id"]),
            )
            _log_history(
                conn, r["id"], r["industry_code"], r["stock_code"],
                "decayed",
                from_value={"score": old},
                to_value={"score": new, "decay": decay},
                note=f"daily_decay {date_str}",
            )
            n += 1
        conn.commit()
        return {"date": date_str, "decayed": n, "total_in_pool": len(rows), "decay_per_day": decay}
    finally:
        conn.close()


def auto_demote_and_retire(
    date_str: str,
    demote_tier1_below: float = DEMOTE_TIER1_BELOW,
    demote_tier2_below: float = DEMOTE_TIER2_BELOW,
    retire_below: float = RETIRE_SOFT_BELOW,
    silent_days: int = RETIRE_SILENT_DAYS,
    skip_sources: tuple[str, ...] = (LeaderSource.MANUAL,),
    db_path: Optional[str] = None,
) -> dict:
    """
    根据 score 阈值自动降级；对长期未被任一信号刷新的低分龙头执行软退池。
    手工入池默认豁免（不会被自动降级/退池），需要人工 PATCH/DELETE。
    """
    demoted = retired = 0
    demoted_items: list[dict] = []
    retired_items: list[dict] = []
    conn = get_connection(db_path)
    try:
        if skip_sources:
            placeholders = ",".join("?" * len(skip_sources))
            sql = f"SELECT * FROM industry_leaders WHERE end_date IS NULL AND source NOT IN ({placeholders})"
            params: list = list(skip_sources)
        else:
            sql = "SELECT * FROM industry_leaders WHERE end_date IS NULL"
            params = []
        rows = conn.execute(sql, params).fetchall()

        for r in rows:
            score = float(r["score"] or 0)
            tier = int(r["tier"])
            new_tier = tier
            if tier == 1 and score < demote_tier1_below:
                new_tier = 2
            elif tier == 2 and score < demote_tier2_below:
                new_tier = 3
            if new_tier != tier:
                try:
                    update_leader(
                        r["id"], tier=new_tier, tag=LeaderTag.SUB if new_tier == 2 else LeaderTag.CANDIDATE,
                        db_path=db_path,
                    )
                except Exception as e:
                    log.warning("auto_demote skip id=%s err=%r", r["id"], e)
                    continue
                demoted += 1
                demoted_items.append({
                    "id": r["id"], "stock_code": r["stock_code"],
                    "stock_name": r["stock_name"], "from_tier": tier,
                    "to_tier": new_tier, "score": score,
                })

        # 软退池：score 低于阈值且 silent_days 内无任何 history 触发
        cutoff = conn.execute(
            "SELECT DATE_SUB(NOW(), INTERVAL %s DAY)", (int(silent_days),)
        ).fetchone()[0]
        # MySQL 返回 datetime，统一归一为 YYYY-MM-DD 字符串，与 created_at[:10] 比较
        cutoff = str(cutoff)[:10] if cutoff else ""
        rows = conn.execute(sql, params).fetchall()
        for r in rows:
            if float(r["score"] or 0) >= retire_below:
                continue
            last_evt = conn.execute(
                """SELECT MAX(created_at) FROM industry_leader_history
                   WHERE leader_id=? AND change_type IN ('added','promoted','score_updated','decayed')""",
                (r["id"],),
            ).fetchone()[0]
            # 仅 added 或者最近事件早于 cutoff 才退；decayed 也算事件，避免新入池立即退
            if last_evt and last_evt[:10] >= cutoff:
                continue
            try:
                remove_leader(r["id"], end_date=date_str, note=f"auto_retire score<{retire_below} silent>{silent_days}d", db_path=db_path)
            except Exception as e:
                log.warning("auto_retire skip id=%s err=%r", r["id"], e)
                continue
            retired += 1
            retired_items.append({
                "id": r["id"], "stock_code": r["stock_code"],
                "stock_name": r["stock_name"], "score": float(r["score"] or 0),
            })
        return {
            "date": date_str,
            "demoted": demoted, "retired": retired,
            "demoted_items": demoted_items[:50],
            "retired_items": retired_items[:50],
        }
    finally:
        conn.close()


def check_st_delist(
    date_str: str,
    db_path: Optional[str] = None,
    only_listing: tuple[str, ...] = (LISTING_CN,),
) -> dict:
    """
    扫描在池标的，结合主库 daily_kline.name 与 kline_stats.name 检查 ST/退市倾向。
    硬触发条件：
    - 名称包含 'ST' 或 '*ST' 或 '退' → 强制退池
    返回受影响标的列表。
    """
    affected: list[dict] = []
    conn = get_connection(db_path)
    try:
        # 拿在池且属于指定 listing 的股票代码
        placeholders = ",".join("?" * len(only_listing))
        rows = conn.execute(
            f"SELECT id, industry_code, stock_code, listing, stock_name "
            f"FROM industry_leaders WHERE end_date IS NULL AND listing IN ({placeholders})",
            list(only_listing),
        ).fetchall()
        if not rows:
            return {"date": date_str, "scanned": 0, "retired": 0, "items": []}

        # 取最近一日股票名（来自 daily_kline / kline_stats，谁有取谁）
        codes = sorted({r["stock_code"] for r in rows})
        name_map: dict[str, str] = {}
        for tbl in ("daily_kline", "kline_stats"):
            try:
                cur = conn.execute(
                    f"SELECT code, name FROM {tbl} WHERE code IN ({','.join('?'*len(codes))}) "
                    f"AND name IS NOT NULL AND name != '' "
                    f"ORDER BY ROWID DESC",
                    codes,
                )
                for cr in cur.fetchall():
                    if cr["code"] not in name_map and cr["name"]:
                        name_map[cr["code"]] = cr["name"]
            except Exception:
                continue

        retired = 0
        for r in rows:
            latest_name = name_map.get(r["stock_code"]) or r["stock_name"] or ""
            up = latest_name.upper().replace(" ", "")
            if "ST" in up or "*ST" in up or "退" in latest_name:
                remove_leader(
                    r["id"], end_date=date_str,
                    note=f"st_or_delist_detected name={latest_name}",
                    db_path=db_path,
                )
                affected.append({
                    "id": r["id"], "industry_code": r["industry_code"],
                    "stock_code": r["stock_code"], "old_name": r["stock_name"],
                    "latest_name": latest_name,
                })
                retired += 1
        return {"date": date_str, "scanned": len(rows), "retired": retired, "items": affected}
    finally:
        conn.close()


# ---------- 多源共振自动入池 ----------

def _try_auto_admit(
    stock_code: str,
    stock_name: str,
    industry_code: str,
    industry_name: str,
    new_source: str,
    new_delta: float,
    date_str: str,
    db_path: Optional[str] = None,
) -> Optional[dict]:
    """
    若该 (stock, industry) 当前不在池，统计 ADMIT_WINDOW_DAYS 内 history 中
    'auto_admit_pending_*' 标记累计：≥ADMIT_MIN_SOURCES 个不同 source 且累计 ≥ADMIT_MIN_SCORE → 入池。
    否则只在 history 写一条 pending 记录积累信号。
    返回新入池 leader（若达成）或 None。
    """
    conn = get_connection(db_path)
    try:
        # 已在池：跳过（应走 _upsert_candidate）
        in_pool = conn.execute(
            "SELECT 1 FROM industry_leaders WHERE industry_code=? AND stock_code=? "
            "AND end_date IS NULL LIMIT 1",
            (industry_code, stock_code),
        ).fetchone()
        if in_pool:
            return None

        # 写一条 pending
        _log_history(
            conn, leader_id=-1, industry_code=industry_code, stock_code=stock_code,
            change_type=f"auto_admit_pending_{new_source}",
            to_value={"delta": new_delta, "source": new_source, "stock_name": stock_name,
                      "industry_name": industry_name, "date": date_str},
            note=f"pending source={new_source} +{new_delta}",
        )
        # 滚动窗口聚合
        cutoff = conn.execute(
            "SELECT DATE_SUB(NOW(), INTERVAL %s DAY)", (int(ADMIT_WINDOW_DAYS),)
        ).fetchone()[0]
        # MySQL 返回 datetime，归一为 YYYY-MM-DD 字符串再进 SQL 比较
        cutoff = str(cutoff)[:10] if cutoff else ""
        cur = conn.execute(
            """SELECT change_type, to_value FROM industry_leader_history
               WHERE industry_code=%s AND stock_code=%s
                 AND change_type LIKE 'auto_admit_pending_%%'
                 AND substr(created_at,1,10) >= %s""",
            (industry_code, stock_code, cutoff),
        )
        sources_seen: set[str] = set()
        total_delta = 0.0
        for row in cur.fetchall():
            ct = row["change_type"]
            src = ct.replace("auto_admit_pending_", "")
            sources_seen.add(src)
            try:
                import json as _json
                tv = _json.loads(row["to_value"] or "{}")
                total_delta += float(tv.get("delta") or 0)
            except Exception:
                pass
        conn.commit()

        if len(sources_seen) >= ADMIT_MIN_SOURCES and total_delta >= ADMIT_MIN_SCORE:
            return _upsert_candidate(
                industry_code=industry_code, industry_name=industry_name,
                stock_code=stock_code, stock_name=stock_name,
                source="auto_consensus",
                reason=f"多源共振入池 sources={sorted(sources_seen)} score={round(total_delta,1)}",
                score_delta=total_delta, db_path=db_path,
            )
        return None
    finally:
        conn.close()


# ---------- 优品题材：题材即行业 ----------

def import_from_yp_topic(
    date_str: str,
    top_per_topic: int = 3,
    db_path: Optional[str] = None,
) -> dict:
    """
    优品题材：把每个 plate 当作一个外部行业 (IND_EXT_<plate_code>)，
    取 stocks[0:top_per_topic] 写入候选龙头，按 rank 给分。
    """
    from core.db import list_yp_topic_by_date

    topics = list_yp_topic_by_date(
        date_str, max_stocks_per_topic=top_per_topic, db_path=db_path,
    )
    rank_score = {1: 30.0, 2: 20.0, 3: 10.0}
    n_upsert = 0
    for t in topics or []:
        plate_code = (t.get("plate_code") or "").strip()
        plate_name = (t.get("plate_name") or "").strip()
        if not plate_code or not plate_name:
            continue
        ind_code = f"IND_EXT_YP_{plate_code}"
        for s in (t.get("stocks") or [])[:top_per_topic]:
            code = (s.get("code") or "").strip()
            name = (s.get("name") or "").strip()
            rank = int(s.get("rank") or 99)
            delta = rank_score.get(rank, 5.0)
            try:
                r = _upsert_candidate(
                    industry_code=ind_code, industry_name=f"题材-{plate_name}",
                    stock_code=code, stock_name=name,
                    source=LeaderSource.YP_TOPIC,
                    reason=f"yp_topic[{date_str}] {plate_name} rank={rank}",
                    score_delta=delta, db_path=db_path,
                )
            except Exception as e:
                log.warning("import_from_yp_topic skip stock=%s err=%r", code, e)
                continue
            if r:
                n_upsert += 1
    return {
        "date": date_str, "source": LeaderSource.YP_TOPIC,
        "topics": len(topics or []), "upserts": n_upsert,
    }


# ---------- 机构买卖：按净买排名给分 ----------

def import_from_org_trade(
    date_str: str,
    top_n: int = 100,
    db_path: Optional[str] = None,
) -> dict:
    """
    机构买卖（东财）：当日净买入 top N，对其已收录的行业池逐一加分。
    rank 1-10:+15；11-30:+10；其余:+5。
    """
    from core.db import list_eastmoney_org_trade_by_date

    rows = list_eastmoney_org_trade_by_date(date_str, db_path=db_path) or []
    rows = rows[:top_n]
    n_upsert = 0
    for r in rows:
        code = (r.get("secucode") or r.get("symbol") or "")
        name = (r.get("security_name_abbr") or r.get("name") or "")
        rank = int(r.get("rank") or 99)
        if rank <= 10:
            delta = 15.0
        elif rank <= 30:
            delta = 10.0
        else:
            delta = 5.0
        try:
            ups = _bump_score_for_existing(
                stock_code=code, stock_name=name,
                source=LeaderSource.ORG_TRADE,
                reason=f"org_trade[{date_str}] rank={rank} netBuy={r.get('net_buy_amt')}",
                score_delta=delta, db_path=db_path, date_str=date_str,
            )
        except Exception as e:
            log.warning("import_from_org_trade skip stock=%s err=%r", code, e)
            continue
        n_upsert += len(ups)
    return {
        "date": date_str, "source": LeaderSource.ORG_TRADE,
        "scanned": len(rows), "upserts": n_upsert,
    }


# ---------- 红K线统计：30 日红K线 / 涨幅 top ----------

def import_from_kline_stats(
    date_str: str,
    top_n: int = 100,
    db_path: Optional[str] = None,
) -> dict:
    """
    红K线统计：取当日 30日红K线天数 top + 30日涨幅 top，对池内标的加分。
    """
    from core.db import list_kline_stats_by_date

    rows_red = list_kline_stats_by_date(
        date_str, order_by="red_days_in_period", limit=top_n, db_path=db_path,
    ) or []
    rows_pct = list_kline_stats_by_date(
        date_str, order_by="period_change_pct", limit=top_n, db_path=db_path,
    ) or []
    n_upsert = 0
    for r in rows_red:
        code = r.get("stock_code") or r.get("code") or r.get("symbol") or r.get("secucode") or ""
        name = r.get("stock_name") or r.get("name") or ""
        try:
            ups = _bump_score_for_existing(
                stock_code=code, stock_name=name,
                source=LeaderSource.KLINE_STATS,
                reason=f"kline[{date_str}] red30={r.get('red_days_in_period')}",
                score_delta=10.0, db_path=db_path, date_str=date_str,
            )
        except Exception as e:
            log.warning("import_from_kline_stats skip stock=%s err=%r", code, e)
            continue
        n_upsert += len(ups)
    for r in rows_pct:
        code = r.get("stock_code") or r.get("code") or r.get("symbol") or r.get("secucode") or ""
        name = r.get("stock_name") or r.get("name") or ""
        try:
            ups = _bump_score_for_existing(
                stock_code=code, stock_name=name,
                source=LeaderSource.KLINE_STATS,
                reason=f"kline[{date_str}] chgPct={r.get('period_change_pct')}",
                score_delta=8.0, db_path=db_path, date_str=date_str,
            )
        except Exception as e:
            log.warning("import_from_kline_stats skip stock=%s err=%r", code, e)
            continue
        n_upsert += len(ups)
    return {
        "date": date_str, "source": LeaderSource.KLINE_STATS,
        "scanned_red": len(rows_red), "scanned_pct": len(rows_pct),
        "upserts": n_upsert,
    }


# ---------- 选股宝涨停池：连板高度 ----------

def import_from_xuangubao(
    date_str: str,
    pool_names: Optional[list[str]] = None,
    db_path: Optional[str] = None,
) -> dict:
    """
    选股宝涨停相关池：连板天数 × 8 加分，对池内标的执行。
    """
    from core.db import list_xuangubao_pool_by_date

    pool_names = pool_names or ["limit_up", "yesterday_limit_up"]
    pool_data = list_xuangubao_pool_by_date(date_str, db_path=db_path)
    pools = (pool_data.get("pools") or {}) if isinstance(pool_data, dict) else {}
    n_upsert = 0
    scanned = 0
    for pn in pool_names:
        for r in pools.get(pn) or []:
            scanned += 1
            code = r.get("symbol") or ""
            name = r.get("stock_chi_name") or ""
            days = int(r.get("limit_up_days") or 1)
            delta = max(8.0 * days, 8.0)
            try:
                ups = _bump_score_for_existing(
                    stock_code=code, stock_name=name,
                    source=LeaderSource.XUANGUBAO,
                    reason=f"xuangubao[{date_str}] {pn} 连板{days}",
                    score_delta=delta, db_path=db_path, date_str=date_str,
                )
            except Exception as e:
                log.warning("import_from_xuangubao skip stock=%s err=%r", code, e)
                continue
            n_upsert += len(ups)
    return {
        "date": date_str, "source": LeaderSource.XUANGUBAO,
        "pools": pool_names, "scanned": scanned, "upserts": n_upsert,
    }


# ---------- 自动池升格建议器 ----------

def suggest_promote_auto_pool(
    min_score: float = 60.0,
    min_history_events: int = 3,
    db_path: Optional[str] = None,
) -> dict:
    """
    扫描 IND_EXT_AUTO 池：分析每只标的的 source 多样性、累计评分、史历事件数，
    给出"建议归类到具体行业"的清单。
    判断维度：
      - score >= min_score：表示反复被多源命中
      - 命中 source 数 >= 2
      - history 事件数 >= min_history_events
    输出建议行业：基于股票最近被命中过的 yp_topic 题材名字
      （从 history.to_value 里的 industry_name 提取）。
    """
    conn = get_connection(db_path)
    try:
        rows = conn.execute(
            "SELECT id, stock_code, stock_name, listing, score, source, reason, start_date "
            "FROM industry_leaders WHERE industry_code='IND_EXT_AUTO' AND end_date IS NULL"
        ).fetchall()

        suggestions: list[dict] = []
        import json as _json
        for r in rows:
            sc = float(r["score"] or 0)
            # 取该 leader 全部 history（含 pending 与 added）
            hist = conn.execute(
                "SELECT change_type, to_value, created_at FROM industry_leader_history "
                "WHERE stock_code=? ORDER BY id DESC LIMIT 50",
                (r["stock_code"],),
            ).fetchall()

            sources_seen: set[str] = set()
            ind_hint: dict[str, int] = {}  # industry_name -> 命中次数（来自 yp_topic 题材）
            for h in hist:
                ct = h["change_type"]
                if ct.startswith("auto_admit_pending_"):
                    sources_seen.add(ct.replace("auto_admit_pending_", ""))
                try:
                    tv = _json.loads(h["to_value"] or "{}")
                except Exception:
                    tv = {}
                src = tv.get("source")
                if src:
                    sources_seen.add(src)
                ind_name = tv.get("industry_name")
                if ind_name and "题材-" in str(ind_name):
                    ind_hint[ind_name] = ind_hint.get(ind_name, 0) + 1

            if sc < min_score or len(sources_seen) < 2 or len(hist) < min_history_events:
                continue
            top_hint = sorted(ind_hint.items(), key=lambda x: -x[1])[:3]
            suggestions.append({
                "leader_id": r["id"],
                "stock_code": r["stock_code"],
                "stock_name": r["stock_name"],
                "listing": r["listing"],
                "score": sc,
                "sources": sorted(sources_seen),
                "history_events": len(hist),
                "industry_hints": [{"name": n, "count": c} for n, c in top_hint],
            })
        suggestions.sort(key=lambda x: -x["score"])
        return {
            "total_in_auto_pool": len(rows),
            "suggested": len(suggestions),
            "items": suggestions,
        }
    finally:
        conn.close()


# ---------- 一键全跑 ----------

def import_all(
    date_str: str,
    db_path: Optional[str] = None,
    enable_decay: bool = True,
    enable_demote: bool = True,
    enable_st_check: bool = True,
) -> dict:
    """
    一键执行：衰减 → 多源加分 → ST/退市清理 → 自动降级/软退池。
    顺序是关键：先 decay 再加分；最后才做降级/退池，让今日加分先生效。
    """
    results: dict = {}
    if enable_decay:
        results["decay"] = daily_decay(date_str, db_path=db_path)
    results["yp_topic"]  = import_from_yp_topic(date_str, db_path=db_path)
    results["org_trade"] = import_from_org_trade(date_str, db_path=db_path)
    results["kline"]     = import_from_kline_stats(date_str, db_path=db_path)
    results["xuangubao"] = import_from_xuangubao(date_str, db_path=db_path)
    if enable_st_check:
        results["st_check"] = check_st_delist(date_str, db_path=db_path)
    if enable_demote:
        results["demote"]  = auto_demote_and_retire(date_str, db_path=db_path)
    return {"date": date_str, "results": results}
