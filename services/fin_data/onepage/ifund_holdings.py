"""OnePage 基金持仓：只读查询 ifund ``fund_holdings``。

ifund HTTP（:8003）只有 ``GET /api/fund/{code}/holdings``（按基金代码取前十大），
没有「股票 → 重仓该股的基金」反查接口，因此本模块直连 SQLite。

访问约定：
- 默认库 ``/root/workspace/ifund/backend/data.db``（可用 ``IFUND_DB_PATH`` 覆盖）
- ``file:?mode=ro`` + ``PRAGMA query_only=ON``，不写 ifund 库
- WAL 下只读安全：不 checkpoint、不 immutable（避免丢掉 WAL 未合并提交）
- 5s 超时 + 300s 进程内短缓存
- 失败返回 ``available=False``，不抛到页面主路径
"""

from __future__ import annotations

import os
import sqlite3
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FuturesTimeout
from pathlib import Path
from typing import Any

DEFAULT_DB_PATH = os.getenv(
    "IFUND_DB_PATH",
    "/root/workspace/ifund/backend/data.db",
)
TIMEOUT_SECONDS = float(os.getenv("IFUND_HOLDINGS_TIMEOUT", "5"))
CACHE_TTL_SECONDS = float(os.getenv("IFUND_HOLDINGS_CACHE_TTL", "300"))
# 跳过仅少数基金提前披露的最新季：样本须达到历史峰值的该比例。
MIN_QUARTER_COVERAGE = 0.20
MIN_QUARTER_HOLDERS = 20

_CACHE: dict[str, tuple[float, dict[str, Any]]] = {}
_CACHE_LOCK = threading.Lock()


def normalize_asset_code(code: str) -> str:
    """``600519.SH`` / ``sh600519`` → ``600519``（ifund.asset_code 为 6 位）。"""
    text = str(code or "").strip().upper()
    if "." in text:
        text = text.split(".", 1)[0]
    for prefix in ("SH", "SZ", "BJ"):
        if text.startswith(prefix) and len(text) > len(prefix):
            text = text[len(prefix):]
            break
    return text


def _empty(
    *,
    error: str | None = None,
    note: str | None = None,
    latest_available_quarter: str | None = None,
) -> dict[str, Any]:
    return {
        "available": False,
        "source": "ifund",
        "quarter": None,
        "latest_available_quarter": latest_available_quarter,
        "holder_count": None,
        "total_mkv": None,
        "float_ratio": None,
        "mkv_unit": "万元",
        "note": note or "基金持仓数据缺失",
        "error": error,
    }


def _pick_report_quarter(rows: list[tuple[str, int, float | None]]) -> tuple[str, int, float | None] | None:
    """取最近一期覆盖充分的报告期。

    ifund 的 ``quarter`` 形如 ``2026Q2``。最新季常只有少数基金提前披露
    （例如 2026Q3 仅 2 只），不能当「最近一期」口径。
    """
    if not rows:
        return None
    peak = max(count for _, count, _ in rows)
    threshold = max(MIN_QUARTER_HOLDERS, int(peak * MIN_QUARTER_COVERAGE))
    for quarter, count, mkv in sorted(rows, key=lambda item: item[0], reverse=True):
        if count >= threshold:
            return quarter, count, mkv
    return max(rows, key=lambda item: (item[1], item[0]))


def _open_readonly(db_path: str) -> sqlite3.Connection:
    uri = f"file:{db_path}?mode=ro"
    conn = sqlite3.connect(uri, uri=True, timeout=TIMEOUT_SECONDS)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA query_only=ON")
    return conn


def _query_stock_holdings(code: str, db_path: str) -> dict[str, Any]:
    asset = normalize_asset_code(code)
    if not asset:
        return _empty(error="bad_code", note="股票代码无效")
    path = Path(db_path)
    if not path.is_file():
        return _empty(error="db_missing", note="ifund 数据库不可用")

    conn = _open_readonly(str(path))
    try:
        quarter_rows = conn.execute(
            """
            SELECT quarter,
                   COUNT(DISTINCT fund_code) AS holder_count,
                   SUM(hold_market_value) AS total_mkv
            FROM fund_holdings
            WHERE holding_type = 'stock' AND asset_code = ?
            GROUP BY quarter
            """,
            (asset,),
        ).fetchall()
        picked = _pick_report_quarter(
            [
                (
                    str(row["quarter"]),
                    int(row["holder_count"] or 0),
                    None if row["total_mkv"] is None else float(row["total_mkv"]),
                )
                for row in quarter_rows
                if row["quarter"]
            ]
        )
        latest_db_quarter = conn.execute(
            "SELECT MAX(quarter) FROM fund_holdings WHERE holding_type = 'stock'"
        ).fetchone()
        latest_available = (
            str(latest_db_quarter[0]) if latest_db_quarter and latest_db_quarter[0] else None
        )
        if not picked:
            note = "ifund 无该股基金持仓"
            if latest_available:
                note += f"（库内最近季度 {latest_available}）"
            return _empty(note=note, latest_available_quarter=latest_available)
        quarter, holder_count, total_mkv = picked
        return {
            "available": holder_count > 0,
            "source": "ifund",
            "quarter": quarter,
            "latest_available_quarter": latest_available,
            "holder_count": holder_count,
            "total_mkv": total_mkv,
            "float_ratio": None,
            "mkv_unit": "万元",
            "note": (
                f"ifund fund_holdings，报告期 {quarter}；"
                "重仓口径=holding_type=stock；"
                "市值=hold_market_value 合计（万元）；"
                "占流通=合计市值/流通市值（同为万元）"
            ),
            "error": None,
        }
    finally:
        conn.close()


def attach_float_ratio(payload: dict[str, Any], circ_mv: Any) -> dict[str, Any]:
    """用 snapshot.circ_mv（万元）补占流通比。ifund 表无流通股本字段。"""
    result = dict(payload)
    try:
        circ = float(circ_mv)
    except (TypeError, ValueError):
        return result
    mkv = result.get("total_mkv")
    if circ in (0, None) or mkv is None:
        return result
    result["float_ratio"] = float(mkv) / circ * 100.0
    return result


def fetch_stock_holdings(
    code: str,
    *,
    db_path: str | None = None,
    circ_mv: Any = None,
    timeout: float | None = None,
    use_cache: bool = True,
) -> dict[str, Any]:
    """按股票代码取最近一期重仓基金汇总。失败不抛异常。"""
    asset = normalize_asset_code(code)
    path = db_path or DEFAULT_DB_PATH
    wait = TIMEOUT_SECONDS if timeout is None else timeout
    now = time.monotonic()
    if use_cache:
        with _CACHE_LOCK:
            cached = _CACHE.get(asset)
            if cached and now - cached[0] < CACHE_TTL_SECONDS:
                return attach_float_ratio(cached[1], circ_mv)

    try:
        with ThreadPoolExecutor(max_workers=1, thread_name_prefix="ifund-hold") as pool:
            payload = pool.submit(_query_stock_holdings, asset, path).result(timeout=wait)
    except FuturesTimeout:
        payload = _empty(error="timeout", note="基金持仓查询超时")
    except Exception as exc:  # noqa: BLE001 - 页面侧必须降级
        payload = _empty(error=type(exc).__name__, note="基金持仓数据缺失")

    if use_cache and payload.get("error") != "timeout":
        with _CACHE_LOCK:
            _CACHE[asset] = (time.monotonic(), dict(payload))
    return attach_float_ratio(payload, circ_mv)


def clear_cache() -> None:
    with _CACHE_LOCK:
        _CACHE.clear()
