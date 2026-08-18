from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from onepage.ifund_holdings import (
    attach_float_ratio,
    clear_cache,
    fetch_stock_holdings,
    normalize_asset_code,
    _pick_report_quarter,
)


def _make_db(tmp_path: Path) -> str:
    path = tmp_path / "ifund.db"
    conn = sqlite3.connect(path)
    conn.execute(
        """
        CREATE TABLE fund_holdings (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            fund_code TEXT NOT NULL,
            quarter TEXT NOT NULL,
            holding_type TEXT NOT NULL DEFAULT 'stock',
            asset_code TEXT NOT NULL,
            asset_name TEXT NOT NULL DEFAULT '',
            hold_ratio REAL,
            hold_amount REAL,
            hold_market_value REAL,
            raw_data TEXT DEFAULT '{}',
            fetch_time TEXT
        )
        """
    )
    rows = [
        ("561490", "2026Q3", "600519", 363.27),
        ("561630", "2026Q3", "600519", 75.06),
        ("110022", "2026Q2", "600519", 94838.96),
        ("161725", "2026Q2", "600519", 540874.95),
        ("005827", "2026Q2", "600519", 114814.71),
    ]
    for i in range(25):
        rows.append((f"10{i:04d}", "2026Q2", "600519", 100.0 + i))
    conn.executemany(
        """
        INSERT INTO fund_holdings
        (fund_code, quarter, holding_type, asset_code, asset_name, hold_market_value)
        VALUES (?, ?, 'stock', ?, '贵州茅台', ?)
        """,
        rows,
    )
    conn.commit()
    conn.close()
    return str(path)


def test_normalize_asset_code() -> None:
    assert normalize_asset_code("600519.SH") == "600519"
    assert normalize_asset_code("sh600519") == "600519"
    assert normalize_asset_code("000001.SZ") == "000001"


def test_pick_report_quarter_skips_sparse_latest() -> None:
    picked = _pick_report_quarter([
        ("2026Q3", 2, 438.0),
        ("2026Q2", 1728, 7000000.0),
        ("2026Q1", 2408, 13000000.0),
    ])
    assert picked is not None
    assert picked[0] == "2026Q2"
    assert picked[1] == 1728


def test_fetch_stock_holdings_from_sqlite(tmp_path: Path) -> None:
    clear_cache()
    db_path = _make_db(tmp_path)
    payload = fetch_stock_holdings("600519.SH", db_path=db_path, circ_mv=160000000, use_cache=False)
    assert payload["available"] is True
    assert payload["source"] == "ifund"
    assert payload["quarter"] == "2026Q2"
    assert payload["holder_count"] == 28
    assert payload["total_mkv"] == pytest.approx(753328.62, rel=1e-4)
    assert payload["float_ratio"] == pytest.approx(payload["total_mkv"] / 160000000 * 100.0)
    assert payload["mkv_unit"] == "万元"
    assert "2026Q2" in (payload["note"] or "")


def test_fetch_stock_holdings_missing_db_degrades(tmp_path: Path) -> None:
    clear_cache()
    payload = fetch_stock_holdings("600519", db_path=str(tmp_path / "nope.db"), use_cache=False)
    assert payload["available"] is False
    assert payload["holder_count"] is None
    assert payload["error"] == "db_missing"


def test_fetch_stock_holdings_empty_stock(tmp_path: Path) -> None:
    clear_cache()
    db_path = _make_db(tmp_path)
    payload = fetch_stock_holdings("999999", db_path=db_path, use_cache=False)
    assert payload["available"] is False
    assert "ifund 无该股基金持仓" in (payload["note"] or "")
    assert payload["latest_available_quarter"] == "2026Q3"


def test_cache_returns_same_payload(tmp_path: Path) -> None:
    clear_cache()
    db_path = _make_db(tmp_path)
    first = fetch_stock_holdings("600519", db_path=db_path, use_cache=True)
    path = Path(db_path)
    path.unlink()
    second = fetch_stock_holdings("600519", db_path=db_path, use_cache=True)
    assert second["available"] is True
    assert second["holder_count"] == first["holder_count"]


def test_attach_float_ratio_skips_invalid_circ() -> None:
    payload = {"available": True, "total_mkv": 100.0, "float_ratio": None}
    assert attach_float_ratio(payload, None)["float_ratio"] is None
    assert attach_float_ratio(payload, 0)["float_ratio"] is None
    assert attach_float_ratio(payload, 200)["float_ratio"] == pytest.approx(50.0)


def test_fetch_does_not_write_sqlite(tmp_path: Path) -> None:
    db_path = _make_db(tmp_path)
    before = Path(db_path).stat().st_mtime_ns
    fetch_stock_holdings("600519", db_path=db_path, use_cache=False)
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    try:
        conn.execute("INSERT INTO fund_holdings (fund_code, quarter, holding_type, asset_code) VALUES ('x','2026Q2','stock','1')")
        raise AssertionError("readonly connection should not allow write")
    except sqlite3.OperationalError:
        pass
    finally:
        conn.close()
    assert Path(db_path).stat().st_mtime_ns == before
