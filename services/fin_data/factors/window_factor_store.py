"""窗口因子瘦 bar / 结果的文件落盘（方案乙，零 DDL）。

目录默认 ``services/fin_data/data/window_factors``，可用 ``FIN_DATA_WINDOW_DIR`` 覆盖。
写入先写同目录 ``.tmp`` 再 ``os.replace``，保证原子替换。
"""

from __future__ import annotations

import gzip
import json
import math
import os
import threading
from datetime import datetime
from pathlib import Path
from typing import Any

from core._timeutil import BJ_TZ
from factors.window_factors import algo_version

WINDOW_DIR_ENV = "FIN_DATA_WINDOW_DIR"
BARS_SUBDIR = "bars"
VALUES_SUBDIR = "values"

LEAN_BAR_KEYS = (
    "trade_date",
    "close",
    "high",
    "low",
    "adj_factor",
    "close_qfq",
    "high_qfq",
    "low_qfq",
    "vol",
    "rsi_qfq_12",
    "macd_qfq",
    "dif",
    "dea",
    "obv_qfq",
    "vr_qfq",
)

WINDOW_BAR_FETCH_FIELDS = (
    "ts_code,trade_date,close,high,low,close_qfq,high_qfq,low_qfq,vol,"
    "rsi_qfq_12,macd_qfq,macd_dif_qfq,macd_dea_qfq,obv_qfq,vr_qfq"
)

_write_lock = threading.Lock()


def window_root(root: str | Path | None = None) -> Path:
    if root is not None:
        return Path(root)
    env = (os.environ.get(WINDOW_DIR_ENV) or "").strip()
    if env:
        return Path(env)
    return Path(__file__).resolve().parents[1] / "data" / "window_factors"


def bars_path(trade_date: str, root: str | Path | None = None) -> Path:
    return window_root(root) / BARS_SUBDIR / f"{trade_date}.json.gz"


def values_path(trade_date: str, root: str | Path | None = None) -> Path:
    return window_root(root) / VALUES_SUBDIR / f"{trade_date}.json.gz"


def bars_exist(trade_date: str, root: str | Path | None = None) -> bool:
    return bars_path(trade_date, root).is_file()


def values_exist(trade_date: str, root: str | Path | None = None) -> bool:
    return values_path(trade_date, root).is_file()


def _finite(value: Any) -> float | None:
    if isinstance(value, bool) or value in (None, ""):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    if not math.isfinite(number):
        return None
    return number


def _first_finite(row: dict[str, Any], *keys: str) -> float | None:
    for key in keys:
        number = _finite(row.get(key))
        if number is not None:
            return number
    return None


def lean_bar_from_pro_row(row: dict[str, Any], trade_date: str) -> dict[str, Any]:
    """stk_factor_pro 行 → 瘦 bar（仅窗口因子需要的字段）。"""

    return {
        "trade_date": trade_date,
        # 不复权价与 qfq 分开存。qfq 不能回填到 close，否则除权后无法自行复权。
        "close": _first_finite(row, "close") if "close" in row else None,
        "high": _first_finite(row, "high") if "high" in row else None,
        "low": _first_finite(row, "low") if "low" in row else None,
        "adj_factor": _first_finite(row, "adj_factor"),
        "close_qfq": _first_finite(row, "close_qfq"),
        "high_qfq": _first_finite(row, "high_qfq"),
        "low_qfq": _first_finite(row, "low_qfq"),
        "vol": _first_finite(row, "vol", "volume"),
        "rsi_qfq_12": _first_finite(row, "rsi_qfq_12", "pro_rsi_12", "rsi_12", "rsi"),
        "macd_qfq": _first_finite(row, "macd_qfq", "pro_macd", "macd"),
        "dif": _first_finite(row, "dif", "macd_dif_qfq", "pro_macd_dif", "macd_dif"),
        "dea": _first_finite(row, "dea", "macd_dea_qfq", "pro_macd_dea", "macd_dea"),
        "obv_qfq": _first_finite(row, "obv_qfq", "pro_obv", "obv"),
        "vr_qfq": _first_finite(row, "vr_qfq", "pro_vr", "vr"),
    }


