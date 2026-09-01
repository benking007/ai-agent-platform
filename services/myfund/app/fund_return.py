# -*- coding: utf-8 -*-
"""自选基金区间收益持久化：按净值日期变化驱动重算。

当日净值/涨幅（nav/nav_date/change_pct）由 ``/watchlist/funds`` 实时穿透 iFund 获取，
不落缓存；区间收益（ret_3m/6m/12m）依赖历史净值序列重算，成本高、一天只变一次，
因此由本模块的后台任务定期检查：iFund 最新 nav_date 与 ``fund_nav_return`` 记录不同
才重算并持久化。重算失败只影响当次，下次 tick 发现日期仍不同会再试，不存在
「缓存过期后长时间不更新」的问题。
"""
from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timezone

from . import config
from .db import get_conn
from .fund_estimate import FundDataClient, bare_code, _num, load_nav_history

logger = logging.getLogger("myfund.fund_return")

# 每 10 分钟检查一次净值日期变化（iFund 20:00 起陆续发布；QDII 滞后 T+1 也能自动补上）
TICK_SECONDS = 600
_RUNNING = False


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def list_watchlist_fund_codes() -> list[str]:
    """全部用户自选基金 code（去重）。"""
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT DISTINCT symbol FROM watchlist_item WHERE type = 'fund'"
        ).fetchall()
    seen: set[str] = set()
    out: list[str] = []
    for r in rows:
        code = bare_code(str(r["symbol"] or ""))
        if code and code not in seen:
            seen.add(code)
            out.append(code)
    return out


def upsert_fund_return(
    code: str,
    nav_date: str | None,
    rets: dict,
    updated: str | None = None,
) -> None:
    """写入/更新区间收益；nav_date 为收益基准净值日期。"""
    with get_conn() as conn:
        conn.execute(
            """
            INSERT INTO fund_nav_return (code, nav_date, ret_3m, ret_6m, ret_12m, updated_at)
            VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(code) DO UPDATE SET
                nav_date = excluded.nav_date,
                ret_3m = excluded.ret_3m,
                ret_6m = excluded.ret_6m,
                ret_12m = excluded.ret_12m,
                updated_at = excluded.updated_at
            """,
            (
                code,
                nav_date,
                rets.get("ret_3m"),
                rets.get("ret_6m"),
                rets.get("ret_12m"),
                updated or now_iso(),
            ),
        )


def read_fund_return_many(codes: list[str]) -> dict[str, dict]:
    """code → {nav_date, ret_3m, ret_6m, ret_12m, updated_at}。"""
    if not codes:
        return {}
    marks = ",".join("?" for _ in codes)
    with get_conn() as conn:
        rows = conn.execute(
            f"SELECT code, nav_date, ret_3m, ret_6m, ret_12m, updated_at "
            f"FROM fund_nav_return WHERE code IN ({marks})",
            codes,
        ).fetchall()
    return {str(r["code"]): dict(r) for r in rows}


async def recompute_stale_returns(client: FundDataClient | None = None) -> dict:
    """遍历自选基金，iFund 最新 nav_date 与收益表不一致则刷新区间收益。

    数据唯一性（2026-09-01 调整）：区间收益以 fund_details（iFund 侧，蛋卷口径）为
    唯一事实源——直接读 `/api/fund/{code}` 的 return_3m/6m/1y，不再本地自算。
    仅当 fund_details 缺失该字段（如蛋卷数据不全的基金）时才回退到本地净值序列重算兜底。

    返回 {"checked": n, "recomputed": m, "failed": k}。
    """
    client = client or FundDataClient()
    codes = list_watchlist_fund_codes()
    if not codes:
        return {"checked": 0, "recomputed": 0, "failed": 0}
    stored = read_fund_return_many(codes)
    stats = {"checked": 0, "recomputed": 0, "failed": 0}
    for code in codes:
        stats["checked"] += 1
        try:
            detail = await client.ifund_detail(code)
            trade_date = str((detail or {}).get("trade_date") or "")
            prev = stored.get(code) or {}
            detail_rets = {
                "ret_3m": _num((detail or {}).get("return_3m")),
                "ret_6m": _num((detail or {}).get("return_6m")),
                "ret_12m": _num((detail or {}).get("return_1y")),
            }
            # 跳过判据：快照日相同 **且** 值一致（容差 0.01）。
            # 只比 nav_date 会漏掉「旧 worker 自算值（同日期但口径不同）」——旧值不会
            # 被蛋卷口径覆盖（2026-09-01 数据唯一性修复）；值不同则强制刷新收敛。
            if trade_date and trade_date == str(prev.get("nav_date") or "") and all(
                _num(prev.get(k)) is not None
                and abs(_num(prev.get(k)) - (v or 0)) < 0.01
                for k, v in detail_rets.items()
                if v is not None
            ):
                continue  # 快照日与值均未变，收益无需刷新
            rets = detail_rets
            if trade_date and any(v is not None for v in rets.values()):
                upsert_fund_return(code, trade_date, rets)
                stats["recomputed"] += 1
                continue
            # fund_details 无区间收益（蛋卷数据不全/字段缺失）→ 回退本地净值序列自算兜底
            bundle = await load_nav_history(code, client=client)
            upsert_fund_return(
                code,
                trade_date or (bundle or {}).get("nav_date"),
                bundle or {},
            )
            stats["recomputed"] += 1
        except Exception as exc:  # noqa: BLE001 - 单只失败不影响整体
            stats["failed"] += 1
            logger.warning("fund_return recompute %s failed: %s", code, exc)
    return stats


async def fund_return_worker() -> None:
    """后台循环：每 TICK_SECONDS 检查一次净值日期变化并重算收益。"""
    global _RUNNING
    interval = max(60, int(getattr(config, "FUND_RETURN_TICK_SECONDS", TICK_SECONDS)))
    while True:
        try:
            await asyncio.sleep(interval)
        except asyncio.CancelledError:
            raise
        if _RUNNING:
            continue
        _RUNNING = True
        try:
            stats = await recompute_stale_returns()
            if stats["recomputed"]:
                logger.info("fund_return recomputed: %s", stats)
        except Exception:
            logger.exception("fund_return worker tick failed")
        finally:
            _RUNNING = False
