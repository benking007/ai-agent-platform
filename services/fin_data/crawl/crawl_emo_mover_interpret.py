#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
情绪异动解读抓取脚本（骨架）。

说明：
- 该脚本预留了整体结构：解析参数 → 调用第三方接口 → 写入 JSON → 同步 SQLite。
- 具体的数据来源 URL 与字段映射需根据实际「情绪为王 → 异动解读」页面抓包后补全。

用法示例（接口填充完成后）：
  python3 crawl_emo_mover_interpret.py --date 2026-03-10
  python3 crawl_emo_mover_interpret.py              # 默认为当日（北京时）
"""

import argparse
import json
import os
from datetime import datetime
from typing import Any

import requests

import _repo_root  # noqa: F401
from core.db import BEIJING_TZ, upsert_emo_mover


def _project_root() -> str:
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _today_beijing_str() -> str:
    now = datetime.now(BEIJING_TZ)
    return now.strftime("%Y-%m-%d")


def fetch_emo_mover(date_str: str, verify_ssl: bool = True) -> list[dict]:
    """
    从选股宝 flash-api 抓取涨停池（limit_up），并按 WzSLinker「异动解读」规则
    提取个股异动解读文本。

    当 date_str 为当日时，接口带 date 常返回 0 条，故当日改为不传 date 取最新数据并记为该日（与选股通全一致）。
    """
    url = "https://flash-api.xuangubao.cn/api/pool/detail"
    today = _today_beijing_str()
    params = {"pool_name": "limit_up"}
    if date_str != today:
        params["date"] = date_str
    headers = {
        "User-Agent": "Mozilla/5.0 (compatible; fin-data-emo-mover/1.0)",
        "Accept": "application/json",
    }
    resp = requests.get(url, params=params, headers=headers, timeout=20, verify=verify_ssl)
    resp.raise_for_status()
    data = resp.json()
    if data.get("code") not in (200, 20000, None):
        return []
    arr = data.get("data") or []
    if not isinstance(arr, list):
        return []

    # 按 last_limit_up 降序排序（与前端保持一致）
    def _key(it: dict) -> int:
        v = it.get("last_limit_up")
        try:
            return int(v or 0)
        except Exception:
            return 0

    arr.sort(key=_key, reverse=True)

    items: list[dict] = []
    for it in arr:
        symbol = (it.get("symbol") or "").strip()
        name = (it.get("stock_chi_name") or "").strip()
        if not symbol or not name:
            continue
        # 过滤 ST 类个股，与前端一致
        if "ST" in name:
            continue

        last_limit_up = it.get("last_limit_up") or it.get("first_limit_up")
        try:
            ts = int(last_limit_up)
        except Exception:
            ts = 0
        # 若接口时间缺失，则用传入日期的 00:00:00 兜底
        if not ts:
            try:
                dt = datetime.strptime(date_str, "%Y-%m-%d").replace(tzinfo=BEIJING_TZ)
                ts = int(dt.timestamp())
            except Exception:
                ts = 0
        else:
            # 防止跨日：仍以 ts 推导 date，方便跨天夜盘等情况
            dt = datetime.fromtimestamp(ts, BEIJING_TZ)
            date_out = dt.strftime("%Y-%m-%d")
        date_out = date_str if not ts else datetime.fromtimestamp(ts, BEIJING_TZ).strftime("%Y-%m-%d")

        # 异动类型简单归类：涨停
        mover_type = "涨停异动"

        # 文本解读：来自 surge_reason
        sr = it.get("surge_reason") or {}
        if not isinstance(sr, dict):
            sr = {}
        stock_reason = sr.get("stock_reason") or ""
        plates = sr.get("related_plates") or []
        plate_parts: list[str] = []
        tags: list[str] = []
        if isinstance(plates, list):
            for p in plates:
                if not isinstance(p, dict):
                    continue
                pname = p.get("plate_name") or ""
                preason = p.get("plate_reason") or ""
                if pname:
                    tags.append(pname)
                if preason:
                    plate_parts.append(f"{pname}：{preason}" if pname else preason)
        # 把连板信息也写进解读里
        boards_days = it.get("m_days_n_boards_days")
        boards = it.get("m_days_n_boards_boards")
        boards_text = ""
        if boards_days and boards:
            boards_text = f"{boards_days}天{boards}板"

        content_parts: list[str] = []
        if stock_reason:
            content_parts.append(stock_reason)
        if plate_parts:
            content_parts.append("；".join(plate_parts))
        if boards_text:
            content_parts.append(f"连板情况：{boards_text}")
        content = "\n".join([p for p in content_parts if p]).strip()

        item = {
            "ts": ts,
            "date": date_out,
            "symbol": symbol,
            "name": name,
            "mover_type": mover_type,
            "title": None,
            "content": content,
            "tags": tags,
            "source": "xuangubao_limit_up",
            "raw": it,
        }
        items.append(item)
    return items


def save_to_file(date_str: str, items: list[dict]) -> str:
    """写入 data/emo_mover_interpret/YYYY-MM-DD.json，返回文件路径。"""
    root = _project_root()
    out_dir = os.path.join(root, "data", "emo_mover_interpret")
    os.makedirs(out_dir, exist_ok=True)
    path = os.path.join(out_dir, f"{date_str}.json")
    payload: dict[str, Any] = {
        "date": date_str,
        "crawl_ts": datetime.now(BEIJING_TZ).strftime("%Y-%m-%dT%H:%M:%S+08:00"),
        "count": len(items),
        "items": items,
    }
    with open(path, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)
    return path


def main() -> int:
    ap = argparse.ArgumentParser(description="情绪异动解读抓取脚本（骨架）")
    ap.add_argument(
        "--date",
        help="日期 YYYY-MM-DD，默认当天（北京时）",
    )
    ap.add_argument(
        "--no-verify-ssl",
        action="store_true",
        help="不校验证书（本地环境出现证书问题时使用）",
    )
    args = ap.parse_args()

    date_str = args.date or _today_beijing_str()
    verify_ssl = not args.no_verify_ssl

    print(f"[emo_mover_interpret] fetching date={date_str} verify_ssl={verify_ssl}")
    items = fetch_emo_mover(date_str, verify_ssl=verify_ssl)
    print(f"[emo_mover_interpret] fetched {len(items)} items")

    path = save_to_file(date_str, items)
    print(f"[emo_mover_interpret] saved to {path}")

    n = upsert_emo_mover(items)
    print(f"[emo_mover_interpret] upsert {n} rows into DB")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

