"""em_pingzhong_fund — 东财天天基金 pingzhongdata 端点封装

价值：免 key、无配额、接近 daily 的基金详细数据。
- top10 持仓股票代码（含市场号）—— 比 Tushare 季报领先 1-2 季度
- 股票仓位测算图（近 ~20 个交易日，按日）
- 完整单位净值 + 累计净值历史
- 同类排名 + 同类百分位
- 当前基金经理（含任期 / 在管基金 / 累计回报）
- 持有人结构（机构 vs 个人 vs 自购）
- 申购赎回数据
- 资产配置 / 规模变动

URL：http://fund.eastmoney.com/pingzhongdata/<code>.js
返回 JS 文本（变量赋值集合）。本模块用正则解析 + SQLite 缓存。

缓存策略：12 小时 TTL（一天刷新 2 次，覆盖盘后净值更新）。
"""
from __future__ import annotations
import json
import os
import re
import sqlite3
import sys
import time
import urllib.request
from pathlib import Path
from typing import Any, Optional

CACHE_DB = Path(__file__).resolve().parent.parent / "data" / "em_pingzhong_cache.db"
CACHE_DB.parent.mkdir(parents=True, exist_ok=True)
CACHE_TTL_SEC = 12 * 3600

UA = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0 Safari/537.36"
)


# ───────────────────── 缓存 ─────────────────────

def _init_db() -> None:
    conn = sqlite3.connect(CACHE_DB)
    try:
        conn.execute(
            """CREATE TABLE IF NOT EXISTS pingzhong_cache (
                fund_code TEXT PRIMARY KEY,
                fetched_at INTEGER NOT NULL,
                expires_at INTEGER NOT NULL,
                payload_json TEXT NOT NULL
            )"""
        )
        conn.commit()
    finally:
        conn.close()


_init_db()


def _cache_get(code: str) -> Optional[dict]:
    conn = sqlite3.connect(CACHE_DB)
    try:
        cur = conn.execute(
            "SELECT payload_json, expires_at FROM pingzhong_cache WHERE fund_code=?",
            (code,),
        )
        row = cur.fetchone()
        if not row:
            return None
        payload_json, expires_at = row
        if expires_at <= int(time.time()):
            return None
        try:
            return json.loads(payload_json)
        except (json.JSONDecodeError, TypeError):
            return None
    finally:
        conn.close()


def _cache_put(code: str, payload: dict, ttl: int = CACHE_TTL_SEC) -> None:
    now = int(time.time())
    conn = sqlite3.connect(CACHE_DB)
    try:
        conn.execute(
            "INSERT OR REPLACE INTO pingzhong_cache (fund_code, fetched_at, expires_at, payload_json) "
            "VALUES (?, ?, ?, ?)",
            (code, now, now + ttl, json.dumps(payload, ensure_ascii=False, default=str)),
        )
        conn.commit()
    finally:
        conn.close()


# ───────────────────── 取数 ─────────────────────

def _fetch_js(code: str, timeout: float = 10.0) -> str:
    """拉远端 JS 文本，节流 1s。"""
    url = f"http://fund.eastmoney.com/pingzhongdata/{code}.js"
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Referer": f"http://fund.eastmoney.com/{code}.html"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read()
    # JS 文件无显式编码声明，但实际是 UTF-8 with BOM
    text = raw.decode("utf-8-sig", errors="replace")
    time.sleep(1.0)  # 节流
    return text


# ───────────────────── 解析 ─────────────────────

_STR_VAR_RE = re.compile(r'var\s+(\w+)\s*=\s*"([^"]*)"\s*;')
_NUM_VAR_RE = re.compile(r'var\s+(\w+)\s*=\s*([-\d.]+)\s*;')
_BOOL_VAR_RE = re.compile(r'var\s+(\w+)\s*=\s*(true|false)\s*;')


def _parse_array_assignment(js_text: str, var_name: str) -> Any:
    """抽 `var X = [...];` 中的 JSON 内容。

    EM 用 JS 字面量（key 不带引号、字符串可能用单引号），需要清洗后才能 json.loads。
    """
    # 找等号右侧到下一个 var/;\n 之间
    pattern = re.compile(
        r'var\s+' + re.escape(var_name) + r'\s*=\s*(\[.*?\])\s*;',
        re.DOTALL,
    )
    m = pattern.search(js_text)
    if not m:
        return None
    raw = m.group(1)
    # JS object literal → JSON
    cleaned = _js_literal_to_json(raw)
    try:
        return json.loads(cleaned)
    except Exception:
        return None


