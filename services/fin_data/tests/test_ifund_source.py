# -*- coding: utf-8 -*-
"""ifund 数据源：默认 MySQL、SQLite 显式回退、截止日期与 stale 标记。"""

from __future__ import annotations

import importlib.util
import sqlite3
from datetime import date
from pathlib import Path

from core.fund_market import (
    _inherit_freshness,
    _load_ai_pick_universe,
    _stale_risk_lines,
    _with_ifund_freshness,
    annotate_from_snapshot,
    build_ai_themes,
    build_companies,
    build_etf,
    build_flows,
    build_holdings,
    build_managers,
    build_overview,
    build_performance,
    build_report,
    build_style,
    build_types,
)
from core.ifund_db import (
    IfundConfig,
    IfundDbError,
    _PROBES,
    adapt_mysql_sql,
    assess_freshness,
    clear_freshness_cache,
    connect_sqlite,
    parse_as_of,
    resolve_ifund_config,
)


def _holdings_module():
    """按文件加载，避开 onepage/__init__.py 的 pandas 依赖。"""
    path = Path(__file__).resolve().parents[1] / "onepage" / "ifund_holdings.py"
    spec = importlib.util.spec_from_file_location("ifund_holdings_under_test", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _cfg(backend: str = "mysql") -> IfundConfig:
    if backend == "sqlite":
        return IfundConfig(backend="sqlite", path="/tmp/ifund.db", locator="sqlite:///tmp/ifund.db")
    return IfundConfig(
        backend="mysql",
        locator="mysql://fin_data@192.168.0.9:3306/ifund",
        host="192.168.0.9",
        port=3306,
        user="fin_data",
        database="ifund",
    )


def _use_sqlite(monkeypatch, path: str) -> None:
    monkeypatch.delenv("IFUND_DB_URI", raising=False)
    monkeypatch.setenv("IFUND_DB_BACKEND", "sqlite")
    monkeypatch.setenv("IFUND_DB_PATH", path)
    monkeypatch.setenv("IFUND_STALE_LAG_DAYS", "8")
    clear_freshness_cache()


def _seed_market(path: Path, nav_date: str, trade_date: str) -> None:
    conn = sqlite3.connect(path)
    conn.executescript(
        """
        CREATE TABLE funds (fund_code TEXT PRIMARY KEY);
        CREATE TABLE fund_details (
            fund_code TEXT,
            fund_name TEXT,
            fund_type TEXT,
            fund_company TEXT,
            scale REAL,
            fetch_time TEXT,
            trade_date TEXT,
            establish_date TEXT,
            return_1y REAL,
            return_3y REAL,
            sharpe_1y REAL,
            drawdown_1y REAL
        );
        CREATE TABLE fund_nav (
            fund_code TEXT,
            trade_date TEXT,
            nav REAL,
            acc_nav REAL,
            daily_return REAL,
            adj_nav REAL,
            adj_src TEXT,
            fetch_time TEXT
        );
        """
    )
    conn.execute("INSERT INTO funds (fund_code) VALUES ('000001')")
    conn.execute("INSERT INTO funds (fund_code) VALUES ('510300')")
    conn.execute(
        """
        INSERT INTO fund_details
        (fund_code, fund_name, fund_type, fund_company, scale, fetch_time, trade_date,
         establish_date, return_1y, return_3y, sharpe_1y, drawdown_1y)
        VALUES ('000001', '示例混合', '混合型', '示例基金', 12.5, ?, ?, '2020-01-02', 8.2, 20, 1.1, -6)
        """,
        (f"{trade_date} 18:00:00", trade_date),
    )
    conn.execute(
        """
        INSERT INTO fund_details
        (fund_code, fund_name, fund_type, fund_company, scale, fetch_time, trade_date,
         establish_date, return_1y, return_3y, sharpe_1y, drawdown_1y)
        VALUES ('510300', '示例ETF', '指数型ETF', '示例基金', 80, ?, ?, '2012-05-04', 5, 15, 0.8, -10)
        """,
        (f"{trade_date} 18:00:00", trade_date),
    )
    conn.execute(
        "INSERT INTO fund_nav (fund_code, trade_date, nav, acc_nav) VALUES ('000001', ?, 1.23, 1.40)",
        (nav_date,),
    )
    conn.commit()
    conn.close()


def test_default_backend_is_mysql_even_if_sqlite_path_is_set(monkeypatch) -> None:
    monkeypatch.delenv("IFUND_DB_URI", raising=False)
    monkeypatch.delenv("IFUND_DB_BACKEND", raising=False)
    monkeypatch.setenv("IFUND_DB_PATH", "/tmp/legacy.db")
    monkeypatch.delenv("IFUND_DB_NAME", raising=False)
    cfg = resolve_ifund_config()
    assert cfg.backend == "mysql"
    assert cfg.database == "ifund"
    assert "/tmp/legacy.db" not in cfg.locator
    if cfg.password:
        assert cfg.password not in cfg.locator


def test_sqlite_backend_is_explicit(monkeypatch) -> None:
    monkeypatch.delenv("IFUND_DB_URI", raising=False)
    monkeypatch.setenv("IFUND_DB_BACKEND", "sqlite")
    monkeypatch.setenv("IFUND_DB_PATH", "/tmp/ifund-legacy.db")
    cfg = resolve_ifund_config()
    assert cfg.backend == "sqlite"
    assert cfg.path == "/tmp/ifund-legacy.db"
    assert cfg.data_source == "ifund_sqlite"


def test_mysql_uri_hides_password_and_overrides_backend(monkeypatch) -> None:
    monkeypatch.setenv("IFUND_DB_BACKEND", "sqlite")
    monkeypatch.setenv(
        "IFUND_DB_URI",
        "mysql+pymysql://fin_data:s3cret%40x@192.168.0.9:3306/ifund",
    )
    cfg = resolve_ifund_config()
    assert cfg.backend == "mysql"
    assert cfg.host == "192.168.0.9"
    assert cfg.port == 3306
    assert cfg.user == "fin_data"
    assert cfg.password == "s3cret@x"
    assert cfg.database == "ifund"
    assert "s3cret" not in cfg.locator
    assert cfg.locator == "mysql://fin_data@192.168.0.9:3306/ifund"


def test_file_uri_selects_sqlite(monkeypatch) -> None:
    monkeypatch.setenv("IFUND_DB_URI", "file:/tmp/ifund.db?mode=ro")
    cfg = resolve_ifund_config()
    assert cfg.backend == "sqlite"
    assert cfg.path == "/tmp/ifund.db"


def test_adapt_mysql_sql_escapes_like_and_placeholders() -> None:
    sql = "SELECT * FROM fund_details WHERE fund_type LIKE '%ETF%' AND scale > ? LIMIT ?"
    adapted = adapt_mysql_sql(sql)
    assert adapted.count("%s") == 2
    assert "%%ETF%%" in adapted
    assert "?" not in adapted
    plain = "SELECT COUNT(*) FROM fund_details WHERE fund_name LIKE '%ETF%'"
    assert adapt_mysql_sql(plain) == plain


def test_parse_as_of_accepts_mysql_dates() -> None:
    assert parse_as_of(date(2026, 10, 20)) == date(2026, 10, 20)
    assert parse_as_of("2026-08-31 18:00:00") == date(2026, 8, 31)
    assert parse_as_of("20260831") == date(2026, 8, 31)
    assert parse_as_of("2026Q2") is None


def test_assess_freshness_marks_week_old_sqlite_freeze() -> None:
    markers = {
        "fund_nav.trade_date": date(2026, 8, 31),
        "fund_details.trade_date": date(2026, 8, 31),
        "fund_details.fetch_time": date(2026, 9, 4),
    }
    info = assess_freshness(markers, _cfg(), today=date(2026, 10, 20), threshold_days=8)
    assert info["data_source"] == "ifund_mysql"
    assert info["data_as_of"] == "2026-08-31"
    assert info["data_as_of_field"] == "fund_nav.trade_date"
    assert info["reference_trading_day"] == "2026-10-20"
    assert info["lag_days"] == 50
    assert info["stale"] is True
    assert "数据过期" in info["freshness_alert"]
    assert "snap_date" in info["freshness_alert"]
    assert "s3cret" not in str(info["data_locator"])


def test_assess_freshness_uses_older_table_not_the_fresh_one() -> None:
    markers = {
        "fund_nav.trade_date": date(2026, 10, 20),
        "fund_details.trade_date": date(2026, 8, 31),
        "fund_details.fetch_time": date(2026, 10, 20),
    }
    info = assess_freshness(markers, _cfg(), today=date(2026, 10, 20), threshold_days=8)
    assert info["data_as_of"] == "2026-08-31"
    assert info["data_as_of_field"] == "fund_details.trade_date"
    assert info["stale"] is True


def test_assess_freshness_fresh_and_weekend_reference() -> None:
    markers = {
        "fund_nav.trade_date": date(2026, 10, 16),
        "fund_details.trade_date": date(2026, 10, 16),
        "fund_details.fetch_time": date(2026, 10, 16),
    }
    info = assess_freshness(markers, _cfg(), today=date(2026, 10, 18), threshold_days=8)
    assert info["reference_trading_day"] == "2026-10-16"
    assert info["lag_days"] == 0
    assert info["stale"] is False
    assert info["freshness_alert"] is None
    assert info["freshness_status"] == "fresh"


def test_assess_freshness_unknown_when_no_marker() -> None:
    info = assess_freshness({}, _cfg("sqlite"), today=date(2026, 10, 20), threshold_days=8)
    assert info["data_as_of"] is None
    assert info["stale"] is None
    assert info["freshness_status"] == "unknown"
    assert info["freshness_alert"]


def test_sqlite_fallback_overview_stale_and_fresh(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setattr("core.ifund_db.reference_today", lambda: date(2026, 10, 20))
    stale_db = tmp_path / "stale.db"
    _seed_market(stale_db, "2026-08-31", "2026-08-31")
    _use_sqlite(monkeypatch, str(stale_db))
    payload = build_overview()
    assert payload["success"] is True
    assert payload["fund_total"] == 2
    assert payload["source"] == "ifund_sqlite_ro"
    assert payload["data_source"] == "ifund_sqlite"
    assert payload["data_backend"] == "sqlite"
    assert payload["data_as_of"] == "2026-08-31"
    assert payload["stale"] is True
    assert payload["freshness_status"] == "stale"
    assert "数据过期" in payload["note"]
    assert "数据过期" in payload["freshness_alert"]
    assert str(stale_db) in payload["data_locator"]

    fresh_db = tmp_path / "fresh.db"
    _seed_market(fresh_db, "2026-10-20", "2026-10-20")
    _use_sqlite(monkeypatch, str(fresh_db))
    fresh = build_overview()
    assert fresh["data_as_of"] == "2026-10-20"
    assert fresh["stale"] is False
    assert fresh["freshness_alert"] is None
    assert "数据过期" not in (fresh["note"] or "")

    ranked = build_performance("指数", "1y", "return", 5)
    assert ranked["success"] is True
    assert ranked["data_source"] == "ifund_sqlite"
    assert ranked["stale"] is False
    assert [item["fund_code"] for item in ranked["items"]] == ["510300"]


def test_sqlite_like_query_keeps_percent_literals(tmp_path: Path) -> None:
    path = tmp_path / "like.db"
    _seed_market(path, "2026-10-20", "2026-10-20")
    conn = connect_sqlite(str(path))
    try:
        rows = conn.execute(
            "SELECT fund_code FROM fund_details WHERE fund_type LIKE '%ETF%' AND scale > ?",
            (10,),
        ).fetchall()
        assert [row["fund_code"] for row in rows] == ["510300"]
    finally:
        conn.close()


def test_unmarked_snapshot_is_flagged_stale() -> None:
    out = annotate_from_snapshot(
        {"success": True, "source": "ifund_sqlite_ro", "note": "规模为披露口径"},
        "2026-10-20 08:42:00+08:00",
        "2026-10-20",
    )
    assert out["source"] == "db_snapshot"
    assert out["snap_date"] == "2026-10-20"
    assert out["stale"] is True
    assert out["freshness_status"] == "unmarked"
    assert "未标注数据截至日期" in out["note"]
    assert "snap_date" in out["freshness_alert"]


def test_marked_snapshot_keeps_underlying_as_of() -> None:
    out = annotate_from_snapshot(
        {
            "success": True,
            "source": "ifund_mysql_ro",
            "data_source": "ifund_mysql",
            "data_as_of": "2026-08-31",
            "stale": True,
            "freshness_status": "stale",
            "freshness_alert": "数据过期：截至 2026-08-31",
            "note": "数据过期：截至 2026-08-31；规模为披露口径",
        },
        "2026-10-20 08:42:00+08:00",
        "2026-10-20",
    )
    assert out["source"] == "db_snapshot"
    assert out["data_source"] == "ifund_mysql"
    assert out["data_as_of"] == "2026-08-31"
    assert out["stale"] is True
    assert out["snap_date"] == "2026-10-20"
    assert out["note"].count("数据过期") == 1


def test_inherit_unmarked_snapshot_is_not_fresh() -> None:
    info = _inherit_freshness(
        [
            {"_from": "snapshot", "success": True, "fund_total": 9},
            {"_from": "live", "data_as_of": "2026-10-20", "stale": False, "data_source": "ifund_mysql"},
        ]
    )
    assert info["stale"] is True
    assert info["freshness_status"] == "unmarked"
    assert "未标注" in info["freshness_alert"]


def test_decorator_keeps_unmarked_when_live_db_is_fresh(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setattr("core.ifund_db.reference_today", lambda: date(2026, 10, 20))
    fresh_db = tmp_path / "fresh.db"
    _seed_market(fresh_db, "2026-10-20", "2026-10-20")
    _use_sqlite(monkeypatch, str(fresh_db))

    @_with_ifund_freshness
    def composed() -> dict:
        inherited = _inherit_freshness(
            [{"_from": "snapshot", "success": True, "note": "旧快照"}]
        )
        body = {
            "success": True,
            "source": "snapshot_or_aggregate",
            "note": "全部读自当日快照",
            "markdown": "# 周报\n",
        }
        body.update(inherited)
        return body

    out = composed()
    assert out["stale"] is True
    assert out["freshness_status"] == "unmarked"
    assert out["data_as_of"] is None
    assert "未标注数据截至日期" in out["note"]
    assert "未标注数据截至日期" in out["markdown"]
    assert out["data_source"] == "ifund_sqlite"


def test_stale_risk_line_is_visible() -> None:
    lines = _stale_risk_lines(
        {"stale": True, "freshness_alert": "数据过期：截至 2026-08-31"},
        {"stale": False, "freshness_alert": None},
    )
    assert lines == ["数据过期：截至 2026-08-31"]


def test_holdings_sqlite_path_reports_source_and_does_not_look_fresh(tmp_path: Path) -> None:
    holdings = _holdings_module()
    holdings.clear_cache()
    path = tmp_path / "hold.db"
    conn = sqlite3.connect(path)
    conn.execute(
        """
        CREATE TABLE fund_holdings (
            fund_code TEXT, quarter TEXT, holding_type TEXT,
            asset_code TEXT, asset_name TEXT, hold_market_value REAL
        )
        """
    )
    rows = [("110022", "2026Q2", "600519", 100.0)]
    for i in range(30):
        rows.append((f"10{i:04d}", "2026Q2", "600519", 10.0))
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
    payload = holdings.fetch_stock_holdings("600519.SH", db_path=str(path), use_cache=False)
    assert payload["available"] is True
    assert payload["source"] == "ifund"
    assert payload["data_source"] == "ifund_sqlite"
    assert payload["quarter"] == "2026Q2"
    assert payload["stale"] is None
    assert payload["freshness_status"] == "unknown"
    assert "无法确认是否过期" in (payload["note"] or "")


def _schema_path() -> Path:
    return Path(__file__).resolve().parent / "fixtures" / "ifund_schema.sql"


def _seed_schema_db(path: Path) -> None:
    conn = sqlite3.connect(path)
    conn.executescript(_schema_path().read_text(encoding="utf-8"))
    conn.execute(
        "INSERT INTO funds (code, name, fund_type) VALUES ('000001', '示例混合', '混合型')"
    )
    conn.execute(
        "INSERT INTO funds (code, name, fund_type) VALUES ('510300', '示例ETF', '指数型ETF')"
    )
    detail = (
        "INSERT INTO fund_details ("
        "fund_code, fund_name, fund_type, fund_company, fund_manager, scale, "
        "fetch_time, trade_date, establish_date, position_stock, "
        "return_1y, return_3y, return_ytd, sharpe_1y, drawdown_1y, "
        "volatility_1y, max_drawdown_1y"
        ") VALUES (?, ?, ?, '示例基金', '张三', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
    )
    conn.execute(
        detail,
        (
            "000001", "示例混合", "混合型", 12.5,
            "2026-10-16 18:00:00", "2026-10-16", "2020-01-02", 80,
            8.2, 20, 6, 1.1, -6, 12, -8,
        ),
    )
    conn.execute(
        detail,
        (
            "510300", "示例ETF", "指数型ETF", 80,
            "2026-10-16 18:00:00", "2026-10-16", "2026-09-01", 95,
            5, 15, 4, 0.8, -10, 18, -15,
        ),
    )
    conn.execute(
        """
        INSERT INTO fund_nav
        (fund_code, trade_date, nav, acc_nav, daily_return, adj_nav, adj_src, fetch_time)
        VALUES ('000001', '2026-10-16', 1.23, 2.40, 0.01, 1.25, 'event', '2026-10-16 20:00:00')
        """
    )
    conn.execute("INSERT INTO trade_dates (trade_date) VALUES ('2026-10-16')")
    conn.execute(
        """
        INSERT INTO fund_holdings
        (fund_code, quarter, holding_type, asset_code, asset_name, hold_ratio, hold_market_value)
        VALUES ('000001', '2026Q2', 'stock', '600519', '贵州茅台', 8.5, 1200)
        """
    )
    conn.execute(
        """
        INSERT INTO fund_manager_tenure
        (fund_code, seq, is_current, managers, tenure_days, tenure_return, start_date)
        VALUES ('000001', 0, 1, '张三', 800, 30, '2024-01-02')
        """
    )
    conn.execute(
        """
        INSERT INTO stock_industry (stock_code, stock_name, sw_l1, sw_l2, sw_l3)
        VALUES ('600519', '贵州茅台', '食品饮料', '白酒', '白酒')
        """
    )
    conn.commit()
    conn.close()


def test_probe_sql_uses_fund_nav_trade_date() -> None:
    joined = "\n".join(sql for _, sql in _PROBES)
    assert "nav_date" not in joined
    assert _PROBES[0] == (
        "fund_nav.trade_date",
        "SELECT MAX(trade_date) AS d FROM fund_nav",
    )


def test_queries_run_against_ifund_schema(monkeypatch, tmp_path: Path) -> None:
    """看板 SQL 对着 ifund DDL 跑。funds.code / fund_nav.trade_date 列名错误会在这里失败。"""
    monkeypatch.setattr("core.ifund_db.reference_today", lambda: date(2026, 10, 20))
    monkeypatch.setattr("core.fund_market.today_bj", lambda: date(2026, 10, 20))
    monkeypatch.setattr(
        "core.fund_market.fetch_tushare",
        lambda path, params=None: (
            (
                [{
                    "ts_code": "600519.SH",
                    "trade_date": "20261016",
                    "circ_mv": 2_000_000,
                    "total_mv": 2_200_000,
                    "pe_ttm": 25,
                    "pb": 8,
                }],
                None,
            )
            if "daily-basic" in path
            else ([], "schema test skips tushare")
        ),
    )
    db = tmp_path / "ifund-schema.db"
    _seed_schema_db(db)
    _use_sqlite(monkeypatch, str(db))
    monkeypatch.setattr("core.fund_market.read_snapshot", lambda *_a, **_k: None)
    import core.fund_market as fund_market

    fund_market._AI_HOLDINGS_DS = None

    overview = build_overview()
    assert overview["success"] is True
    assert overview["fund_total"] == 2
    assert overview["data_as_of"] == "2026-10-16"
    assert overview["data_as_of_field"] == "fund_nav.trade_date"
    assert overview["stale"] is False
    assert "nav_date" not in str(overview.get("data_as_of_detail"))

    types = build_types()
    assert types["success"] is True
    mixed = next(item for item in types["categories"] if item["category"] == "混合")
    assert mixed["count"] == 1

    ranked = build_performance("指数", "1y", "return", 5)
    assert [item["fund_code"] for item in ranked["items"]] == ["510300"]

    companies = build_companies()
    assert companies["success"] is True
    assert companies["top20"][0]["fund_company"] == "示例基金"

    holdings = build_holdings()
    assert holdings["success"] is True
    assert holdings["quarter"] == "2026Q2"
    assert holdings["top50"][0]["asset_code"] == "600519"
    assert holdings["industry_l1"][0]["sw_l1"] == "食品饮料"

    managers = build_managers()
    assert managers["success"] is True
    assert managers["top30"][0]["manager"] == "张三"

    themes = build_ai_themes()
    assert themes["success"] is True
    assert themes["quarter"] == "2026Q2"

    style = build_style()
    assert style["success"] is True
    assert style["annotated_count"] == 1

    etf = build_etf()
    assert etf["success"] is True
    assert etf["etf_count"] == 1

    flows = build_flows()
    assert flows["success"] is True
    assert flows["new_count"] >= 1

    details, tenure_years, err = _load_ai_pick_universe()
    assert err is None
    assert {row["fund_code"] for row in details} == {"000001", "510300"}
    assert tenure_years["000001"] > 0

    page = _holdings_module()
    page.clear_cache()
    stock = page.fetch_stock_holdings("600519.SH", db_path=str(db), use_cache=False)
    assert stock["available"] is True
    assert stock["quarter"] == "2026Q2"
    assert stock["data_as_of_field"] == "fund_nav.trade_date"


def test_mysql_read_failure_does_not_fall_back_to_sqlite(monkeypatch, tmp_path: Path) -> None:
    legacy = tmp_path / "legacy.db"
    _seed_market(legacy, "2026-10-20", "2026-10-20")
    monkeypatch.delenv("IFUND_DB_URI", raising=False)
    monkeypatch.delenv("IFUND_DB_BACKEND", raising=False)
    monkeypatch.setenv("IFUND_DB_PATH", str(legacy))
    clear_freshness_cache()

    opened = {"n": 0}
    real_sqlite = connect_sqlite

    def _spy_sqlite(path: str, timeout: float = 5.0):
        opened["n"] += 1
        return real_sqlite(path, timeout=timeout)

    def _boom(_cfg, timeout: float = 5.0):
        raise IfundDbError("Access denied for user 'fin_data'@'%' to database 'ifund'")

    monkeypatch.setattr("core.ifund_db.connect_sqlite", _spy_sqlite)
    monkeypatch.setattr("core.ifund_db._connect_mysql", _boom)
    monkeypatch.setattr("core.fund_market.read_snapshot", lambda *_a, **_k: None)

    overview = build_overview()
    assert overview["success"] is False
    assert overview["freshness_status"] == "unavailable"
    assert overview["stale"] is True
    assert overview["data_source"] == "ifund_mysql"
    assert "未回退 SQLite" in overview["note"]
    assert overview.get("fund_total") is None
    assert str(legacy) not in str(overview.get("data_locator"))
    assert opened["n"] == 0

    style = build_style()
    assert style["success"] is False
    assert style["freshness_status"] == "unavailable"
    assert "未回退 SQLite" in style["note"]

    report = build_report()
    assert report["success"] is False
    assert report["freshness_status"] == "unavailable"
    assert "overview" in report["failed_inputs"]
    assert "未回退 SQLite" in report["note"]
    assert opened["n"] == 0

    page = _holdings_module()
    page.clear_cache()
    stock = page.fetch_stock_holdings("600519.SH", use_cache=False)
    assert stock["available"] is False
    assert stock["freshness_status"] == "unavailable"
    assert "未回退 SQLite" in stock["note"]
    assert opened["n"] == 0
