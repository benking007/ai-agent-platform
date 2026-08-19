"""ifind_helpers — 同花顺 iFinD MCP 调用封装 + SQLite 缓存

封装目标：
1. 统一 import 入口，全 portfolio-tracker 共用
2. SQLite 缓存：按数据类型 TTL，节省 5000 次/月配额
3. 错误捕获，永不抛出，确保 cron 报告链不中断

数据类型 TTL 策略：
| server_type / tool_name        | TTL    | 理由                                 |
|--------------------------------|--------|--------------------------------------|
| edb/get_edb_data               | 25天   | EDB 月度发布，缓存 25 天保险          |
| edb/search_edb                 | 90天   | 指标元信息稳定                       |
| stock/get_stock_financials     | 7天    | 已发布财报不变（但当期可能更新）     |
| stock/get_esg_data             | 30天   | ESG 月/季更新                        |
| stock/get_stock_events         | 1天    | 事件累积                             |
| news/search_news               | 0      | 不缓存（实时性）                     |
| news/search_notice             | 0      | 不缓存                               |
| news/search_trending_news      | 0      | 不缓存                               |
| stock/get_stock_info           | 0      | 含行情，不缓存                       |
| index/index_data               | 0      | 行情，不缓存                         |
| stock/search_stocks            | 0      | 选股结果可能变                       |
| 其他                           | 0      | 默认不缓存                           |

数据库：data/ifind_cache.db
"""
from __future__ import annotations
import hashlib
import json
import os
import sqlite3
import sys
import time
from pathlib import Path
from typing import Any, Dict, Optional

# ---- 配置 ----
SKILL_DIR = Path("/root/workspace/skills/ifind-finance-data-1.1.0")
sys.path.insert(0, str(SKILL_DIR))

# call.py 用 Path("mcp_config.json") 相对路径读 token，必须 chdir 到 skill 目录
_orig_cwd = os.getcwd()
try:
    os.chdir(SKILL_DIR)
    from call import call as _ifind_call  # type: ignore[import-not-found]
    IFIND_AVAILABLE = True
except Exception as e:  # noqa: BLE001
    print(f"[ifind_helpers] WARN: cannot import ifind skill: {e}", file=sys.stderr)
    _ifind_call = None
    IFIND_AVAILABLE = False
finally:
    os.chdir(_orig_cwd)

# 缓存 DB 位置
CACHE_DB = Path(__file__).resolve().parent.parent / "data" / "ifind_cache.db"
CACHE_DB.parent.mkdir(parents=True, exist_ok=True)

# TTL 表（秒）
TTL_RULES = {
    ("edb", "get_edb_data"): 25 * 86400,
    ("edb", "search_edb"): 90 * 86400,
    ("stock", "get_stock_financials"): 7 * 86400,
    ("stock", "get_esg_data"): 30 * 86400,
    ("stock", "get_stock_events"): 1 * 86400,
    ("stock", "get_stock_shareholders"): 7 * 86400,
    ("fund", "get_fund_profile"): 30 * 86400,
    ("fund", "get_fund_portfolio"): 30 * 86400,
    ("global_stock", "global_stock_profile"): 30 * 86400,
    ("global_stock", "global_stock_financial"): 7 * 86400,
}


def _init_db() -> None:
    conn = sqlite3.connect(CACHE_DB)
    try:
        conn.execute(
            """CREATE TABLE IF NOT EXISTS ifind_cache (
                cache_key TEXT PRIMARY KEY,
                server_type TEXT NOT NULL,
                tool_name TEXT NOT NULL,
                query_text TEXT,
                created_at INTEGER NOT NULL,
                expires_at INTEGER NOT NULL,
                result_json TEXT NOT NULL
            )"""
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_expires ON ifind_cache(expires_at)"
        )
        conn.commit()
    finally:
        conn.close()


_init_db()


def _ttl_for(server_type: str, tool_name: str) -> int:
    return TTL_RULES.get((server_type, tool_name), 0)