def _parse_object_assignment(js_text: str, var_name: str) -> Any:
    """抽 `var X = {...};`"""
    pattern = re.compile(
        r'var\s+' + re.escape(var_name) + r'\s*=\s*(\{.*?\})\s*;',
        re.DOTALL,
    )
    m = pattern.search(js_text)
    if not m:
        return None
    cleaned = _js_literal_to_json(m.group(1))
    try:
        return json.loads(cleaned)
    except Exception:
        return None


def _js_literal_to_json(s: str) -> str:
    """JS 字面量 → JSON 字符串（粗糙清洗）。

    - 单引号 → 双引号
    - 裸 key（无引号）→ 加引号
    """
    out = s
    # 把 'xxx' 变成 "xxx"
    out = re.sub(r"'([^']*)'", r'"\1"', out)
    # 给裸 key 加引号：{ name: ... } → { "name": ... }
    out = re.sub(r'([\{,]\s*)([A-Za-z_][\w]*)\s*:', r'\1"\2":', out)
    return out


def parse_pingzhong_js(js_text: str) -> dict:
    """完整解析。"""
    out: dict[str, Any] = {}

    # 标量
    for m in _STR_VAR_RE.finditer(js_text):
        out[m.group(1)] = m.group(2)
    for m in _NUM_VAR_RE.finditer(js_text):
        try:
            v = float(m.group(2))
            out[m.group(1)] = v
        except Exception:
            pass
    for m in _BOOL_VAR_RE.finditer(js_text):
        out[m.group(1)] = m.group(2) == "true"

    # 数组：股票代码 / 债券代码
    for name in [
        "stockCodes", "stockCodesNew",
        "zqCodes", "zqCodesNew",
    ]:
        v = _parse_array_assignment(js_text, name)
        if v is not None:
            out[name] = v

    # 数组类时间序列（按数组形式）
    for name in [
        "Data_fundSharesPositions",   # 仓位测算 [[ts, pct], ...]
        "Data_netWorthTrend",         # 单位净值
        "Data_ACWorthTrend",          # 累计净值 [[ts, val], ...]
        "Data_grandTotal",            # 累计收益对照
        "Data_rateInSimilarType",     # 同类排名
        "Data_rateInSimilarPersent",  # 同类百分位
        "Data_buySedemption",         # 申购赎回
        "Data_assetAllocation",       # 资产配置
        "Data_fluctuationScale",      # 规模变动
        "Data_holderStructure",       # 持有人结构
        "Data_performanceEvaluation", # 业绩评估
        "Data_currentFundManager",    # 当前基金经理（数组形式 / 多经理）
        "swithSameType",              # 同类切换基金
    ]:
        v = _parse_array_assignment(js_text, name)
        if v is not None:
            out[name] = v

    return out


# ───────────────────── 综合查询 ─────────────────────

def fetch_pingzhong(code: str, use_cache: bool = True) -> dict:
    """主入口：拉 + 解析 + 缓存。

    Returns:
        {ok, data, cached, fetched_at, ...} 或 {ok: False, error}
    """
    code = code.strip().split(".")[0]  # 去后缀
    if not code.isdigit() or len(code) != 6:
        return {"ok": False, "error": f"invalid fund code: {code}"}

    if use_cache:
        hit = _cache_get(code)
        if hit:
            return {"ok": True, "cached": True, "data": hit}

    try:
        js_text = _fetch_js(code)
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": f"fetch failed: {exc}"}

    parsed = parse_pingzhong_js(js_text)
    if not parsed.get("fS_code"):
        return {"ok": False, "error": "parse failed (no fS_code in payload)"}

    _cache_put(code, parsed)
    return {"ok": True, "cached": False, "data": parsed}


# ───────────────────── 信号提取（供报告用） ─────────────────────

