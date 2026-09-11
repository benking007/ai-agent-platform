#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""贵金属每日快照采集：GLD/SLV/DXY/上期所仓单/CFTC → MySQL。

调度：APScheduler cron_tasks（Asia/Shanghai，0=周一）工作日 08:40
  cron_expr = 40 8 * * 0-4

用法:
    python3 crawl/crawl_gold_pm.py
    python3 crawl/crawl_gold_pm.py --date YYYYMMDD  # 仅允许本次观察日
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import sys
from datetime import datetime

import _repo_root  # noqa: F401

from composite_routes import gold_market_extra as gme
from composite_routes.gold_context import (
    _fetch_cftc_cot_gold,
    _fetch_spot_pair,
    _fetch_tips_10y,
    sync_cot_weekly,
)
from core._timeutil import BJ_TZ
from core.gold_pm_db import (
    get_latest_snapshot,
    holdings_stats,
    persist_live_bundle,
    resolve_snapshot_date,
    to_iso_date,
    upsert_etf_holdings,
)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
logger = logging.getLogger("crawl_gold_pm")

SLV_JSON = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "data",
    "etf_slv_history.json",
)


def _upsert_snapshot_metrics(
    trade_date: str | None,
    *,
    gsr: float | None,
    xau_usd: float | None,
    xag_usd: float | None,
    tips_10y: float | None,
    observed_at: datetime | None = None,
) -> bool:
    """只补 4 列；获取失败的列保持原值（NULL 不覆盖）。"""
    iso = to_iso_date(trade_date)
    if not iso:
        return False
    # This function accepts live observations only; historical metrics use the
    # dedicated backfill path. Reject stale labels even when called directly.
    resolve_snapshot_date(override=iso, observed_at=observed_at)
    from core.db import get_connection

    conn = get_connection()
    try:
        conn.execute(
            "UPDATE gold_pm_daily_snapshot SET "
            "gsr = COALESCE(%s, gsr), "
            "xau_usd = COALESCE(%s, xau_usd), "
            "xag_usd = COALESCE(%s, xag_usd), "
            "tips_10y = COALESCE(%s, tips_10y) "
            "WHERE trade_date = %s",
            (gsr, xau_usd, xag_usd, tips_10y, iso),
        )
        conn.commit()
        return True
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


async def _fetch_core_metrics() -> dict:
    """金银比/伦敦金/伦敦银走 realtime；TIPS 走 us-trycr 最新一条。失败列留 None。"""
    xau = xag = gsr = tips = None
    tips_date = None
    observed_at = datetime.now(BJ_TZ)
    try:
        xau, xag = await _fetch_spot_pair()
        if xau and xag and xag > 0:
            gsr = round(xau / xag, 2)
    except Exception as exc:
        logger.warning("precious-metals 金银价失败: %s", exc)
    try:
        today = datetime.now(BJ_TZ).strftime("%Y%m%d")
        series = await _fetch_tips_10y("20230101", today)
        if series:
            sorted_tips = sorted(series, key=lambda x: x[0], reverse=True)
            tips_date, tips = sorted_tips[0]
    except Exception as exc:
        logger.warning("us-trycr TIPS 失败: %s", exc)
    return {
        "gsr": gsr,
        "xau_usd": round(xau, 2) if xau else None,
        "xag_usd": round(xag, 3) if xag else None,
        "tips_10y": round(float(tips), 3) if tips is not None else None,
        "tips_date": tips_date,
        "observed_at": observed_at,
    }


def _as_ok(value, label: str) -> dict:
    if isinstance(value, dict):
        return value
    logger.warning("%s fetch failed: %s", label, value)
    return {"available": False, "error": str(value) if value else "err"}


def _migrate_slv_json() -> int:
    if not os.path.isfile(SLV_JSON):
        logger.info("SLV json 不存在，跳过迁移: %s", SLV_JSON)
        return 0
    try:
        with open(SLV_JSON, encoding="utf-8") as f:
            hist = json.load(f)
    except Exception as exc:
        logger.error("读取 SLV json 失败: %s", exc)
        raise
    if not isinstance(hist, list):
        logger.warning("SLV json 非 list，跳过")
        return 0
    rows: list[dict] = []
    prev_tons = None
    for ent in hist:
        if not isinstance(ent, dict):
            continue
        as_of = to_iso_date(ent.get("as_of"))
        try:
            tons = float(ent["tons"]) if ent.get("tons") is not None else None
        except (TypeError, ValueError):
            tons = None
        if not as_of or tons is None:
            continue
        change = round(tons - prev_tons, 2) if prev_tons is not None else None
        rows.append(
            {
                "trade_date": as_of,
                "product": "SLV",
                "tons": tons,
                "change_tons": change,
                "source": "etf_slv_history.json",
            }
        )
        prev_tons = tons
    n = upsert_etf_holdings(rows) if rows else 0
    os.remove(SLV_JSON)
    logger.info("SLV json 迁移 %s 行并删除 %s", n, SLV_JSON)
    return n