def _cache_key(server_type: str, tool_name: str, params: Dict[str, Any]) -> str:
    raw = json.dumps([server_type, tool_name, params], ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _cache_get(key: str) -> Optional[Dict[str, Any]]:
    conn = sqlite3.connect(CACHE_DB)
    try:
        cur = conn.execute(
            "SELECT result_json, expires_at FROM ifind_cache WHERE cache_key=?",
            (key,),
        )
        row = cur.fetchone()
        if not row:
            return None
        result_json, expires_at = row
        if expires_at <= int(time.time()):
            return None
        try:
            return json.loads(result_json)
        except (json.JSONDecodeError, TypeError):
            return None
    finally:
        conn.close()


def _cache_put(
    key: str,
    server_type: str,
    tool_name: str,
    params: Dict[str, Any],
    result: Dict[str, Any],
    ttl_seconds: int,
) -> None:
    now = int(time.time())
    conn = sqlite3.connect(CACHE_DB)
    try:
        conn.execute(
            """INSERT OR REPLACE INTO ifind_cache
               (cache_key, server_type, tool_name, query_text, created_at, expires_at, result_json)
               VALUES (?, ?, ?, ?, ?, ?, ?)""",
            (
                key,
                server_type,
                tool_name,
                params.get("query", "")[:500],
                now,
                now + ttl_seconds,
                json.dumps(result, ensure_ascii=False, default=str),
            ),
        )
        conn.commit()
    finally:
        conn.close()


def ifind_call(
    server_type: str,
    tool_name: str,
    params: Dict[str, Any],
    *,
    use_cache: bool = True,
    timeout_sec: int = 30,
) -> Dict[str, Any]:
    """统一入口。

    返回：
        {ok: bool, data: ..., error?: str, cached?: bool, elapsed_sec: float}
    """
    started = time.time()

    if not IFIND_AVAILABLE:
        return {
            "ok": False,
            "error": "ifind skill not available",
            "cached": False,
            "elapsed_sec": 0.0,
        }

    cache_key = _cache_key(server_type, tool_name, params)
    ttl = _ttl_for(server_type, tool_name)

    if use_cache and ttl > 0:
        hit = _cache_get(cache_key)
        if hit is not None:
            hit["cached"] = True
            hit["elapsed_sec"] = time.time() - started
            return hit

    try:
        raw = _ifind_call(server_type, tool_name, params)  # type: ignore[misc]
    except Exception as e:  # noqa: BLE001
        return {
            "ok": False,
            "error": f"ifind_call exception: {e}",
            "cached": False,
            "elapsed_sec": time.time() - started,
        }

    elapsed = time.time() - started
    if not isinstance(raw, dict):
        return {
            "ok": False,
            "error": f"unexpected raw type {type(raw).__name__}",
            "cached": False,
            "elapsed_sec": elapsed,
        }

    if not raw.get("ok"):
        return {
            "ok": False,
            "error": raw.get("error") or "ifind returned ok=false",
            "raw": raw,
            "cached": False,
            "elapsed_sec": elapsed,
        }

    result = {
        "ok": True,
        "data": raw.get("data"),
        "cached": False,
        "elapsed_sec": elapsed,
    }

    if use_cache and ttl > 0:
        try:
            _cache_put(cache_key, server_type, tool_name, params, result, ttl)
        except Exception as e:  # noqa: BLE001
            print(f"[ifind_helpers] cache write failed: {e}", file=sys.stderr)

    return result


# ---- 提炼 markdown 文本（iFind 返回包在 data.result.content[0].text 里） ----

def extract_text(result: Dict[str, Any]) -> str:
    """从 ifind_call 结果中提取人类可读的 markdown 文本。"""
    if not result.get("ok"):
        return f"[ERROR] {result.get('error', 'unknown')}"
    data = result.get("data") or {}
    content = (data.get("result") or {}).get("content") or []
    if not content:
        return "[EMPTY]"
    text = content[0].get("text", "")
    if text.startswith("{"):
        try:
            obj = json.loads(text)
            answer = (obj.get("data") or {}).get("answer", "")
            return answer or text
        except Exception:  # noqa: BLE001
            return text
    return text


# ---- 业务封装：portfolio-tracker 常用查询 ----

def get_news_for_holding(symbol_name: str, days: int = 7, size: int = 5) -> str:
    """查询持仓股语义新闻（不缓存）。"""
    today = time.strftime("%Y-%m-%d")
    start = time.strftime("%Y-%m-%d", time.localtime(time.time() - days * 86400))
    r = ifind_call(
        "news",
        "search_news",
        {
            "query": f"{symbol_name} 最新动态",
            "time_start": start,
            "time_end": today,
            "size": size,
        },
    )
    return extract_text(r)


def get_edb_indicator(query: str) -> str:
    """查询宏观/行业经济指标（缓存 25 天）。"""
    r = ifind_call("edb", "get_edb_data", {"query": query})
    return extract_text(r)


def get_esg_rating(stock_query: str) -> str:
    """查询 ESG 评级（缓存 30 天）。"""
    r = ifind_call("stock", "get_esg_data", {"query": stock_query})
    return extract_text(r)


def get_stock_events(stock_query: str) -> str:
    """查询股票重大事件（缓存 1 天）。"""
    r = ifind_call("stock", "get_stock_events", {"query": stock_query})
    return extract_text(r)


def cache_stats() -> Dict[str, Any]:
    """统计当前缓存命中情况。"""
    conn = sqlite3.connect(CACHE_DB)
    try:
        now = int(time.time())
        cur = conn.execute(
            "SELECT COUNT(*), SUM(CASE WHEN expires_at > ? THEN 1 ELSE 0 END) FROM ifind_cache",
            (now,),
        )
        total, alive = cur.fetchone()
        return {"total": total or 0, "alive": alive or 0, "db": str(CACHE_DB)}
    finally:
        conn.close()


if __name__ == "__main__":
    # CLI: 调试用
    if len(sys.argv) < 4:
        print("Usage: ifind_helpers.py <server_type> <tool_name> <json_params>")
        print("Stats:", cache_stats())
        sys.exit(0)
    s_type, t_name = sys.argv[1], sys.argv[2]
    p = json.loads(sys.argv[3])
    res = ifind_call(s_type, t_name, p)
    print(json.dumps(res, ensure_ascii=False, default=str, indent=2)[:3000])
    print("\n--- extracted ---")
    print(extract_text(res)[:2000])