def summarize_for_report(code: str) -> dict:
    """为持仓 / 观察池基金提炼报告级关键字段。

    返回一个紧凑 dict，避免把全量时间序列塞进 LLM prompt。
    """
    r = fetch_pingzhong(code)
    if not r.get("ok"):
        return {"code": code, "error": r.get("error")}

    d = r["data"]
    out = {
        "code": d.get("fS_code"),
        "name": d.get("fS_name"),
        "rate_current_pct": d.get("fund_Rate"),
        "rate_original_pct": d.get("fund_sourceRate"),
        "return_1m_pct": d.get("syl_1y"),
        "return_3m_pct": d.get("syl_3y"),
        "return_6m_pct": d.get("syl_6y"),
        "return_1y_pct": d.get("syl_1n"),
        "top10_stock_codes": d.get("stockCodesNew") or d.get("stockCodes") or [],
    }

    # 当前基金经理（仅取最新一组，逐字段拍扁）
    cfm = d.get("Data_currentFundManager") or []
    if isinstance(cfm, list) and cfm:
        first = cfm[0] if isinstance(cfm[0], dict) else {}
        out["manager"] = {
            "id": first.get("id"),
            "name": first.get("name"),
            "start_date": first.get("startDate"),
            "days_in_office": first.get("workTime"),
            "fund_size_yi": first.get("fundSize"),
            "power_score": first.get("power", {}).get("avr") if isinstance(first.get("power"), dict) else None,
        }

    # 仓位测算 — 近 5 个 + 最新
    positions = d.get("Data_fundSharesPositions") or []
    if positions:
        latest = positions[-1] if isinstance(positions[-1], list) else None
        if latest and len(latest) >= 2:
            out["latest_position_pct"] = latest[1]
            out["latest_position_date"] = _ts_to_date(latest[0])
        out["positions_recent_5"] = [
            {"date": _ts_to_date(p[0]), "pct": p[1]}
            for p in positions[-5:] if isinstance(p, list) and len(p) >= 2
        ]

    # 同类百分位（最新值）
    pct = d.get("Data_rateInSimilarPersent") or []
    if pct and isinstance(pct[-1], list) and len(pct[-1]) >= 2:
        out["latest_rank_percentile"] = pct[-1][1]   # 数字越小越好（前 X%）
        out["latest_rank_date"] = _ts_to_date(pct[-1][0])

    # 净值最新一根 + 近 5 根（含 equityReturn）
    nwt = d.get("Data_netWorthTrend") or []
    if nwt:
        last = nwt[-1] if isinstance(nwt[-1], dict) else None
        if last:
            out["latest_nav"] = last.get("y")
            out["latest_nav_date"] = _ts_to_date(last.get("x"))
            out["latest_daily_return_pct"] = last.get("equityReturn")
        out["nav_recent_5"] = [
            {
                "date": _ts_to_date(it.get("x")),
                "nav": it.get("y"),
                "daily_pct": it.get("equityReturn"),
            }
            for it in nwt[-5:] if isinstance(it, dict)
        ]

    # 申购赎回 — 取最近一期变动
    bs = d.get("Data_buySedemption") or []
    if bs and isinstance(bs[-1], dict):
        latest_bs = bs[-1]
        out["latest_share_change"] = {
            "report_date": latest_bs.get("date") or latest_bs.get("DATE"),
            # 字段命名因结构变动可能略有差异，留 raw 备查
            "raw": latest_bs,
        }

    # 持有人结构（最新一期）
    hs = d.get("Data_holderStructure") or []
    if isinstance(hs, list) and hs:
        first_hs = hs[0]
        if isinstance(first_hs, dict):
            out["holder_structure"] = {
                "as_of": first_hs.get("DATE"),
                "institution_pct": _find_first(first_hs, ["INSTITUTION", "institutionhold"]),
                "individual_pct": _find_first(first_hs, ["INDIVIDUAL", "individualhold"]),
                "internal_pct": _find_first(first_hs, ["INTERNAL", "internalhold"]),
            }

    return out


def _ts_to_date(ts) -> str | None:
    """ms timestamp → 'YYYY-MM-DD'"""
    if not isinstance(ts, (int, float)):
        return None
    try:
        t = time.localtime(int(ts) / 1000)
        return time.strftime("%Y-%m-%d", t)
    except Exception:
        return None


def _find_first(d: dict, keys: list[str]):
    for k in keys:
        if k in d:
            return d[k]
    return None


def cache_stats() -> dict:
    conn = sqlite3.connect(CACHE_DB)
    try:
        now = int(time.time())
        cur = conn.execute(
            "SELECT COUNT(*), SUM(CASE WHEN expires_at > ? THEN 1 ELSE 0 END) FROM pingzhong_cache",
            (now,),
        )
        total, alive = cur.fetchone()
        return {"total": total or 0, "alive": alive or 0, "db": str(CACHE_DB)}
    finally:
        conn.close()


if __name__ == "__main__":
    if len(sys.argv) < 2:
        print("Usage: em_pingzhong_fund.py <fund_code> [--full]")
        print("Stats:", cache_stats())
        sys.exit(0)
    code = sys.argv[1]
    if "--full" in sys.argv[2:]:
        r = fetch_pingzhong(code)
        print(json.dumps(r, ensure_ascii=False, indent=2, default=str)[:5000])
    else:
        print(json.dumps(summarize_for_report(code), ensure_ascii=False, indent=2, default=str))
