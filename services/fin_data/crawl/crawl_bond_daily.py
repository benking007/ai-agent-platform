#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""债券每日快照采集：内部 HTTP 调 bond-overview → MySQL。

调度：APScheduler cron_tasks（Asia/Shanghai，0=周一）工作日 08:40
  cron_expr = 40 8 * * 0-4

用法:
    python3 crawl/crawl_bond_daily.py
    python3 crawl/crawl_bond_daily.py --from-stale
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import sys
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Any

import _repo_root  # noqa: F401

from strategies.redk.common import request_json

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
logger = logging.getLogger("crawl_bond_daily")

BJ_TZ = timezone(timedelta(hours=8))
FIN_DATA_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
STALE_FILE = os.path.join(FIN_DATA_DIR, "data", "bond_stale_cache.json")

CN_TERM_COLS = (
    ("1Y", "cn_1y"),
    ("2Y", "cn_2y"),
    ("5Y", "cn_5y"),
    ("10Y", "cn_10y"),
    ("30Y", "cn_30y"),
)
SNAPSHOT_COLS = (
    "trade_date",
    "cn_1y",
    "cn_2y",
    "cn_5y",
    "cn_10y",
    "cn_30y",
    "us_y2",
    "us_y5",
    "us_y10",
    "us_y30",
    "us_tips_10y",
    "dr007",
    "policy_rate",
    "drift_bp",
    "shibor_on",
    "shibor_3m",
    "lpr_1y",
    "lpr_5y",
    "fut_t",
    "fut_tf",
    "fut_ts",
    "dxy",
    "cn_us_spread",
    "collected_at",
    "source",
)
VALUE_COLS = [c for c in SNAPSHOT_COLS if c not in {"trade_date", "collected_at", "source"}]


def _as_float(value: Any) -> float | None:
    if value is None or value == "":
        return None
    if isinstance(value, Decimal):
        value = float(value)
    try:
        n = float(value)
    except (TypeError, ValueError):
        return None
    if n != n:
        return None
    return n