async def _collect(trade_date: str | None) -> dict:
    # Validate before spawning any fetches with persistence side effects.
    resolve_snapshot_date(override=trade_date)
    hist_fut = asyncio.create_task(gme.fetch_gld_full_history())
    gld_fut = asyncio.create_task(gme._fetch_gld())
    slv_fut = asyncio.create_task(gme._fetch_slv())
    dxy_fut = asyncio.create_task(gme._fetch_dxy())
    wh_fut = asyncio.create_task(gme._fetch_warehouse(None))
    cot_fut = asyncio.create_task(_fetch_cftc_cot_gold(years=3))
    metrics_fut = asyncio.create_task(_fetch_core_metrics())

    hist, gld, slv, dxy, wh, cot, metrics = await asyncio.gather(
        hist_fut, gld_fut, slv_fut, dxy_fut, wh_fut, cot_fut, metrics_fut,
        return_exceptions=True,
    )
    if isinstance(hist, Exception):
        logger.error("GLD 全量历史失败: %s", hist)
        hist = []
    gld = _as_ok(gld, "GLD")
    slv = _as_ok(slv, "SLV")
    dxy = _as_ok(dxy, "DXY")
    wh = _as_ok(wh, "warehouse")
    if isinstance(cot, Exception):
        logger.warning("CFTC 抓取失败（字段留空）: %s", cot)
        cot = []
    if isinstance(metrics, Exception):
        logger.warning("核心指标抓取失败（4 列留空）: %s", metrics)
        metrics = {}

    gld_rows = []
    for item in hist or []:
        if isinstance(item, (list, tuple)) and len(item) >= 5:
            date_s, tons, change_tons, ounces, nav_usd = item[:5]
        elif isinstance(item, dict):
            date_s = item.get("date")
            tons = item.get("tons")
            change_tons = item.get("change_tons")
            ounces = item.get("ounces")
            nav_usd = item.get("nav_usd")
        else:
            continue
        gld_rows.append(
            {
                "trade_date": date_s,
                "product": "GLD",
                "tons": tons,
                "change_tons": change_tons,
                "ounces": ounces,
                "nav_usd": nav_usd,
                "source": "SPDR historical-archive",
            }
        )
    gld_inserted = upsert_etf_holdings(gld_rows)
    logger.info(
        "GLD 历史回填 parsed=%s inserted=%s（INSERT IGNORE 幂等）",
        len(gld_rows),
        gld_inserted,
    )

    slv_n = _migrate_slv_json()

    latest_cot = cot[0] if isinstance(cot, list) and cot else None
    metrics = metrics if isinstance(metrics, dict) else {}
    observed_at = metrics.get("observed_at") or datetime.now(BJ_TZ)
    snap_date = persist_live_bundle(
        gld=gld,
        slv=slv,
        dxy=dxy,
        warehouse=wh,
        cftc=latest_cot,
        source="crawl_gold_pm",
        override_date=trade_date,
        observed_at=observed_at,
    )
    metrics = metrics if isinstance(metrics, dict) else {}
    if snap_date:
        try:
            _upsert_snapshot_metrics(
                snap_date,
                gsr=metrics.get("gsr"),
                xau_usd=metrics.get("xau_usd"),
                xag_usd=metrics.get("xag_usd"),
                tips_10y=metrics.get("tips_10y"),
                observed_at=observed_at,
            )
            logger.info(
                "snapshot metrics date=%s gsr=%s xau=%s xag=%s tips=%s",
                snap_date,
                metrics.get("gsr"),
                metrics.get("xau_usd"),
                metrics.get("xag_usd"),
                metrics.get("tips_10y"),
            )
        except Exception as exc:
            logger.warning("snapshot 4 列回写失败（不阻断）: %s", exc)
    cot_sync: dict = {"fetched": 0, "upserted": 0, "before": 0, "after": 0, "delta": 0}
    try:
        cot_sync = await sync_cot_weekly(days=60)
        logger.info(
            "COT 同步 fetched=%s upserted=%s before=%s after=%s delta=%+s",
            cot_sync.get("fetched"),
            cot_sync.get("upserted"),
            cot_sync.get("before"),
            cot_sync.get("after"),
            cot_sync.get("delta"),
        )
    except Exception as exc:
        logger.warning("COT 同步失败（不阻断快照）: %s", exc)
    stats = holdings_stats()
    snap = get_latest_snapshot()
    return {
        "gld_backfill": gld_inserted,
        "gld_hist_rows": len(gld_rows),
        "slv_migrated": slv_n,
        "snapshot_date": snap_date,
        "cot_sync": cot_sync,
        "holdings": stats,
        "snapshot": snap,
        "gld": {k: gld.get(k) for k in ("available", "tons", "change_tons", "date")},
        "slv": {k: slv.get(k) for k in ("available", "tons", "change_tons", "as_of")},
        "dxy": {k: dxy.get(k) for k in ("available", "value", "change_pct", "trade_date")},
        "cftc": (
            {"noncomm_net": latest_cot.get("noncomm_net"), "report_date": latest_cot.get("report_date")}
            if latest_cot
            else None
        ),
        "metrics": {
            "gsr": metrics.get("gsr"),
            "xau_usd": metrics.get("xau_usd"),
            "xag_usd": metrics.get("xag_usd"),
            "tips_10y": metrics.get("tips_10y"),
        },
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="贵金属每日快照采集")
    parser.add_argument("--date", type=str, default=None, help="实时快照观察日（仅允许当天；YYYYMMDD 或 YYYY-MM-DD）")
    args = parser.parse_args()
    logger.info("start crawl_gold_pm date=%s", args.date or "(from data)")
    try:
        summary = asyncio.run(_collect(args.date))
    except Exception:
        logger.exception("crawl_gold_pm 失败")
        return 1
    if not summary.get("snapshot_date"):
        logger.error("快照未写入")
        return 1
    print(
        json.dumps(
            {
                "ok": True,
                "as_of": datetime.now(BJ_TZ).strftime("%Y-%m-%dT%H:%M:%S+08:00"),
                **summary,
            },
            ensure_ascii=False,
            default=str,
        )
    )
    print(
        f"\n✅ gold_pm: GLD回填={summary['gld_hist_rows']} "
        f"SLV迁移={summary['slv_migrated']} "
        f"快照={summary['snapshot_date']} "
        f"COT={((summary.get('cot_sync') or {}).get('after'))}"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