def _bar_missing(bar: dict[str, Any]) -> bool:
    adj = bar.get("adj_factor")
    if (
        isinstance(adj, (int, float))
        and not isinstance(adj, bool)
        and adj > 0
        and bar.get("close") is not None
        and bar.get("high") is not None
        and bar.get("low") is not None
    ):
        return False
    return (
        bar.get("close_qfq") is None
        or bar.get("high_qfq") is None
        or bar.get("low_qfq") is None
    )


def build_payload(
    *,
    trade_date: str,
    items: dict[str, Any],
    missing_count: int,
    generated_at: str | None = None,
) -> dict[str, Any]:
    stamp = generated_at or datetime.now(BJ_TZ).isoformat(timespec="seconds")
    return {
        "algo_version": algo_version,
        "generated_at": stamp,
        "date": trade_date,
        "row_count": len(items),
        "missing_count": int(missing_count),
        "items": items,
    }


def atomic_write_json_gz(path: Path, payload: dict[str, Any]) -> None:
    """写 tmp 再 rename；成功后不留 tmp。"""

    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_name(f".{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    with _write_lock:
        try:
            with gzip.open(tmp_path, "wt", encoding="utf-8") as handle:
                json.dump(payload, handle, ensure_ascii=False, separators=(",", ":"))
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp_path, path)
        finally:
            try:
                tmp_path.unlink()
            except FileNotFoundError:
                pass


def read_json_gz(path: Path) -> dict[str, Any]:
    with gzip.open(path, "rt", encoding="utf-8") as handle:
        payload = json.load(handle)
    if not isinstance(payload, dict):
        raise TypeError(f"窗口因子文件根节点必须是对象：{path}")
    return payload


def write_bars(
    trade_date: str,
    items: dict[str, dict[str, Any]],
    *,
    root: str | Path | None = None,
    generated_at: str | None = None,
    price_basis: str | None = None,
) -> dict[str, Any]:
    missing = sum(1 for bar in items.values() if _bar_missing(bar))
    payload = build_payload(
        trade_date=trade_date,
        items=items,
        missing_count=missing,
        generated_at=generated_at,
    )
    if price_basis:
        payload["price_basis"] = price_basis
    atomic_write_json_gz(bars_path(trade_date, root), payload)
    return payload


def write_values(
    trade_date: str,
    items: dict[str, dict[str, Any]],
    *,
    root: str | Path | None = None,
    generated_at: str | None = None,
    missing_count: int | None = None,
    extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    if missing_count is None:
        missing_count = sum(
            1 for row in items.values() for value in row.values() if value is None
        )
    payload = build_payload(
        trade_date=trade_date,
        items=items,
        missing_count=missing_count,
        generated_at=generated_at,
    )
    for key, value in (extra or {}).items():
        if key not in payload:
            payload[key] = value
    atomic_write_json_gz(values_path(trade_date, root), payload)
    return payload


def read_bars(trade_date: str, root: str | Path | None = None) -> dict[str, Any] | None:
    path = bars_path(trade_date, root)
    if not path.is_file():
        return None
    return read_json_gz(path)


def read_values(
    trade_date: str, root: str | Path | None = None
) -> dict[str, Any] | None:
    path = values_path(trade_date, root)
    if not path.is_file():
        return None
    return read_json_gz(path)


__all__ = [
    "BARS_SUBDIR",
    "LEAN_BAR_KEYS",
    "VALUES_SUBDIR",
    "WINDOW_BAR_FETCH_FIELDS",
    "WINDOW_DIR_ENV",
    "algo_version",
    "atomic_write_json_gz",
    "bars_exist",
    "bars_path",
    "build_payload",
    "lean_bar_from_pro_row",
    "read_bars",
    "read_json_gz",
    "read_values",
    "values_exist",
    "values_path",
    "window_root",
    "write_bars",
    "write_values",
]