def _norm_iso(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.strftime("%Y-%m-%d")
    s = str(value).strip()
    if not s:
        return None
    digits = "".join(ch for ch in s if ch.isdigit())
    if len(digits) >= 8:
        return f"{digits[:4]}-{digits[4:6]}-{digits[6:8]}"
    return None


def _today_iso() -> str:
    return datetime.now(BJ_TZ).strftime("%Y-%m-%d")


def _now_naive() -> datetime:
    return datetime.now(BJ_TZ).replace(tzinfo=None)


def _term_of(row: dict[str, Any]) -> str:
    raw = row.get("term")
    if raw is None:
        return ""
    if isinstance(raw, (int, float)) and not isinstance(raw, bool):
        if float(raw) == int(raw):
            return f"{int(raw)}Y"
        return f"{raw}Y"
    s = str(raw).strip().upper()
    if s.endswith("Y"):
        return s
    if s.isdigit():
        return f"{s}Y"
    return s


def _find_term(curve: Any, term: str) -> dict[str, Any] | None:
    if not isinstance(curve, list):
        return None
    for row in curve:
        if isinstance(row, dict) and _term_of(row) == term:
            return row
    return None


def _find_fut(items: Any, code: str) -> dict[str, Any] | None:
    if not isinstance(items, list):
        return None
    for row in items:
        if not isinstance(row, dict):
            continue
        if row.get("code") == code or row.get("label") == code:
            return row
    return None


def _dxy_value(fx: Any) -> float | None:
    if isinstance(fx, dict):
        dxy = fx.get("dxy")
        if isinstance(dxy, dict):
            return _as_float(dxy.get("price") if dxy.get("price") is not None else dxy.get("value"))
        return _as_float(dxy)
    return _as_float(fx)


def fetch_json(path: str, timeout: float = 50.0) -> dict[str, Any]:
    """内部 HTTP GET（与 composite fetch_json 同路径，同步版）。"""
    payload = request_json("GET", path, timeout=timeout)
    if not isinstance(payload, dict):
        return {"success": False, "error": "invalid_payload"}
    return payload


def _load_stale_overview() -> dict[str, Any]:
    with open(STALE_FILE, encoding="utf-8") as fh:
        raw = json.load(fh)
    ent = (raw or {}).get("overview") or {}
    data = ent.get("data")
    if not isinstance(data, dict):
        raise RuntimeError(f"stale overview 无效: {STALE_FILE}")
    return data


def map_overview(payload: dict[str, Any], *, source: str) -> dict[str, Any]:
    items = payload.get("items") if isinstance(payload.get("items"), dict) else {}
    cn_curve = items.get("cn_curve") or []
    us = items.get("us_tycr") if isinstance(items.get("us_tycr"), dict) else {}
    tips = items.get("us_trycr") if isinstance(items.get("us_trycr"), dict) else {}
    shibor = items.get("shibor") if isinstance(items.get("shibor"), dict) else {}
    lpr = items.get("lpr") if isinstance(items.get("lpr"), dict) else {}
    funding = items.get("funding") if isinstance(items.get("funding"), dict) else {}
    fx = items.get("fx")
    futures = items.get("futures") or []

    cn10 = _find_term(cn_curve, "10Y") or {}
    dr = funding.get("dr007_latest") if isinstance(funding.get("dr007_latest"), dict) else {}
    trade_date = (
        _norm_iso(cn10.get("date"))
        or _norm_iso(dr.get("date"))
        or _norm_iso(us.get("date"))
        or _today_iso()
    )

    row: dict[str, Any] = {k: None for k in VALUE_COLS}
    row["trade_date"] = trade_date
    row["collected_at"] = _now_naive()
    row["source"] = source[:64]

    for term, col in CN_TERM_COLS:
        hit = _find_term(cn_curve, term)
        row[col] = _as_float((hit or {}).get("value"))

    row["us_y2"] = _as_float(us.get("y2"))
    row["us_y5"] = _as_float(us.get("y5"))
    row["us_y10"] = _as_float(us.get("y10"))
    row["us_y30"] = _as_float(us.get("y30"))
    row["us_tips_10y"] = _as_float(tips.get("y10"))

    row["dr007"] = _as_float(dr.get("value"))
    pol = funding.get("policy_rate") if isinstance(funding.get("policy_rate"), dict) else {}
    row["policy_rate"] = _as_float(pol.get("value"))
    row["drift_bp"] = _as_float(funding.get("drift_bp"))

    row["shibor_on"] = _as_float(shibor.get("on"))
    row["shibor_3m"] = _as_float(shibor.get("3m"))
    row["lpr_1y"] = _as_float(lpr.get("1y"))
    row["lpr_5y"] = _as_float(lpr.get("5y"))

    for code, col in (("T", "fut_t"), ("TF", "fut_tf"), ("TS", "fut_ts")):
        hit = _find_fut(futures, code) or {}
        row[col] = _as_float(hit.get("close"))

    row["dxy"] = _dxy_value(fx)
    if row["cn_10y"] is not None and row["us_y10"] is not None:
        row["cn_us_spread"] = round(float(row["cn_10y"]) - float(row["us_y10"]), 4)

    missing = [k for k in VALUE_COLS if row.get(k) is None]
    return {"row": row, "missing": missing}


def upsert_snapshot(row: dict[str, Any]) -> str:
    trade_date = row.get("trade_date")
    if not trade_date:
        raise ValueError("bond_daily_snapshot 缺少 trade_date")
    placeholders = ", ".join(["%s"] * len(SNAPSHOT_COLS))
    col_sql = ", ".join(f"`{c}`" for c in SNAPSHOT_COLS)
    update_sql = ", ".join(
        f"`{c}` = COALESCE(VALUES(`{c}`), `{c}`)"
        if c not in {"collected_at", "source"}
        else f"`{c}` = VALUES(`{c}`)"
        for c in SNAPSHOT_COLS
        if c != "trade_date"
    )
    sql = (
        f"INSERT INTO bond_daily_snapshot ({col_sql}) VALUES ({placeholders}) "
        f"ON DUPLICATE KEY UPDATE {update_sql}"
    )
    params = tuple(row.get(c) for c in SNAPSHOT_COLS)
    from core.db import get_connection

    conn = get_connection()
    try:
        conn.execute(sql, params)
        conn.commit()
        return str(trade_date)
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def main() -> int:
    parser = argparse.ArgumentParser(description="债券每日快照采集")
    parser.add_argument(
        "--from-stale",
        action="store_true",
        help="用 data/bond_stale_cache.json 喂映射（验证用，不打 overview）",
    )
    args = parser.parse_args()
    logger.info("start crawl_bond_daily from_stale=%s", args.from_stale)

    source = "stale_cache" if args.from_stale else "bond-overview"
    try:
        if args.from_stale:
            payload = _load_stale_overview()
        else:
            payload = fetch_json("/api/v1/composite/bond-overview")
    except Exception:
        logger.exception("读取 overview 失败")
        return 1

    if not isinstance(payload, dict) or payload.get("success") is False:
        err = (payload or {}).get("error") if isinstance(payload, dict) else "invalid"
        logger.error("bond-overview 失败: %s", err)
        print(json.dumps({"ok": False, "error": err, "hint": "问财受限或上游失败，未伪造"}, ensure_ascii=False))
        return 1

    mapped = map_overview(payload, source=source)
    row = mapped["row"]
    missing = mapped["missing"]
    filled = [k for k in VALUE_COLS if row.get(k) is not None]

    if not filled:
        logger.error(
            "问财/上游全空，无可落库字段 trade_date=%s missing=%s",
            row.get("trade_date"),
            missing,
        )
        print(
            json.dumps(
                {
                    "ok": False,
                    "trade_date": row.get("trade_date"),
                    "written": 0,
                    "filled": [],
                    "missing": missing,
                    "hint": "问财受限或 overview 无数据，未伪造、未写空行",
                },
                ensure_ascii=False,
            )
        )
        return 1

    try:
        written = upsert_snapshot(row)
    except Exception:
        logger.exception("upsert 失败")
        return 1

    summary = {
        "ok": True,
        "as_of": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "trade_date": written,
        "written": 1,
        "source": source,
        "filled": filled,
        "missing": missing,
        "stale": bool(payload.get("_stale")),
        "cn_10y": row.get("cn_10y"),
        "us_y10": row.get("us_y10"),
        "dr007": row.get("dr007"),
    }
    print(json.dumps(summary, ensure_ascii=False, default=str))
    print(
        f"\n✅ bond_daily: trade_date={written} filled={len(filled)}/{len(VALUE_COLS)} "
        f"missing={missing or '(none)'}"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
