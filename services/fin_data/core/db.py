#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
同花快讯 SQLite 数据库模块：建表、写入、查询接口。

数据库文件默认：项目根目录下 data/fin_data.db
"""

import json
import os
import sqlite3
import time
from calendar import timegm
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

from core.db_config import FIN_DATA_LEGACY_WRITE

BEIJING_TZ = timezone(timedelta(hours=8))

# ─── 查询限流上限 ──────────────────────────────────────────
# 这些常量用来挡掉"跨年请求拉百万行"的 DoS / 误用，不是性能优化。
# 实际生产单日同花快讯数百到一千多条，list_by_date 5000 是 5 倍冗余；
# list_by_date_range 默认窗口 180 天足够覆盖任何合理用户场景；超出
# 抛 ValueError 让 router 转成 400，提示用户切窗。
MAX_FLASH_PER_DAY = 5000
MAX_FLASH_RANGE_DAYS = 180
MAX_FLASH_RANGE_ROWS = 50000
MAX_SEARCH_LIMIT = 1000


def _check_date_window(start_date: str, end_date: str, max_days: int = MAX_FLASH_RANGE_DAYS) -> None:
    """Raise ValueError if start..end exceeds max_days. Caller must pass
    YYYY-MM-DD strings; malformed dates fall through unchanged so the SQL
    layer can produce its own error."""
    try:
        s = datetime.strptime(start_date, "%Y-%m-%d")
        e = datetime.strptime(end_date, "%Y-%m-%d")
    except ValueError:
        return  # 留给底层 SQL 决定怎么处理
    span = (e - s).days
    if span < 0:
        raise ValueError("start_date must be <= end_date")
    if span > max_days:
        raise ValueError(f"date range too wide: {span} days > {max_days} limit")

def _project_root() -> str:
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

def get_db_path() -> str:
    from core.db_config import DB_SQLITE_PATH
    return DB_SQLITE_PATH


def _yyyymmdd_to_date_str(v: int | str) -> str:
    """
    将 YYYYMMDD（int 或 str）转换为 YYYY-MM-DD。
    若格式不合法则返回空字符串。
    """
    s = str(v)
    if len(s) != 8 or not s.isdigit():
        return ""
    return f"{s[0:4]}-{s[4:6]}-{s[6:8]}"

# 基础表结构：同花快讯 + 优品题材
SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS ths_flash (
    id              INTEGER PRIMARY KEY,
    seq             INTEGER,
    title           TEXT NOT NULL,
    summary         TEXT,
    create_time     INTEGER NOT NULL,
    update_time     INTEGER,
    url             TEXT,
    app_url         TEXT,
    share_url       TEXT,
    type            INTEGER,
    pic_url         TEXT,
    source          TEXT,
    read_amount     INTEGER,
    share_amount    INTEGER,
    stocks_json     TEXT,
    fields_json     TEXT,
    tags_json       TEXT,
    date            TEXT NOT NULL,
    created_at     TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_ths_flash_date ON ths_flash(date);
CREATE INDEX IF NOT EXISTS idx_ths_flash_create_time ON ths_flash(create_time);
CREATE INDEX IF NOT EXISTS idx_ths_flash_title ON ths_flash(title);

-- 优品题材：按日的题材列表
CREATE TABLE IF NOT EXISTS yp_topic_daily (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    source_id       TEXT NOT NULL,          -- 数据分类，如 yp_topic
    date            TEXT NOT NULL,          -- YYYY-MM-DD
    plate_code      TEXT NOT NULL,          -- sPlateCode
    plate_name      TEXT NOT NULL,          -- sPlateName
    parent_name     TEXT,                   -- parentName
    drive_logic     TEXT,                   -- driveLogic
    level           INTEGER,                -- iLevel
    cons_total      INTEGER,                -- iConsTotal
    market          INTEGER,
    score           REAL,                   -- topic_ranking multi-factor score
    factors_json    TEXT,                   -- factor snapshot for score traceability
    tags_json       TEXT,                   -- ranking tags
    ranked_at       TEXT,                   -- last score calculation time
    create_time_ts  INTEGER,                -- createTime (秒)
    update_time_ts  INTEGER,                -- updateTime (秒)
    raw_json        TEXT,
    created_at      TEXT NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_yp_topic_daily_key
    ON yp_topic_daily(source_id, date, plate_code);
CREATE INDEX IF NOT EXISTS idx_yp_topic_daily_date
    ON yp_topic_daily(source_id, date);

-- 优品题材：题材下的个股
CREATE TABLE IF NOT EXISTS yp_topic_stocks (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    topic_id        INTEGER NOT NULL,       -- 引用 yp_topic_daily.id
    date            TEXT NOT NULL,
    stock_code      TEXT NOT NULL,
    stock_name      TEXT NOT NULL,
    market          INTEGER,
    reason          TEXT,                   -- 上榜理由
    rank            INTEGER,                -- 序号/排名
    raw_json        TEXT,
    FOREIGN KEY (topic_id) REFERENCES yp_topic_daily(id)
);
CREATE INDEX IF NOT EXISTS idx_yp_topic_stocks_topic
    ON yp_topic_stocks(topic_id);
CREATE INDEX IF NOT EXISTS idx_yp_topic_stocks_date
    ON yp_topic_stocks(date);
CREATE INDEX IF NOT EXISTS idx_yp_topic_stocks_code
    ON yp_topic_stocks(stock_code, date);

-- 选股通全（选股宝池子）：按日按池的个股列表
CREATE TABLE IF NOT EXISTS xuangubao_pool (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    date            TEXT NOT NULL,
    pool_name       TEXT NOT NULL,
    symbol          TEXT NOT NULL,
    stock_chi_name  TEXT NOT NULL,
    price           REAL,
    change_percent  REAL,
    limit_up_days   INTEGER,
    break_limit_up_times INTEGER,
    first_limit_up  INTEGER,
    last_limit_up   INTEGER,
    surge_reason    TEXT,
    rank            INTEGER NOT NULL,
    raw_json        TEXT,
    created_at      TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_xuangubao_pool_date_pool ON xuangubao_pool(date, pool_name);
CREATE INDEX IF NOT EXISTS idx_xuangubao_pool_date_symbol ON xuangubao_pool(date, symbol);
CREATE INDEX IF NOT EXISTS idx_xuangubao_pool_symbol_date ON xuangubao_pool(symbol, date);

-- 机构买卖（东财）：按交易日的机构买卖明细
CREATE TABLE IF NOT EXISTS eastmoney_org_trade (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    date            TEXT NOT NULL,          -- 交易日期 YYYY-MM-DD
    secucode        TEXT NOT NULL,          -- 如 002281.SZ
    security_code   TEXT NOT NULL,          -- 6 位代码
    security_name_abbr TEXT NOT NULL,       -- 股票简称
    close_price     REAL,
    change_rate     REAL,
    buy_amt         REAL,
    sell_amt        REAL,
    net_buy_amt     REAL,
    explanation     TEXT,
    market          TEXT,
    buy_count       INTEGER,
    sell_count      INTEGER,
    rank            INTEGER,                -- 当日按净买入排序（从 0 起）
    raw_json        TEXT,
    created_at      TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_eastmoney_org_trade_date
    ON eastmoney_org_trade(date);
CREATE INDEX IF NOT EXISTS idx_eastmoney_org_trade_date_secucode
    ON eastmoney_org_trade(date, secucode);
CREATE INDEX IF NOT EXISTS idx_eastmoney_org_trade_secucode_date
    ON eastmoney_org_trade(secucode, date);

-- 情绪异动解读：按时间的异动+文字解读
CREATE TABLE IF NOT EXISTS emo_mover_interpret (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    ts              INTEGER NOT NULL,       -- 异动/解读时间戳（秒）
    date            TEXT NOT NULL,          -- YYYY-MM-DD
    symbol          TEXT,                   -- 股票代码，如 002281.SZ
    name            TEXT,                   -- 股票简称/板块名
    mover_type      TEXT,                   -- 异动类型：拉升/跳水/封板/炸板等
    title           TEXT,                   -- 标题（可选）
    content         TEXT,                   -- 解读正文
    tags_json       TEXT,                   -- 标签 JSON 数组
    source          TEXT,                   -- 来源平台
    raw_json        TEXT,                   -- 原始 JSON
    created_at      TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_emo_mover_date
    ON emo_mover_interpret(date);
CREATE INDEX IF NOT EXISTS idx_emo_mover_symbol_date
    ON emo_mover_interpret(symbol, date);
CREATE INDEX IF NOT EXISTS idx_emo_mover_ts
    ON emo_mover_interpret(ts);

-- 人气股（同花顺人气榜）：按日期+股票代码存储当日 TopN
CREATE TABLE IF NOT EXISTS sentiment_popular (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    date            TEXT NOT NULL,          -- 日期 YYYY-MM-DD
    symbol_code     TEXT NOT NULL,          -- 6 位代码，如 601868
    symbol_name     TEXT NOT NULL,          -- 股票简称
    circulation_value REAL,                 -- 流通市值（单位按上游接口）
    last_price      REAL,
    last_pct        REAL,                   -- 最新涨跌幅（百分比数值，如 10.14）
    rank            INTEGER,                -- 当日人气排名
    rank_diff       INTEGER,                -- 排名变化
    update_time     TEXT,                   -- 上游更新时间
    raw_json        TEXT,                   -- 原始 JSON
    created_at      TEXT NOT NULL,
    UNIQUE(date, symbol_code)
);
CREATE INDEX IF NOT EXISTS idx_sentiment_popular_date
    ON sentiment_popular(date);
CREATE INDEX IF NOT EXISTS idx_sentiment_popular_symbol_date
    ON sentiment_popular(symbol_code, date);

-- 全A股日线行情（原始K线数据）
CREATE TABLE IF NOT EXISTS daily_kline (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    trade_date          TEXT NOT NULL,
    ts_code             TEXT NOT NULL,
    code                TEXT NOT NULL,
    name                TEXT DEFAULT '',
    open                REAL,
    close               REAL,
    high                REAL,
    low                 REAL,
    pct_chg             REAL,
    vol                 REAL,
    amount              REAL,
    created_at          TEXT NOT NULL,
    UNIQUE(trade_date, ts_code)
);
CREATE INDEX IF NOT EXISTS idx_daily_kline_date ON daily_kline(trade_date);
CREATE INDEX IF NOT EXISTS idx_daily_kline_code ON daily_kline(ts_code, trade_date);

-- 红K线/涨跌幅统计（全A股）
CREATE TABLE IF NOT EXISTS kline_stats (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    date                TEXT NOT NULL,
    ts_code             TEXT NOT NULL,
    code                TEXT NOT NULL,
    name                TEXT DEFAULT '',
    latest_close        REAL,
    latest_pct_chg      REAL,
    consecutive_red_days INTEGER DEFAULT 0,
    red_days_in_period  INTEGER DEFAULT 0,
    period_days         INTEGER DEFAULT 30,
    period_change_pct   REAL DEFAULT 0,
    volume              REAL,
    volume_ma5          REAL,
    volume_ratio        REAL,
    natural_red_days    INTEGER DEFAULT 0,
    limit_up_days       INTEGER DEFAULT 0,
    pseudo_red_days     INTEGER DEFAULT 0,
    weighted_red_score  REAL DEFAULT 0,
    created_at          TEXT NOT NULL,
    UNIQUE(date, ts_code)
);
CREATE INDEX IF NOT EXISTS idx_kline_stats_date ON kline_stats(date);
CREATE INDEX IF NOT EXISTS idx_kline_stats_code ON kline_stats(code, date);
CREATE INDEX IF NOT EXISTS idx_kline_stats_consecutive ON kline_stats(date, consecutive_red_days);
CREATE INDEX IF NOT EXISTS idx_kline_stats_natural ON kline_stats(date, natural_red_days);

-- 港股红K线/涨跌幅统计
CREATE TABLE IF NOT EXISTS hk_kline_stats (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    date                TEXT NOT NULL,
    ts_code             TEXT NOT NULL,
    code                TEXT NOT NULL,
    name                TEXT DEFAULT '',
    latest_close        REAL,
    latest_pct_chg      REAL,
    consecutive_red_days INTEGER DEFAULT 0,
    red_days_in_period  INTEGER DEFAULT 0,
    period_days         INTEGER DEFAULT 30,
    period_change_pct   REAL DEFAULT 0,
    created_at          TEXT NOT NULL,
    UNIQUE(date, ts_code)
);

-- 情绪分析缓存（五因子模型结果）
CREATE TABLE IF NOT EXISTS sentiment_cache (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    date             TEXT NOT NULL,
    time             TEXT NOT NULL,
    composite_score  REAL,
    level            TEXT,
    action           TEXT,
    direction        TEXT,
    factors_json     TEXT,
    advice_json      TEXT,
    distribution_json TEXT,
    keywords_json    TEXT,
    market_summary_json TEXT,
    dynamic_tips_json TEXT,
    report_filename  TEXT,
    is_mock          INTEGER DEFAULT 0,
    post_count       INTEGER DEFAULT 0,
    flash_count      INTEGER DEFAULT 0,
    elapsed_seconds  REAL,
    created_at       TEXT DEFAULT CURRENT_TIMESTAMP,
    UNIQUE(date, time)
);
CREATE INDEX IF NOT EXISTS idx_sentiment_cache_date
    ON sentiment_cache(date);

-- 模拟交易：A股交易日历
CREATE TABLE IF NOT EXISTS market_calendar (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    market          TEXT NOT NULL,
    trade_date      TEXT NOT NULL,
    is_trade_day    INTEGER NOT NULL,
    holiday_name    TEXT,
    remark          TEXT,
    created_at      TEXT NOT NULL,
    updated_at      TEXT NOT NULL,
    UNIQUE(market, trade_date)
);
CREATE INDEX IF NOT EXISTS idx_market_calendar_market_date
    ON market_calendar(market, trade_date);

-- 模拟交易：策略运行批次
CREATE TABLE IF NOT EXISTS paper_strategy_runs (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    strategy_name   TEXT NOT NULL,
    strategy_version TEXT NOT NULL,
    run_time        TEXT NOT NULL,
    trade_date      TEXT NOT NULL,
    is_trade_day    INTEGER NOT NULL DEFAULT 1,
    status          TEXT NOT NULL DEFAULT 'success',
    core_count      INTEGER NOT NULL DEFAULT 0,
    watch_count     INTEGER NOT NULL DEFAULT 0,
    skipped_count   INTEGER NOT NULL DEFAULT 0,
    report_path     TEXT,
    raw_result_json TEXT,
    remark          TEXT,
    created_at      TEXT NOT NULL,
    updated_at      TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_paper_strategy_runs_name_date
    ON paper_strategy_runs(strategy_name, trade_date);

-- 模拟交易：持仓主表
CREATE TABLE IF NOT EXISTS paper_positions (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    strategy_run_id     INTEGER,
    strategy_name       TEXT NOT NULL,
    strategy_version    TEXT NOT NULL,
    pool_type           TEXT NOT NULL,
    symbol              TEXT NOT NULL,
    stock_name          TEXT,
    buy_signal_time     TEXT NOT NULL,
    buy_time            TEXT NOT NULL,
    buy_price           REAL NOT NULL,
    quantity            INTEGER NOT NULL,
    planned_sell_date   TEXT NOT NULL,
    sell_signal_time    TEXT,
    sell_time           TEXT,
    sell_price          REAL,
    sell_amount         REAL,
    holding_days        INTEGER,
    latest_price        REAL,
    latest_return_rate  REAL,
    max_return_rate     REAL,
    min_return_rate     REAL,
    signal_count        INTEGER NOT NULL DEFAULT 1,
    last_signal_time    TEXT NOT NULL,
    benchmark_code      TEXT,
    benchmark_buy_value REAL,
    benchmark_sell_value REAL,
    benchmark_return_rate REAL,
    excess_return_rate  REAL,
    status              TEXT NOT NULL DEFAULT 'open',
    close_reason        TEXT,
    price_source        TEXT,
    remark              TEXT,
    created_at          TEXT NOT NULL,
    updated_at          TEXT NOT NULL,
    FOREIGN KEY (strategy_run_id) REFERENCES paper_strategy_runs(id)
);
CREATE INDEX IF NOT EXISTS idx_paper_positions_status_date
    ON paper_positions(status, planned_sell_date, buy_time);
CREATE INDEX IF NOT EXISTS idx_paper_positions_symbol_status
    ON paper_positions(symbol, status, buy_time);
CREATE UNIQUE INDEX IF NOT EXISTS uq_paper_positions_open_symbol
    ON paper_positions(symbol)
    WHERE status IN ('open', 'pending_sell');

-- 模拟交易：成交流水
CREATE TABLE IF NOT EXISTS paper_trades (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    position_id     INTEGER NOT NULL,
    side            TEXT NOT NULL,
    symbol          TEXT NOT NULL,
    stock_name      TEXT,
    trade_time      TEXT NOT NULL,
    price           REAL NOT NULL,
    quantity        INTEGER NOT NULL,
    amount          REAL NOT NULL,
    price_source    TEXT,
    remark          TEXT,
    created_at      TEXT NOT NULL,
    FOREIGN KEY (position_id) REFERENCES paper_positions(id)
);
CREATE INDEX IF NOT EXISTS idx_paper_trades_position_id
    ON paper_trades(position_id, trade_time);

-- 模拟交易：持仓快照
CREATE TABLE IF NOT EXISTS paper_position_snapshots (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    position_id     INTEGER NOT NULL,
    snapshot_time   TEXT NOT NULL,
    price           REAL NOT NULL,
    return_rate     REAL,
    holding_days    INTEGER,
    created_at      TEXT NOT NULL,
    FOREIGN KEY (position_id) REFERENCES paper_positions(id)
);
CREATE INDEX IF NOT EXISTS idx_paper_position_snapshots_position_time
    ON paper_position_snapshots(position_id, snapshot_time);

-- 模拟交易：信号命中记录
CREATE TABLE IF NOT EXISTS paper_position_signals (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    strategy_run_id INTEGER,
    position_id     INTEGER,
    symbol          TEXT NOT NULL,
    stock_name      TEXT,
    pool_type       TEXT NOT NULL,
    signal_time     TEXT NOT NULL,
    action          TEXT NOT NULL,
    signal_score    REAL,
    raw_signal_json TEXT,
    remark          TEXT,
    created_at      TEXT NOT NULL,
    FOREIGN KEY (strategy_run_id) REFERENCES paper_strategy_runs(id),
    FOREIGN KEY (position_id) REFERENCES paper_positions(id)
);
CREATE INDEX IF NOT EXISTS idx_paper_position_signals_symbol_time
    ON paper_position_signals(symbol, signal_time);
"""


def get_connection(db_path: str | None = None, **kwargs):
    """获取数据库连接（MySQL 或 SQLite，由 db_config 决定）。"""
    from core.db_connection import get_connection as _get_conn
    return _get_conn(db_path=db_path, **kwargs)


def _dual(name: str, fn_name: str, *args: Any, db_path: Optional[str] = None) -> None:
    """老表已提交后追加新库双写；失败只记日志。"""
    try:
        from core import dual_write as dw
        fn = getattr(dw, fn_name)
        dw.maybe(name, fn, *args, db_path=db_path)
    except Exception as e:
        print(f"[dual_write] {name} failed (old table already written): {e}")


def _try_new(db_path: Optional[str], fn, *args, **kwargs):
    """新表优先读取；资源耗尽向上抛，其他失败或空值才回退老表。"""
    try:
        from core.new_read import try_new
        return try_new(db_path, fn, *args, **kwargs)
    except Exception as exc:
        from core.db_connection import DatabaseUnavailableError

        if isinstance(exc, DatabaseUnavailableError):
            raise
        return None


def _start_news_flash_deadline(db_path: str | None) -> float | None:
    if db_path is not None:
        return None
    from core.new_read import NEWS_FLASH_QUERY_TIMEOUT_SECONDS

    return time.monotonic() + NEWS_FLASH_QUERY_TIMEOUT_SECONDS


def _news_flash_connection(db_path: str | None, deadline: float | None):
    """旧表回退复用同一 deadline，且 API checkout 最多等待 2 秒。"""
    from core.db_config import is_mysql
    from core.db_connection import DatabaseDeadlineExceeded
    from core.new_read import API_DB_CHECKOUT_TIMEOUT_SECONDS

    if db_path is not None or not is_mysql():
        return get_connection(db_path)
    remaining = (deadline or time.monotonic()) - time.monotonic()
    if remaining < 3:
        raise DatabaseDeadlineExceeded("news/ths_flash query deadline exceeded")
    phase_timeout = max(1, min(2, int(remaining / 3)))
    read_timeout = max(1, min(5, int(remaining - 2 * phase_timeout)))
    return get_connection(
        db_path,
        checkout_timeout=min(API_DB_CHECKOUT_TIMEOUT_SECONDS, float(phase_timeout)),
        connect_timeout=phase_timeout,
        read_timeout=read_timeout,
    )


def _news_select_hint(deadline: float | None) -> str:
    from core.db_config import is_mysql
    from core.db_connection import DatabaseDeadlineExceeded

    if deadline is None or not is_mysql():
        return ""
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise DatabaseDeadlineExceeded("news/ths_flash query deadline exceeded")
    max_execution_ms = max(100, min(5000, int(remaining * 1000)))
    return f"/*+ MAX_EXECUTION_TIME({max_execution_ms}) */ "


def _take_new_unless_cliff(new_hit, old, *, ratio: float = 0.4):
    """新表有数据但覆盖断崖时仍回退老表（异动解读历史未齐）。"""
    if new_hit is None:
        return old
    if isinstance(new_hit, list) and isinstance(old, list) and old:
        if len(new_hit) < max(1, int(len(old) * ratio)):
            return old
    return new_hit


_INIT_DB_READY: set[str] = set()
_KLINE_STATS_SCHEMA_READY: set[str] = set()
_YP_TOPIC_SCHEMA_READY: set[str] = set()


def _db_guard_key(db_path: Optional[str] = None) -> str:
    return os.path.abspath(db_path) if db_path else "__default__"


def _conn_guard_key(conn: Any, label: str) -> str:
    if type(conn).__name__ == "_MySQLConnectionWrapper":
        return f"{label}:mysql"
    inner = getattr(conn, "_conn", None)
    if inner is not None and inner.__class__.__module__ == "sqlite3":
        try:
            row = inner.execute("PRAGMA database_list").fetchone()
            db_path = row[2] if row and len(row) > 2 else ""
        except Exception:
            db_path = ""
        return f"{label}:sqlite:{db_path or id(inner)}"
    return f"{label}:{id(conn)}"


def _ensure_kline_stats_tables(conn) -> None:
    """补齐已有 kline_stats 表的增量列；新库由 SCHEMA_SQL 直接创建。"""
    key = _conn_guard_key(conn, "kline_stats_schema")
    if key in _KLINE_STATS_SCHEMA_READY:
        return
    for col, decl in (
        ("volume", "REAL"),
        ("volume_ma5", "REAL"),
        ("volume_ratio", "REAL"),
        ("natural_red_days", "INTEGER DEFAULT 0"),
        ("limit_up_days", "INTEGER DEFAULT 0"),
        ("pseudo_red_days", "INTEGER DEFAULT 0"),
        ("weighted_red_score", "REAL DEFAULT 0"),
    ):
        try:
            conn.execute(f"ALTER TABLE kline_stats ADD COLUMN {col} {decl}")
        except Exception:
            pass
    for sql in (
        "CREATE INDEX idx_hk_kline_stats_date ON hk_kline_stats(date)",
        "CREATE INDEX idx_hk_kline_stats_code ON hk_kline_stats(code)",
        "CREATE INDEX idx_hk_kline_stats_consecutive ON hk_kline_stats(date, consecutive_red_days)",
        "CREATE INDEX idx_kline_stats_change ON kline_stats(date, period_change_pct)",
        "CREATE INDEX idx_kline_stats_red_days ON kline_stats(date, red_days_in_period)",
        "CREATE INDEX idx_sentiment_cache_latest ON sentiment_cache(date, time)",
        "CREATE INDEX idx_yp_topic_daily_score ON yp_topic_daily(source_id, date, score)",
    ):
        try:
            conn.execute(sql)
        except Exception:
            pass
    conn.commit()
    _KLINE_STATS_SCHEMA_READY.add(key)


def init_db(db_path: Optional[str] = None) -> None:
    """创建表、索引和数据目录。"""
    key = _db_guard_key(db_path)
    if key in _INIT_DB_READY:
        return
    # 确保数据子目录存在（爬虫 JSON 存储）
    root = _project_root()
    for sub in ["data", "data/ths_flash", "data/emo_mover_interpret",
                 "data/eastmoney_org_trade", "data/xuangubao_pool", "logs"]:
        os.makedirs(os.path.join(root, sub), exist_ok=True)
    conn = get_connection(db_path)
    try:
        from core.db_connection import execute_schema
        execute_schema(conn, SCHEMA_SQL)
        _ensure_kline_stats_tables(conn)
        conn.commit()
        _INIT_DB_READY.add(key)
    finally:
        conn.close()


def _item_to_row(item: dict, date_str: str) -> tuple:
    """将 API 返回的单条 item 转为表的一行（含 date）。"""
    created_at = datetime.now(BEIJING_TZ).strftime("%Y-%m-%dT%H:%M:%S+08:00")
    return (
        item.get("id"),
        item.get("seq"),
        item.get("title") or "",
        item.get("summary") or "",
        item.get("createTime"),
        item.get("updateTime"),
        item.get("url"),
        item.get("appUrl"),
        item.get("shareUrl"),
        item.get("type"),
        item.get("picUrl"),
        item.get("source"),
        item.get("readAmount"),
        item.get("shareAmount"),
        json.dumps(item.get("stocks") or [], ensure_ascii=False),
        json.dumps(item.get("fields") or [], ensure_ascii=False),
        json.dumps(item.get("tags") or [], ensure_ascii=False),
        date_str,
        created_at,
    )


def upsert_items(items: list[dict], date_str: str, db_path: Optional[str] = None) -> int:
    """
    将一批快讯写入/更新到 ths_flash 表（按 id 覆盖）。
    items 为 API 格式，含 createTime、title 等；date_str 为 YYYY-MM-DD。
    返回写入行数。
    """
    if not items:
        return 0
    n = 0
    ok = True
    if FIN_DATA_LEGACY_WRITE or db_path is not None:
        conn = get_connection(db_path)
        ok = False
        try:
            cur = conn.cursor()
            sql = """
            INSERT OR REPLACE INTO ths_flash (
                id, seq, title, summary, create_time, update_time,
                url, app_url, share_url, type, pic_url, source,
                read_amount, share_amount, stocks_json, fields_json, tags_json,
                date, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """
            rows = [_item_to_row(it, date_str) for it in items]
            cur.executemany(sql, rows)
            conn.commit()
            n = cur.rowcount
            ok = True
        finally:
            conn.close()
    if ok:
        _dual("news_flash", "write_news_flash", items, db_path=db_path)
    return n


def _row_to_item(row: sqlite3.Row) -> dict:
    """将数据库一行转为类 API 的 dict（便于与现有 JSON 结构一致）。"""
    d = dict(row)
    for key in ("stocks_json", "fields_json", "tags_json"):
        if key in d and d[key] is not None:
            new_key = key.replace("_json", "")
            d[new_key] = json.loads(d[key])
            del d[key]
    # 兼容前端/API 习惯：createTime / updateTime
    if "create_time" in d:
        d["createTime"] = d["create_time"]
    if "update_time" in d:
        d["updateTime"] = d["update_time"]
    return d


def list_by_date(date_str: str, db_path: Optional[str] = None) -> list[dict]:
    """按日期查询当日全部快讯，按 create_time 升序。

    SECURITY/DoS: hard-capped at MAX_FLASH_PER_DAY rows. Production日 ~1k 条，
    5x 冗余足够；防止表损坏 / 测试数据灌入造成单请求拉百万行。"""
    deadline = _start_news_flash_deadline(db_path)
    from core.new_read import list_news_flash_by_date as _nr
    hit = _try_new(db_path, _nr, date_str, deadline=deadline)
    if hit is not None:
        return hit
    conn = _news_flash_connection(db_path, deadline)
    try:
        cur = conn.execute(
            f"SELECT {_news_select_hint(deadline)}* FROM ths_flash "
            "WHERE date = ? ORDER BY create_time ASC LIMIT ?",
            (date_str, MAX_FLASH_PER_DAY),
        )
        return [_row_to_item(r) for r in cur.fetchall()]
    finally:
        conn.close()


def list_by_date_range(
    start_date: str, end_date: str, db_path: Optional[str] = None
) -> list[dict]:
    """按日期范围查询快讯，按 create_time 升序。

    SECURITY/DoS: 窗口超过 MAX_FLASH_RANGE_DAYS 直接 ValueError；总 LIMIT
    封顶 MAX_FLASH_RANGE_ROWS 防止单点表数据异常时把整个进程内存拉爆。
    超限时 caller 需要切片成多个窗口分批查。"""
    _check_date_window(start_date, end_date)
    deadline = _start_news_flash_deadline(db_path)
    from core.new_read import list_news_flash_by_range as _nr
    hit = _try_new(db_path, _nr, start_date, end_date, deadline=deadline)
    if hit is not None:
        return hit
    conn = _news_flash_connection(db_path, deadline)
    try:
        cur = conn.execute(
            f"SELECT {_news_select_hint(deadline)}* FROM ths_flash "
            "WHERE date >= ? AND date <= ? ORDER BY create_time ASC LIMIT ?",
            (start_date, end_date, MAX_FLASH_RANGE_ROWS),
        )
        return [_row_to_item(r) for r in cur.fetchall()]
    finally:
        conn.close()


def _premarket_end_ts(date_str: str) -> int:
    """当日 9:30 北京时间对应的 Unix 时间戳（秒）。用 timegm(UTC) 计算，与本地时区无关。"""
    # 当日 09:30 北京时间 = 当日 01:30 UTC
    y, m, d = (int(x) for x in date_str.split("-"))
    dt = datetime(y, m, d, 1, 30, 0)
    tt = dt.timetuple()  # 视为本地时间再转；改用 timegm 需 UTC 的 struct_time
    from time import struct_time
    utc_tt = struct_time((y, m, d, 1, 30, 0, tt.tm_wday, tt.tm_yday, 0))
    return timegm(utc_tt)


def list_premarket(date_str: str, db_path: Optional[str] = None) -> list[dict]:
    """当日盘前快讯（当日 0 点至 9:30 之间），按 create_time 升序。

    SECURITY/DoS: hard-capped at MAX_FLASH_PER_DAY (盘前一段子集，肯定够)."""
    # 兼容 YYYYMMDD（health probe / 部分前端传 8 位数字），统一归一为 YYYY-MM-DD
    date_str = _yyyymmdd_to_date_str(date_str) or date_str
    deadline = _start_news_flash_deadline(db_path)
    from core.new_read import list_news_flash_premarket as _nr
    hit = _try_new(db_path, _nr, date_str, deadline=deadline)
    if hit is not None:
        return hit
    end_ts = _premarket_end_ts(date_str)
    conn = _news_flash_connection(db_path, deadline)
    try:
        cur = conn.execute(
            f"SELECT {_news_select_hint(deadline)}* FROM ths_flash "
            "WHERE date = ? AND create_time < ? ORDER BY create_time ASC LIMIT ?",
            (date_str, end_ts, MAX_FLASH_PER_DAY),
        )
        return [_row_to_item(r) for r in cur.fetchall()]
    finally:
        conn.close()


def search(keyword: str, limit: int = 100, db_path: Optional[str] = None) -> list[dict]:
    """标题或摘要包含 keyword 的快讯，按 create_time 降序，最多 limit 条。

    SECURITY/DoS: limit hard-capped at MAX_SEARCH_LIMIT 即便 caller 传更大。"""
    safe_limit = max(1, min(int(limit), MAX_SEARCH_LIMIT))
    deadline = _start_news_flash_deadline(db_path)
    from core.new_read import search_news_flash as _nr
    hit = _try_new(db_path, _nr, keyword, safe_limit, deadline=deadline)
    if hit is not None:
        return hit
    conn = _news_flash_connection(db_path, deadline)
    try:
        pattern = f"%{keyword}%"
        cur = conn.execute(
            f"""SELECT {_news_select_hint(deadline)}* FROM ths_flash
               WHERE title LIKE ? OR summary LIKE ?
               ORDER BY create_time DESC LIMIT ?""",
            (pattern, pattern, safe_limit),
        )
        return [_row_to_item(r) for r in cur.fetchall()]
    finally:
        conn.close()


def get_latest(limit: int = 20, db_path: Optional[str] = None) -> list[dict]:
    """最新 N 条快讯，按 create_time 降序。"""
    limit = max(1, min(limit, MAX_SEARCH_LIMIT))
    deadline = _start_news_flash_deadline(db_path)
    from core.new_read import get_news_flash_latest as _nr
    hit = _try_new(db_path, _nr, limit, deadline=deadline)
    if hit is not None:
        return hit
    conn = _news_flash_connection(db_path, deadline)
    try:
        cur = conn.execute(
            f"SELECT {_news_select_hint(deadline)}* FROM ths_flash "
            "ORDER BY create_time DESC LIMIT ?",
            (limit,),
        )
        return [_row_to_item(r) for r in cur.fetchall()]
    finally:
        conn.close()


def get_by_id(flash_id: int, db_path: Optional[str] = None) -> Optional[dict]:
    """按 id 查询单条快讯。"""
    deadline = _start_news_flash_deadline(db_path)
    from core.new_read import get_news_flash_by_id as _nr
    hit = _try_new(db_path, _nr, flash_id, deadline=deadline)
    if hit is not None:
        return hit
    conn = _news_flash_connection(db_path, deadline)
    try:
        cur = conn.execute(
            f"SELECT {_news_select_hint(deadline)}* FROM ths_flash WHERE id = ?",
            (flash_id,),
        )
        row = cur.fetchone()
        return _row_to_item(row) if row else None
    finally:
        conn.close()


def count_by_date(date_str: str, db_path: Optional[str] = None) -> int:
    """某日快讯条数。"""
    deadline = _start_news_flash_deadline(db_path)
    from core.new_read import count_news_flash_by_date as _nr
    hit = _try_new(db_path, _nr, date_str, deadline=deadline)
    if hit is not None:
        return hit
    conn = _news_flash_connection(db_path, deadline)
    try:
        cur = conn.execute(
            f"SELECT {_news_select_hint(deadline)}COUNT(*) FROM ths_flash WHERE date = ?",
            (date_str,),
        )
        return cur.fetchone()[0]
    finally:
        conn.close()


def list_dates(db_path: Optional[str] = None) -> list[str]:
    """已有数据的日期列表，降序。"""
    deadline = _start_news_flash_deadline(db_path)
    from core.new_read import list_news_flash_dates as _nr
    hit = _try_new(db_path, _nr, deadline=deadline)
    if hit is not None:
        return hit
    conn = _news_flash_connection(db_path, deadline)
    try:
        cur = conn.execute(
            f"SELECT {_news_select_hint(deadline)}DISTINCT date "
            "FROM ths_flash ORDER BY date DESC"
        )
        return [r[0] for r in cur.fetchall()]
    finally:
        conn.close()


# ---------- 优品题材（yp_topic）相关 ----------

def _ensure_yp_topic_tables(conn: sqlite3.Connection) -> None:
    """保证优品题材相关表已创建。"""
    key = _conn_guard_key(conn, "yp_topic_schema")
    if key in _YP_TOPIC_SCHEMA_READY:
        return
    from core.db_connection import execute_schema
    execute_schema(
        conn,
        """
        CREATE TABLE IF NOT EXISTS yp_topic_daily (
            id              INTEGER PRIMARY KEY AUTOINCREMENT,
            source_id       TEXT NOT NULL,
            date            TEXT NOT NULL,   -- 业务查询日期（爬虫请求日，用于按日查询）
            crawl_date      TEXT,            -- 抓取日期（脚本入参）
            theme_date      TEXT,            -- 题材日期（来自接口 effectiveTime，原始数据）
            plate_code      TEXT NOT NULL,
            plate_name      TEXT NOT NULL,
            parent_name     TEXT,
            drive_logic     TEXT,
            level           INTEGER,
            cons_total      INTEGER,
            market          INTEGER,
            score           REAL,
            factors_json    TEXT,
            tags_json       TEXT,
            ranked_at       TEXT,
            create_time_ts  INTEGER,
            update_time_ts  INTEGER,
            raw_json        TEXT,
            created_at      TEXT NOT NULL
        );
        CREATE UNIQUE INDEX IF NOT EXISTS idx_yp_topic_daily_key
            ON yp_topic_daily(source_id, date, plate_code);
        CREATE INDEX IF NOT EXISTS idx_yp_topic_daily_date
            ON yp_topic_daily(source_id, date);

        CREATE TABLE IF NOT EXISTS yp_topic_stocks (
            id              INTEGER PRIMARY KEY AUTOINCREMENT,
            topic_id        INTEGER NOT NULL,
            date            TEXT NOT NULL,
            stock_code      TEXT NOT NULL,
            stock_name      TEXT NOT NULL,
            market          INTEGER,
            reason          TEXT,
            rank            INTEGER,
            raw_json        TEXT,
            FOREIGN KEY (topic_id) REFERENCES yp_topic_daily(id)
        );
        CREATE INDEX IF NOT EXISTS idx_yp_topic_stocks_topic
            ON yp_topic_stocks(topic_id);
        CREATE INDEX IF NOT EXISTS idx_yp_topic_stocks_date
            ON yp_topic_stocks(date);
        CREATE INDEX IF NOT EXISTS idx_yp_topic_stocks_code
            ON yp_topic_stocks(stock_code, date);
        """
    )
    # 为已有表补充后续新增列（若不存在）
    for col, decl in (
        ("crawl_date", "TEXT"),
        ("theme_date", "TEXT"),
        ("score", "REAL"),
        ("factors_json", "TEXT"),
        ("tags_json", "TEXT"),
        ("ranked_at", "TEXT"),
    ):
        try:
            conn.execute(f"ALTER TABLE yp_topic_daily ADD COLUMN {col} {decl}")
            conn.commit()
        except Exception:
            pass
    _YP_TOPIC_SCHEMA_READY.add(key)


def upsert_yp_topic_daily(
    items: list[dict], date_str: str, source_id: str = "yp_topic", db_path: Optional[str] = None
) -> list[int]:
    """
    将优品题材列表写入 yp_topic_daily，按 (source_id, date, plate_code) 去重。
    返回对应 topic_id 列表，顺序与 items 一致（不存在的项返回 0）。
    """
    if not items:
        return []
    topic_ids: list[int] = [0] * len(items)
    ok = True
    if FIN_DATA_LEGACY_WRITE or db_path is not None:
        conn = get_connection(db_path)
        topic_ids = []
        ok = False
        try:
            _ensure_yp_topic_tables(conn)
            cur = conn.cursor()
            created_at = datetime.now(BEIJING_TZ).strftime("%Y-%m-%dT%H:%M:%S+08:00")
            for it in items:
                plate_code = str(it.get("sPlateCode", "") or "")
                plate_name = it.get("sPlateName") or ""
                if not plate_code or not plate_name:
                    topic_ids.append(0)
                    continue
                # date：业务查询日期，用爬虫请求的 date_str，便于 Web 按“选择日期”查询。
                # theme_date：题材日期，存接口 effectiveTime（YYYY-MM-DD），保留原始数据。
                row_date = date_str
                eff = it.get("effectiveTime")
                theme_date = _yyyymmdd_to_date_str(eff) if eff else None
                parent_name = it.get("parentName") or ""
                drive_logic = it.get("driveLogic") or ""
                level = it.get("iLevel")
                cons_total = it.get("iConsTotal")
                market = it.get("market")
                create_ts = it.get("createTime")
                update_ts = it.get("updateTime")
                raw_json = json.dumps(it, ensure_ascii=False)
                cur.execute(
                    """
                    INSERT INTO yp_topic_daily (
                        source_id, date, crawl_date, theme_date, plate_code, plate_name, parent_name,
                        drive_logic, level, cons_total, market,
                        create_time_ts, update_time_ts, raw_json, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(source_id, date, plate_code) DO UPDATE SET
                        plate_name=excluded.plate_name,
                        parent_name=excluded.parent_name,
                        drive_logic=excluded.drive_logic,
                        level=excluded.level,
                        cons_total=excluded.cons_total,
                        market=excluded.market,
                        theme_date=excluded.theme_date,
                        create_time_ts=excluded.create_time_ts,
                        update_time_ts=excluded.update_time_ts,
                        raw_json=excluded.raw_json,
                        created_at=excluded.created_at
                    """,
                    (
                        source_id,
                        row_date,
                        date_str,
                        theme_date,
                        plate_code,
                        plate_name,
                        parent_name,
                        drive_logic,
                        level,
                        cons_total,
                        market,
                        create_ts,
                        update_ts,
                        raw_json,
                        created_at,
                    ),
                )
                conn.commit()
                cur.execute(
                    "SELECT id FROM yp_topic_daily WHERE source_id=? AND date=? AND plate_code=?",
                    (source_id, row_date, plate_code),
                )
                row = cur.fetchone()
                topic_ids.append(int(row[0]) if row else 0)
            ok = True
        finally:
            conn.close()
    if ok:
        _dual("concept_topic", "write_concept_topic", items, date_str, source_id, db_path=db_path)
        if not FIN_DATA_LEGACY_WRITE and db_path is None:
            # 停旧写模式：旧表 yp_topic_daily 不写，无法从旧表拿 id。
            # 从新表 flow.concept_topic 反查 id 返回，供 replace_yp_topic_stocks → write_topic_stocks 使用。
            try:
                conn2 = get_connection(db_path)
                try:
                    cur2 = conn2.cursor()
                    ids2: list[int] = []
                    for it in items:
                        pc = str(it.get("sPlateCode", "") or "")
                        pn = it.get("sPlateName") or ""
                        if not pc or not pn:
                            ids2.append(0)
                            continue
                        cur2.execute(
                            "SELECT id FROM `flow_concept_topic` WHERE source=? AND date=? AND plate_code=? LIMIT 1",
                            (source_id, date_str, pc),
                        )
                        r2 = cur2.fetchone()
                        ids2.append(int(r2[0]) if r2 else 0)
                    topic_ids = ids2
                finally:
                    conn2.close()
            except Exception as e:
                print(f"[yp_topic] 新表 id 反查失败，topic_stocks 将跳过: {e}")
    return topic_ids


def replace_yp_topic_stocks(
    topic_id: int,
    date_str: str,
    stocks: list[dict],
    db_path: Optional[str] = None,
) -> int:
    """
    替换某个 topic_id 在指定日期下的全部个股列表。
    返回写入条数。
    """
    if not topic_id:
        return 0
    n = 0
    ok = True
    if FIN_DATA_LEGACY_WRITE or db_path is not None:
        conn = get_connection(db_path)
        ok = False
        try:
            _ensure_yp_topic_tables(conn)
            cur = conn.cursor()
            cur.execute(
                "DELETE FROM yp_topic_stocks WHERE topic_id = ? AND date = ?",
                (topic_id, date_str),
            )
            rows = []
            for idx, it in enumerate(stocks):
                stock_code = str(it.get("code", "") or "")
                stock_name = it.get("name") or ""
                if not stock_code or not stock_name:
                    continue
                market = it.get("market")
                reason = ""
                m2 = it.get("m2") or {}
                if isinstance(m2, dict):
                    v49 = m2.get("49")
                    if isinstance(v49, (list, tuple)) and len(v49) >= 2:
                        reason = v49[1] or ""
                raw_json = json.dumps(it, ensure_ascii=False)
                rows.append(
                    (
                        topic_id,
                        date_str,
                        stock_code,
                        stock_name,
                        market,
                        reason,
                        idx + 1,
                        raw_json,
                    )
                )
            if not rows:
                conn.commit()
                ok = True
                n = 0
            else:
                # 与 xuangubao_pool 同款防御：抓取阶段几十秒会让 RDS 连接死掉，
                # executemany 前先 ping reconnect；同时分批 commit 防超时。
                try:
                    inner = getattr(conn, "_conn", None)
                    if inner is not None:
                        inner.ping(reconnect=True)
                except Exception:
                    pass
                _YPS_CHUNK = 200
                sql = """
                    INSERT INTO yp_topic_stocks (
                        topic_id, date, stock_code, stock_name,
                        market, reason, rank, raw_json
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """
                for i in range(0, len(rows), _YPS_CHUNK):
                    cur.executemany(sql, rows[i:i + _YPS_CHUNK])
                    conn.commit()
                n = len(rows)
                ok = True
        finally:
            conn.close()
    if ok:
        _dual("topic_stocks", "write_topic_stocks", topic_id, date_str, stocks, db_path=db_path)
    return n


def list_yp_topic_dates(
    source_id: str = "yp_topic", db_path: Optional[str] = None
) -> list[str]:
    """优品题材已有数据的日期列表，按日期降序。"""
    from core.new_read import list_concept_topic_dates as _nr
    hit = _try_new(db_path, _nr, source_id)
    if hit is not None:
        return hit
    conn = get_connection(db_path)
    try:
        _ensure_yp_topic_tables(conn)
        cur = conn.execute(
            "SELECT DISTINCT date FROM yp_topic_daily WHERE source_id=? ORDER BY date DESC",
            (source_id,),
        )
        return [r[0] for r in cur.fetchall()]
    finally:
        conn.close()


def _loads_json_or(value: Any, default: Any) -> Any:
    if value is None:
        return default
    if isinstance(value, (dict, list)):
        return value
    try:
        parsed = json.loads(str(value))
    except Exception:
        return default
    if isinstance(default, dict) and not isinstance(parsed, dict):
        return default
    if isinstance(default, list) and not isinstance(parsed, list):
        return default
    return parsed


def _apply_yp_topic_cached_score(topic: dict, row: Any) -> None:
    rowd = dict(row)
    score = rowd.get("score")
    if score is None:
        return
    try:
        topic["score"] = round(float(score), 6)
    except (TypeError, ValueError):
        return
    topic["factors"] = _loads_json_or(rowd.get("factors_json"), {})
    topic["tags"] = _loads_json_or(rowd.get("tags_json"), [])
    topic["decay_applied"] = []
    topic["score_multiplier"] = None
    topic["factor_sources"] = {
        "heat": "score_cache",
        "fund": "score_cache",
        "emotion": "score_cache",
        "persistence": "score_cache",
    }
    if rowd.get("ranked_at"):
        topic["ranked_at"] = rowd.get("ranked_at")


def list_yp_topic_by_date(
    date_str: str,
    source_id: str = "yp_topic",
    max_stocks_per_topic: int = 5,
    limit_topics: Optional[int] = None,
    allow_recompute: bool = False,
    ensure_schema: bool = True,
    db_path: Optional[str] = None,
) -> list[dict]:
    """
    按日期返回优品题材列表，每条题材附带最多 max_stocks_per_topic 条个股。

    默认只走持久化 score / cons_total 快速读，不在请求线程内触发
    topic_ranking.rank_topics()。离线爬虫可显式 allow_recompute=True 刷新 score。
    """
    if not allow_recompute:
        from core.new_read import list_concept_topic_by_date as _nr
        hit = _try_new(
            db_path,
            _nr,
            date_str,
            source_id,
            max_stocks_per_topic,
            limit_topics,
        )
        if hit is not None:
            return hit
    conn = get_connection(db_path)
    try:
        if ensure_schema:
            _ensure_yp_topic_tables(conn)
        order_sql = (
            "ORDER BY cons_total DESC, plate_name"
            if allow_recompute
            else "ORDER BY CASE WHEN score IS NULL THEN 1 ELSE 0 END, score DESC, cons_total DESC, plate_name"
        )
        limit_sql = ""
        params: list[Any] = [source_id, date_str]
        if limit_topics is not None:
            safe_limit = max(1, int(limit_topics))
            limit_sql = " LIMIT ?"
            params.append(safe_limit)
        cur = conn.execute(
            f"""
            SELECT id, plate_code, plate_name, parent_name, drive_logic,
                   level, cons_total, market, date, theme_date,
                   score, factors_json, tags_json, ranked_at
            FROM yp_topic_daily
            WHERE source_id=? AND date=?
            {order_sql}
            {limit_sql}
            """,
            params,
        )
        topics = []
        topic_ids: list[int] = []
        by_topic_id: dict[int, dict] = {}
        rows = cur.fetchall()
        for row in rows:
            topic_id = row["id"]
            t = {
                "id": topic_id,
                "source_id": source_id,
                "date": row["date"],
                "theme_date": row["theme_date"],
                "plate_code": row["plate_code"],
                "plate_name": row["plate_name"],
                "parent_name": row["parent_name"],
                "drive_logic": row["drive_logic"],
                "level": row["level"],
                "cons_total": row["cons_total"],
                "market": row["market"],
            }
            _apply_yp_topic_cached_score(t, row)
            t["stocks"] = []
            topics.append(t)
            topic_ids.append(int(topic_id))
            by_topic_id[int(topic_id)] = t

        if topic_ids and max_stocks_per_topic > 0:
            placeholders = ", ".join("?" for _ in topic_ids)
            cur2 = conn.execute(
                f"""
                SELECT topic_id, stock_code, stock_name, market, reason, rank
                FROM yp_topic_stocks
                WHERE date=? AND topic_id IN ({placeholders})
                ORDER BY topic_id ASC, rank ASC
                """,
                (date_str, *topic_ids),
            )
            stock_counts: dict[int, int] = {}
            for s in cur2.fetchall():
                topic_id = int(s["topic_id"])
                used = stock_counts.get(topic_id, 0)
                if used >= max_stocks_per_topic:
                    continue
                topic = by_topic_id.get(topic_id)
                if topic is None:
                    continue
                topic["stocks"].append(
                    {
                        "code": s["stock_code"],
                        "name": s["stock_name"],
                        "market": s["market"],
                        "reason": s["reason"],
                        "rank": s["rank"],
                    }
                )
                stock_counts[topic_id] = used + 1

        if allow_recompute:
            try:
                from services.topic_ranking import rank_topics
                return rank_topics(topics, date_str, db_path=db_path, source_id=source_id)
            except Exception:
                return topics

        for idx, topic in enumerate(topics):
            topic.setdefault("rank", idx + 1)
        return topics
    finally:
        conn.close()


def search_yp_topic(
    keyword: str,
    source_id: str = "yp_topic",
    limit_topics: int = 50,
    max_stocks_per_topic: int = 5,
    db_path: Optional[str] = None,
) -> list[dict]:
    """
    在题材名称、驱动逻辑和个股名称中搜索 keyword，返回题材列表。
    """
    from core.new_read import search_concept_topic as _nr
    hit = _try_new(db_path, _nr, keyword, source_id, limit_topics, max_stocks_per_topic)
    if hit is not None:
        return hit
    conn = get_connection(db_path)
    try:
        _ensure_yp_topic_tables(conn)
        kw = f"%{keyword}%"
        cur = conn.execute(
            """
            SELECT DISTINCT d.id, d.plate_code, d.plate_name, d.parent_name,
                            d.drive_logic, d.level, d.cons_total, d.market, d.date, d.theme_date
            FROM yp_topic_daily d
            LEFT JOIN yp_topic_stocks s
              ON d.id = s.topic_id
            WHERE d.source_id = ?
              AND (d.plate_name LIKE ? OR d.drive_logic LIKE ? OR s.stock_name LIKE ?)
            ORDER BY d.date DESC, d.cons_total DESC
            LIMIT ?
            """,
            (source_id, kw, kw, kw, limit_topics),
        )
        topics = []
        rows = cur.fetchall()
        for row in rows:
            topic_id = row["id"]
            t = {
                "id": topic_id,
                "source_id": source_id,
                "date": row["date"],
                "theme_date": row["theme_date"],
                "plate_code": row["plate_code"],
                "plate_name": row["plate_name"],
                "parent_name": row["parent_name"],
                "drive_logic": row["drive_logic"],
                "level": row["level"],
                "cons_total": row["cons_total"],
                "market": row["market"],
            }
            cur2 = conn.execute(
                """
                SELECT stock_code, stock_name, market, reason, rank
                FROM yp_topic_stocks
                WHERE topic_id=?
                ORDER BY rank ASC
                LIMIT ?
                """,
                (topic_id, max_stocks_per_topic),
            )
            stocks = []
            for s in cur2.fetchall():
                stocks.append(
                    {
                        "code": s["stock_code"],
                        "name": s["stock_name"],
                        "market": s["market"],
                        "reason": s["reason"],
                        "rank": s["rank"],
                    }
                )
            t["stocks"] = stocks
            topics.append(t)
        return topics
    finally:
        conn.close()


def get_yp_topic_detail(
    topic_id: int,
    db_path: Optional[str] = None,
) -> Optional[dict]:
    """
    按 topic_id 返回优品题材详情，附带该题材下全部个股。
    """
    if not topic_id:
        return None
    from core.new_read import get_concept_topic_detail as _nr
    hit = _try_new(db_path, _nr, topic_id)
    if hit is not None:
        return hit
    conn = get_connection(db_path)
    try:
        _ensure_yp_topic_tables(conn)
        cur = conn.execute(
            """
            SELECT id, source_id, date, theme_date, plate_code, plate_name, parent_name,
                   drive_logic, level, cons_total, market
            FROM yp_topic_daily
            WHERE id = ?
            """,
            (topic_id,),
        )
        row = cur.fetchone()
        if not row:
            return None
        topic = {
            "id": row["id"],
            "source_id": row["source_id"],
            "date": row["date"],
            "theme_date": row["theme_date"],
            "plate_code": row["plate_code"],
            "plate_name": row["plate_name"],
            "parent_name": row["parent_name"],
            "drive_logic": row["drive_logic"],
            "level": row["level"],
            "cons_total": row["cons_total"],
            "market": row["market"],
        }
        cur2 = conn.execute(
            """
            SELECT stock_code, stock_name, market, reason, rank
            FROM yp_topic_stocks
            WHERE topic_id=?
            ORDER BY rank ASC
            """,
            (topic_id,),
        )
        stocks = []
        for s in cur2.fetchall():
            stocks.append(
                {
                    "code": s["stock_code"],
                    "name": s["stock_name"],
                    "market": s["market"],
                    "reason": s["reason"],
                    "rank": s["rank"],
                }
            )
        topic["stocks"] = stocks
        return topic
    finally:
        conn.close()


def count_yp_topic_by_date(
    date_str: str,
    source_id: str = "yp_topic",
    db_path: Optional[str] = None,
) -> int:
    """某日优品题材条数。"""
    from core.new_read import count_concept_topic_by_date as _nr
    hit = _try_new(db_path, _nr, date_str, source_id)
    if hit is not None:
        return hit
    conn = get_connection(db_path)
    try:
        _ensure_yp_topic_tables(conn)
        cur = conn.execute(
            "SELECT COUNT(*) FROM yp_topic_daily WHERE source_id=? AND date=?",
            (source_id, date_str),
        )
        row = cur.fetchone()
        return int(row[0]) if row else 0
    finally:
        conn.close()


def get_yp_topic_latest(
    source_id: str = "yp_topic",
    limit: int = 20,
    db_path: Optional[str] = None,
) -> list[dict]:
    """最新交易日题材 TopN（只读，不重算）。"""
    from core.new_read import get_concept_topic_latest as _nr
    hit = _try_new(db_path, _nr, source_id, limit)
    if hit is not None:
        return hit
    dates = list_yp_topic_dates(source_id=source_id, db_path=db_path)
    if not dates:
        return []
    rows = list_yp_topic_by_date(
        dates[0],
        source_id=source_id,
        max_stocks_per_topic=0,
        limit_topics=limit,
        db_path=db_path,
    )
    for t in rows:
        t.pop("stocks", None)
    return rows


# ---------- 选股通全（选股宝池子） ----------

def _xuangubao_surge_reason_text(item: dict) -> str:
    """从接口单条 item 的 surge_reason 提取展示用文本。"""
    sr = item.get("surge_reason")
    if not sr or not isinstance(sr, dict):
        return ""
    parts = [sr.get("stock_reason") or ""]
    plates = sr.get("related_plates") or []
    if isinstance(plates, list) and plates:
        first = plates[0]
        if isinstance(first, dict) and first.get("plate_reason"):
            parts.append(first["plate_reason"])
    return " | ".join(p for p in parts if p).strip()


def upsert_xuangubao_pool_day(
    date_str: str,
    pools: dict[str, list[dict]],
    db_path: Optional[str] = None,
) -> int:
    """
    按日替换选股通全数据：先删除该 date 下所有行，再批量插入。
    pools 格式：{"limit_up": [item, ...], "limit_up_broken": [...], ...}
    返回写入总行数。
    """
    n = 0
    ok = True
    if FIN_DATA_LEGACY_WRITE or db_path is not None:
        init_db(db_path)
        conn = get_connection(db_path)
        ok = False
        try:
            conn.execute("DELETE FROM xuangubao_pool WHERE date = ?", (date_str,))
            created_at = datetime.now(BEIJING_TZ).strftime("%Y-%m-%dT%H:%M:%S+08:00")
            rows: list[tuple] = []
            for pool_name, items in pools.items():
                if not items:
                    continue
                for rank, it in enumerate(items):
                    symbol = (it.get("symbol") or "").strip()
                    name = (it.get("stock_chi_name") or "").strip()
                    if not symbol or not name:
                        continue
                    price = it.get("price")
                    change_percent = it.get("change_percent")
                    limit_up_days = it.get("limit_up_days")
                    break_limit_up_times = it.get("break_limit_up_times")
                    first_limit_up = it.get("first_limit_up")
                    last_limit_up = it.get("last_limit_up")
                    surge_reason = _xuangubao_surge_reason_text(it)
                    raw_json = json.dumps(it, ensure_ascii=False)
                    rows.append(
                        (
                            date_str,
                            pool_name,
                            symbol,
                            name,
                            price,
                            change_percent,
                            limit_up_days,
                            break_limit_up_times,
                            first_limit_up,
                            last_limit_up,
                            surge_reason,
                            rank,
                            raw_json,
                            created_at,
                        )
                    )
            if not rows:
                # 当日 0 条时插入一条占位行，使该日期出现在可选日期列表中，便于 Web 查询
                conn.execute(
                    """
                    INSERT INTO xuangubao_pool (
                        date, pool_name, symbol, stock_chi_name, price, change_percent,
                        limit_up_days, break_limit_up_times, first_limit_up, last_limit_up,
                        surge_reason, rank, raw_json, created_at
                    ) VALUES (?, '_empty', '', '(当日无数据)', NULL, NULL, NULL, NULL, NULL, NULL, NULL, 0, '{}', ?)
                    """,
                    (date_str, created_at),
                )
                conn.commit()
                n = 0
                ok = True
            else:
                # 分批 upsert：全市场涨停池单日可能 800+ 行，单 statement 太大易撞
                # MySQL write_timeout=30s（2026-06-06 task#3 25% 失败率已确认）
                # 200 行/批 + 每批前 ping 保活（前面构造 rows + 抓取耗时几十秒可能让连接被
                # RDS 断开，executemany 启动时 server has gone away），每批提交一次。
                _XGB_CHUNK = 200
                sql = """
                    INSERT INTO xuangubao_pool (
                        date, pool_name, symbol, stock_chi_name, price, change_percent,
                        limit_up_days, break_limit_up_times, first_limit_up, last_limit_up,
                        surge_reason, rank, raw_json, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """
                # 拿原始 pymysql 连接 ping reconnect（_MySQLConnectionWrapper._conn）
                try:
                    inner = getattr(conn, "_conn", None)
                    if inner is not None:
                        inner.ping(reconnect=True)
                except Exception:
                    # ping 失败 → fall through，下面的 executemany 自然报错
                    pass
                for i in range(0, len(rows), _XGB_CHUNK):
                    conn.executemany(sql, rows[i:i + _XGB_CHUNK])
                    conn.commit()
                n = len(rows)
                ok = True
        finally:
            conn.close()
    if ok:
        _dual("stock_pool", "write_stock_pool", date_str, pools, db_path=db_path)
    return n


def list_xuangubao_pool_dates(db_path: Optional[str] = None) -> list[str]:
    """选股通全已有数据的日期列表，按日期降序。"""
    from core.new_read import list_stock_pool_dates as _nr
    hit = _try_new(db_path, _nr)
    if hit is not None:
        return hit
    init_db(db_path)
    conn = get_connection(db_path)
    try:
        cur = conn.execute(
            "SELECT DISTINCT date FROM xuangubao_pool ORDER BY date DESC"
        )
        return [r[0] for r in cur.fetchall()]
    finally:
        conn.close()


def list_xuangubao_pool_by_date(
    date_str: str,
    pool_name: Optional[str] = None,
    db_path: Optional[str] = None,
) -> Any:
    """
    按日查询；若指定 pool_name 只返回该池列表，否则返回 { date, pools: { pool_name: [row...] } }。
    每行转为 dict，含 symbol, stock_chi_name, price, change_percent, limit_up_days, surge_reason 等。
    """
    from core.new_read import list_stock_pool_by_date as _nr
    hit = _try_new(db_path, _nr, date_str, pool_name)
    if hit is not None:
        return hit
    init_db(db_path)
    conn = get_connection(db_path)
    try:
        if pool_name:
            cur = conn.execute(
                """
                SELECT symbol, stock_chi_name, price, change_percent,
                       limit_up_days, break_limit_up_times, first_limit_up, last_limit_up,
                       surge_reason, rank
                FROM xuangubao_pool
                WHERE date = ? AND pool_name = ?
                ORDER BY rank ASC
                """,
                (date_str, pool_name),
            )
            return [dict(r) for r in cur.fetchall()]
        cur = conn.execute(
            "SELECT pool_name, symbol, stock_chi_name, price, change_percent, "
            "limit_up_days, break_limit_up_times, first_limit_up, last_limit_up, "
            "surge_reason, rank FROM xuangubao_pool WHERE date = ? ORDER BY pool_name, rank",
            (date_str,),
        )
        rows = cur.fetchall()
        pools: dict[str, list[dict]] = {}
        for r in rows:
            pn = r["pool_name"]
            if pn == "_empty":
                continue  # 占位行，不进入 pools
            if pn not in pools:
                pools[pn] = []
            pools[pn].append(dict(r))
        return {"date": date_str, "pools": pools}
    finally:
        conn.close()


def search_xuangubao_pool(
    keyword: str,
    limit: int = 100,
    db_path: Optional[str] = None,
) -> list[dict]:
    """按股票代码、股票名、上榜理由模糊匹配，返回带 date、pool_name 的列表。"""
    if not keyword or not keyword.strip():
        return []
    from core.new_read import search_stock_pool as _nr
    hit = _try_new(db_path, _nr, keyword, limit)
    if hit is not None:
        return hit
    init_db(db_path)
    conn = get_connection(db_path)
    try:
        kw = f"%{keyword.strip()}%"
        cur = conn.execute(
            """
            SELECT date, pool_name, symbol, stock_chi_name, price, change_percent,
                   limit_up_days, surge_reason, rank
            FROM xuangubao_pool
            WHERE symbol LIKE ? OR stock_chi_name LIKE ? OR surge_reason LIKE ?
            ORDER BY date DESC, pool_name, rank
            LIMIT ?
            """,
            (kw, kw, kw, limit),
        )
        return [dict(r) for r in cur.fetchall()]
    finally:
        conn.close()


def count_xuangubao_pool_by_date(
    date_str: str,
    db_path: Optional[str] = None,
) -> int:
    """某日选股通全总条数（7 池合计）。"""
    from core.new_read import count_stock_pool_by_date as _nr
    hit = _try_new(db_path, _nr, date_str)
    if hit is not None:
        return hit
    init_db(db_path)
    conn = get_connection(db_path)
    try:
        cur = conn.execute(
            "SELECT COUNT(*) FROM xuangubao_pool WHERE date = ?",
            (date_str,),
        )
        row = cur.fetchone()
        return int(row[0]) if row else 0
    finally:
        conn.close()


# ---------- 机构买卖（东财） eastmoney_org_trade ----------


def upsert_eastmoney_org_trade_day(
    date_str: str,
    items: list[dict],
    db_path: Optional[str] = None,
) -> int:
    """
    按日替换机构买卖数据：先删除该 date 下所有行，再按 items 顺序插入并写 rank。
    items 为东财接口 result.data 中的元素。
    """
    if not items:
        return 0
    n = 0
    ok = True
    if FIN_DATA_LEGACY_WRITE or db_path is not None:
        init_db(db_path)
        conn = get_connection(db_path)
        ok = False
        try:
            conn.execute("DELETE FROM eastmoney_org_trade WHERE date = ?", (date_str,))
            created_at = datetime.now(BEIJING_TZ).strftime("%Y-%m-%dT%H:%M:%S+08:00")
            rows: list[tuple] = []
            for idx, it in enumerate(items):
                secucode = (it.get("SECUCODE") or "").strip()
                security_code = (it.get("SECURITY_CODE") or "").strip()
                security_name_abbr = (it.get("SECURITY_NAME_ABBR") or "").strip()
                if not secucode or not security_code or not security_name_abbr:
                    continue
                close_price = it.get("CLOSE_PRICE")
                change_rate = it.get("CHANGE_RATE")
                buy_amt = it.get("BUY_AMT")
                sell_amt = it.get("SELL_AMT")
                net_buy_amt = it.get("NET_BUY_AMT")
                explanation = it.get("EXPLANATION") or ""
                market = it.get("MARKET") or ""
                buy_count = it.get("BUY_COUNT")
                sell_count = it.get("SELL_COUNT")
                raw_json = json.dumps(it, ensure_ascii=False)
                rows.append(
                    (
                        date_str,
                        secucode,
                        security_code,
                        security_name_abbr,
                        close_price,
                        change_rate,
                        buy_amt,
                        sell_amt,
                        net_buy_amt,
                        explanation,
                        market,
                        buy_count,
                        sell_count,
                        idx,
                        raw_json,
                        created_at,
                    )
                )
            if not rows:
                conn.commit()
                n = 0
                ok = True
            else:
                conn.executemany(
                    """
                    INSERT INTO eastmoney_org_trade (
                        date, secucode, security_code, security_name_abbr,
                        close_price, change_rate, buy_amt, sell_amt, net_buy_amt,
                        explanation, market, buy_count, sell_count,
                        rank, raw_json, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    rows,
                )
                conn.commit()
                n = len(rows)
                ok = True
        finally:
            conn.close()
    if ok:
        _dual("dragon_tiger", "write_dragon_tiger", date_str, items, db_path=db_path)
    return n


def list_eastmoney_org_trade_dates(
    db_path: Optional[str] = None,
) -> list[str]:
    """机构买卖已有数据的日期列表，按日期降序。"""
    from core.new_read import list_dragon_tiger_dates as _nr
    hit = _try_new(db_path, _nr)
    if hit is not None:
        return hit
    init_db(db_path)
    conn = get_connection(db_path)
    try:
        cur = conn.execute(
            "SELECT DISTINCT date FROM eastmoney_org_trade ORDER BY date DESC"
        )
        return [r[0] for r in cur.fetchall()]
    finally:
        conn.close()


def list_eastmoney_org_trade_by_date(
    date_str: str,
    db_path: Optional[str] = None,
) -> list[dict]:
    """
    按日期返回机构买卖列表，按净买入排序（rank 升序）。
    字段统一为 symbol/name/net_buy_amt 等，便于前端展示。
    """
    from core.new_read import list_dragon_tiger_by_date as _nr
    hit = _try_new(db_path, _nr, date_str)
    if hit is not None:
        return hit
    init_db(db_path)
    conn = get_connection(db_path)
    try:
        cur = conn.execute(
            """
            SELECT date, secucode, security_code, security_name_abbr,
                   close_price, change_rate, buy_amt, sell_amt, net_buy_amt,
                   explanation, market, buy_count, sell_count, rank, raw_json
            FROM eastmoney_org_trade
            WHERE date = ?
            ORDER BY rank ASC
            """,
            (date_str,),
        )
        rows = cur.fetchall()
        out: list[dict] = []
        for r in rows:
            d = {
                "date": r["date"],
                "secucode": r["secucode"],
                "security_code": r["security_code"],
                "security_name_abbr": r["security_name_abbr"],
                "symbol": r["secucode"],
                "name": r["security_name_abbr"],
                "close_price": r["close_price"],
                "change_rate": r["change_rate"],
                "buy_amt": r["buy_amt"],
                "sell_amt": r["sell_amt"],
                "net_buy_amt": r["net_buy_amt"],
                "explanation": r["explanation"],
                "market": r["market"],
                "buy_count": r["buy_count"],
                "sell_count": r["sell_count"],
                "rank": r["rank"],
            }
            raw = r["raw_json"]
            if raw:
                try:
                    d["raw"] = json.loads(raw)
                except Exception:
                    d["raw"] = None
            out.append(d)
        return out
    finally:
        conn.close()


def search_eastmoney_org_trade(
    keyword: str,
    limit: int = 100,
    db_path: Optional[str] = None,
) -> list[dict]:
    """
    按股票代码、简称、上榜原因模糊匹配。
    """
    if not keyword or not keyword.strip():
        return []
    from core.new_read import search_dragon_tiger as _nr
    hit = _try_new(db_path, _nr, keyword, limit)
    if hit is not None:
        return hit
    init_db(db_path)
    conn = get_connection(db_path)
    try:
        kw = f"%{keyword.strip()}%"
        cur = conn.execute(
            """
            SELECT date, secucode, security_code, security_name_abbr,
                   close_price, change_rate, buy_amt, sell_amt, net_buy_amt,
                   explanation, market, buy_count, sell_count, rank
            FROM eastmoney_org_trade
            WHERE security_code LIKE ?
               OR security_name_abbr LIKE ?
               OR explanation LIKE ?
            ORDER BY date DESC, net_buy_amt DESC
            LIMIT ?
            """,
            (kw, kw, kw, limit),
        )
        rows = cur.fetchall()
        out: list[dict] = []
        for r in rows:
            out.append(
                {
                    "date": r["date"],
                    "secucode": r["secucode"],
                    "security_code": r["security_code"],
                    "security_name_abbr": r["security_name_abbr"],
                    "symbol": r["secucode"],
                    "name": r["security_name_abbr"],
                    "close_price": r["close_price"],
                    "change_rate": r["change_rate"],
                    "buy_amt": r["buy_amt"],
                    "sell_amt": r["sell_amt"],
                    "net_buy_amt": r["net_buy_amt"],
                    "explanation": r["explanation"],
                    "market": r["market"],
                    "buy_count": r["buy_count"],
                    "sell_count": r["sell_count"],
                    "rank": r["rank"],
                }
            )
        return out
    finally:
        conn.close()


def count_eastmoney_org_trade_by_date(
    date_str: str,
    db_path: Optional[str] = None,
) -> int:
    """某日机构买卖条数。"""
    from core.new_read import count_dragon_tiger_by_date as _nr
    hit = _try_new(db_path, _nr, date_str)
    if hit is not None:
        return hit
    init_db(db_path)
    conn = get_connection(db_path)
    try:
        cur = conn.execute(
            "SELECT COUNT(*) FROM eastmoney_org_trade WHERE date = ?",
            (date_str,),
        )
        row = cur.fetchone()
        return int(row[0]) if row else 0
    finally:
        conn.close()


# ---------- 情绪异动解读 emo_mover_interpret ----------


def upsert_emo_mover(
    items: list[dict],
    db_path: Optional[str] = None,
) -> int:
    """
    批量写入异动解读；按 (ts, symbol, source, mover_type) 维度做 INSERT OR REPLACE。
    若 symbol 为空则只按 (ts, source, mover_type)。
    """
    if not items:
        return 0
    init_db(db_path)
    conn = get_connection(db_path)
    n = 0
    ok = False
    try:
        cur = conn.cursor()
        created_at = datetime.now(BEIJING_TZ).strftime("%Y-%m-%dT%H:%M:%S+08:00")
        rows: list[tuple] = []
        for it in items:
            ts = it.get("ts")
            if not ts:
                continue
            try:
                ts_int = int(ts)
            except Exception:
                continue
            # date 可由 ts 推导，若调用方已给出则优先使用
            date_str = it.get("date")
            if not date_str:
                dt = datetime.fromtimestamp(ts_int, BEIJING_TZ)
                date_str = dt.strftime("%Y-%m-%d")
            symbol = (it.get("symbol") or "").strip() or None
            name = (it.get("name") or "").strip() or None
            mover_type = (it.get("mover_type") or "").strip() or None
            title = (it.get("title") or "").strip() or None
            content = (it.get("content") or "").strip() or None
            tags = it.get("tags") or []
            try:
                tags_json = json.dumps(tags, ensure_ascii=False)
            except Exception:
                tags_json = "[]"
            source = (it.get("source") or "").strip() or None
            raw_json = json.dumps(it.get("raw") if "raw" in it else it, ensure_ascii=False)
            rows.append(
                (
                    ts_int,
                    date_str,
                    symbol,
                    name,
                    mover_type,
                    title,
                    content,
                    tags_json,
                    source,
                    raw_json,
                    created_at,
                )
            )
        if not rows:
            conn.commit()
            n = 0
            ok = True
        else:
            cur.executemany(
                """
                INSERT OR REPLACE INTO emo_mover_interpret (
                    ts, date, symbol, name, mover_type, title, content,
                    tags_json, source, raw_json, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                rows,
            )
            conn.commit()
            n = cur.rowcount
            ok = True
    finally:
        conn.close()
    if ok:
        _dual("opinion", "write_opinion", items, db_path=db_path)
    return n


def list_emo_mover_dates(
    db_path: Optional[str] = None,
) -> list[str]:
    """情绪异动解读已有数据日期列表，按日期降序。"""
    from core.new_read import list_opinion_dates as _nr
    hit = _try_new(db_path, _nr)
    init_db(db_path)
    conn = get_connection(db_path)
    try:
        cur = conn.execute(
            "SELECT DISTINCT date FROM emo_mover_interpret ORDER BY date DESC"
        )
        old = [r[0] for r in cur.fetchall()]
    finally:
        conn.close()
    return _take_new_unless_cliff(hit, old)


def _row_to_emo_mover(row: sqlite3.Row) -> dict:
    d = dict(row)
    tags_json = d.get("tags_json")
    if tags_json is not None:
        try:
            d["tags"] = json.loads(tags_json)
        except Exception:
            d["tags"] = []
    d.pop("tags_json", None)
    return d


def list_emo_mover_by_date(
    date_str: str,
    symbol: Optional[str] = None,
    limit: Optional[int] = None,
    db_path: Optional[str] = None,
) -> list[dict]:
    """按日返回异动解读列表，可选按 symbol 过滤，按 ts 升序。"""
    from core.new_read import list_opinion_by_date as _nr
    hit = _try_new(db_path, _nr, date_str, symbol, limit)
    init_db(db_path)
    conn = get_connection(db_path)
    try:
        limit_clause = " LIMIT ?" if limit is not None else ""
        if symbol:
            cur = conn.execute(
                f"""
                SELECT ts, date, symbol, name, mover_type, title, content,
                       tags_json, source, raw_json
                FROM emo_mover_interpret
                WHERE date = ? AND symbol = ?
                ORDER BY ts ASC
                {limit_clause}
                """,
                (date_str, symbol, int(limit)) if limit is not None else (date_str, symbol),
            )
        else:
            cur = conn.execute(
                f"""
                SELECT ts, date, symbol, name, mover_type, title, content,
                       tags_json, source, raw_json
                FROM emo_mover_interpret
                WHERE date = ?
                ORDER BY ts ASC
                {limit_clause}
                """,
                (date_str, int(limit)) if limit is not None else (date_str,),
            )
        old = [_row_to_emo_mover(r) for r in cur.fetchall()]
    finally:
        conn.close()
    return _take_new_unless_cliff(hit, old)


def list_emo_mover_by_range(
    start_date: str,
    end_date: str,
    symbol: Optional[str] = None,
    db_path: Optional[str] = None,
) -> list[dict]:
    """按日期范围返回异动解读列表，可选按 symbol 过滤，按 ts 升序。"""
    from core.new_read import list_opinion_by_range as _nr
    hit = _try_new(db_path, _nr, start_date, end_date, symbol)
    init_db(db_path)
    conn = get_connection(db_path)
    try:
        if symbol:
            cur = conn.execute(
                """
                SELECT ts, date, symbol, name, mover_type, title, content,
                       tags_json, source, raw_json
                FROM emo_mover_interpret
                WHERE date >= ? AND date <= ? AND symbol = ?
                ORDER BY ts ASC
                """,
                (start_date, end_date, symbol),
            )
        else:
            cur = conn.execute(
                """
                SELECT ts, date, symbol, name, mover_type, title, content,
                       tags_json, source, raw_json
                FROM emo_mover_interpret
                WHERE date >= ? AND date <= ?
                ORDER BY ts ASC
                """,
                (start_date, end_date),
            )
        old = [_row_to_emo_mover(r) for r in cur.fetchall()]
    finally:
        conn.close()
    return _take_new_unless_cliff(hit, old)


def search_emo_mover(
    keyword: str,
    limit: int = 100,
    db_path: Optional[str] = None,
) -> list[dict]:
    """在标题/正文/名称中搜索异动解读，按 ts 降序。"""
    if not keyword or not keyword.strip():
        return []
    from core.new_read import search_opinion as _nr
    hit = _try_new(db_path, _nr, keyword, limit)
    init_db(db_path)
    conn = get_connection(db_path)
    try:
        kw = f"%{keyword.strip()}%"
        cur = conn.execute(
            """
            SELECT ts, date, symbol, name, mover_type, title, content,
                   tags_json, source, raw_json
            FROM emo_mover_interpret
            WHERE title LIKE ? OR content LIKE ? OR name LIKE ?
            ORDER BY ts DESC
            LIMIT ?
            """,
            (kw, kw, kw, limit),
        )
        old = [_row_to_emo_mover(r) for r in cur.fetchall()]
    finally:
        conn.close()
    return _take_new_unless_cliff(hit, old)


def count_emo_mover_by_date(
    date_str: str,
    db_path: Optional[str] = None,
) -> int:
    """某日异动解读条数。"""
    from core.new_read import count_opinion_by_date as _nr
    hit = _try_new(db_path, _nr, date_str)
    init_db(db_path)
    conn = get_connection(db_path)
    try:
        cur = conn.execute(
            "SELECT COUNT(*) FROM emo_mover_interpret WHERE date = ?",
            (date_str,),
        )
        row = cur.fetchone()
        old = int(row[0]) if row else 0
    finally:
        conn.close()
    if hit is None:
        return old
    if old and hit < max(1, int(old * 0.4)):
        return old
    return hit


# ---------- 人气股 sentiment_popular ----------


def upsert_sentiment_popular_day(
    date_str: str,
    items: list[dict],
    db_path: Optional[str] = None,
) -> int:
    """
    将某日的人气股列表写入 sentiment_popular 表。
    - 按 (date, symbol_code) 维度 INSERT OR REPLACE，避免同日同股重复。
    """
    if not items:
        return 0
    n = 0
    ok = True
    if FIN_DATA_LEGACY_WRITE or db_path is not None:
        init_db(db_path)
        conn = get_connection(db_path)
        ok = False
        try:
            cur = conn.cursor()
            created_at = datetime.now(BEIJING_TZ).strftime("%Y-%m-%dT%H:%M:%S+08:00")
            rows: list[tuple] = []
            for it in items:
                symbol_code = str(it.get("symbol_code") or "").strip()
                symbol_name = str(it.get("symbol_name") or "").strip()
                if not symbol_code or not symbol_name:
                    continue
                circulation_value = it.get("circulation_value")
                last_price = it.get("last_price")
                last_pct = it.get("last_pct")
                rank = it.get("rank")
                rank_diff = it.get("rank_diff")
                update_time = it.get("update_time")
                raw_json = json.dumps(it, ensure_ascii=False)
                rows.append(
                    (
                        date_str,
                        symbol_code,
                        symbol_name,
                        circulation_value,
                        last_price,
                        last_pct,
                        rank,
                        rank_diff,
                        update_time,
                        raw_json,
                        created_at,
                    )
                )
            if not rows:
                conn.commit()
                n = 0
                ok = True
            else:
                cur.executemany(
                    """
                    INSERT OR REPLACE INTO sentiment_popular (
                        date, symbol_code, symbol_name,
                        circulation_value, last_price, last_pct,
                        rank, rank_diff, update_time,
                        raw_json, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    rows,
                )
                conn.commit()
                n = cur.rowcount
                ok = True
        finally:
            conn.close()
    if ok:
        _dual("popularity", "write_popularity", date_str, items, db_path=db_path)
    return n


def list_sentiment_popular_dates(
    db_path: Optional[str] = None,
) -> list[str]:
    """已有‘人气股’数据的日期列表，按日期降序。"""
    from core.new_read import list_popularity_dates as _nr
    hit = _try_new(db_path, _nr)
    if hit is not None:
        return hit
    init_db(db_path)
    conn = get_connection(db_path)
    try:
        cur = conn.execute(
            "SELECT DISTINCT date FROM sentiment_popular ORDER BY date DESC"
        )
        return [r[0] for r in cur.fetchall()]
    finally:
        conn.close()


def _row_to_sentiment_popular(row: sqlite3.Row) -> dict:
    d = dict(row)
    return d


def list_sentiment_popular_by_date(
    date_str: str,
    db_path: Optional[str] = None,
) -> list[dict]:
    """按日返回人气股列表，按 rank 升序。"""
    from core.new_read import list_popularity_by_date as _nr
    hit = _try_new(db_path, _nr, date_str)
    if hit is not None:
        return hit
    init_db(db_path)
    conn = get_connection(db_path)
    try:
        cur = conn.execute(
            """
            SELECT
                date,
                symbol_code,
                symbol_name,
                circulation_value,
                last_price,
                last_pct,
                rank,
                rank_diff,
                update_time,
                raw_json
            FROM sentiment_popular
            WHERE date = ?
            ORDER BY rank ASC, symbol_code ASC
            """,
            (date_str,),
        )
        return [_row_to_sentiment_popular(r) for r in cur.fetchall()]
    finally:
        conn.close()


def search_sentiment_popular(
    keyword: str,
    limit: int = 100,
    db_path: Optional[str] = None,
) -> list[dict]:
    """
    按代码 / 简称模糊搜索人气股记录，按日期+rank 降序，最多 limit 条。
    """
    if not keyword or not keyword.strip():
        return []
    from core.new_read import search_popularity as _nr
    hit = _try_new(db_path, _nr, keyword, limit)
    if hit is not None:
        return hit
    init_db(db_path)
    conn = get_connection(db_path)
    try:
        kw = f"%{keyword.strip()}%"
        cur = conn.execute(
            """
            SELECT
                date,
                symbol_code,
                symbol_name,
                circulation_value,
                last_price,
                last_pct,
                rank,
                rank_diff,
                update_time,
                raw_json
            FROM sentiment_popular
            WHERE symbol_code LIKE ? OR symbol_name LIKE ?
            ORDER BY date DESC, rank ASC
            LIMIT ?
            """,
            (kw, kw, limit),
        )
        return [_row_to_sentiment_popular(r) for r in cur.fetchall()]
    finally:
        conn.close()


def count_sentiment_popular_by_date(
    date_str: str,
    db_path: Optional[str] = None,
) -> int:
    """某日人气股条数。"""
    from core.new_read import count_popularity_by_date as _nr
    hit = _try_new(db_path, _nr, date_str)
    if hit is not None:
        return hit
    init_db(db_path)
    conn = get_connection(db_path)
    try:
        cur = conn.execute(
            "SELECT COUNT(*) FROM sentiment_popular WHERE date = ?",
            (date_str,),
        )
        row = cur.fetchone()
        return int(row[0]) if row else 0
    finally:
        conn.close()


# ---------- 情绪分析缓存 sentiment_cache ----------


def upsert_sentiment_cache(
    data: dict,
    db_path: Optional[str] = None,
) -> None:
    """写入一条情绪分析缓存记录。"""
    import json as _json
    from datetime import datetime as _dt

    now = _dt.now()
    created_at = data.get("created_at") or now.isoformat(timespec="seconds")
    try:
        created_dt = _dt.fromisoformat(str(created_at))
    except (TypeError, ValueError):
        created_dt = now
        created_at = now.isoformat(timespec="seconds")
    date_str = created_dt.strftime("%Y-%m-%d")
    time_str = created_dt.strftime("%H:%M")

    ok = True
    if FIN_DATA_LEGACY_WRITE or db_path is not None:
        init_db(db_path)
        conn = get_connection(db_path)
        ok = False
        try:
            conn.execute(
                """
                INSERT OR REPLACE INTO sentiment_cache (
                    date, time, composite_score, level, action, direction,
                    factors_json, advice_json, distribution_json, keywords_json,
                    market_summary_json, dynamic_tips_json, report_filename,
                    is_mock, post_count, flash_count, elapsed_seconds, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    date_str,
                    time_str,
                    data.get("composite_score"),
                    data.get("level"),
                    data.get("advice", {}).get("action") if isinstance(data.get("advice"), dict) else data.get("action"),
                    data.get("advice", {}).get("direction") if isinstance(data.get("advice"), dict) else data.get("direction"),
                    _json.dumps(data.get("factors", {}), ensure_ascii=False),
                    _json.dumps(data.get("advice", {}), ensure_ascii=False),
                    _json.dumps(data.get("distribution", {}), ensure_ascii=False),
                    _json.dumps(data.get("keywords", []), ensure_ascii=False),
                    _json.dumps(data.get("market_summary", {}), ensure_ascii=False),
                    _json.dumps(data.get("dynamic_tips", []), ensure_ascii=False),
                    data.get("report_filename"),
                    1 if data.get("is_mock") else 0,
                    data.get("post_count", 0),
                    data.get("flash_count", 0),
                    data.get("elapsed_seconds"),
                    created_at,
                ),
            )
            conn.commit()
            ok = True
        finally:
            conn.close()
    if ok:
        _dual("sentiment", "write_sentiment", data, db_path=db_path)


def _row_to_sentiment_cache(row: sqlite3.Row) -> dict:
    """将 sentiment_cache 行转为 dict。"""
    import json as _json
    d = dict(row)
    json_defaults = {
        "factors_json": {},
        "advice_json": {},
        "distribution_json": {},
        "keywords_json": [],
        "market_summary_json": {},
        "dynamic_tips_json": [],
    }
    for key, default in json_defaults.items():
        val = d.pop(key, None)
        out_key = key.replace("_json", "")
        try:
            parsed = _json.loads(val) if val else default
        except (_json.JSONDecodeError, TypeError):
            parsed = default
        if isinstance(default, list) and not isinstance(parsed, list):
            parsed = default
        elif isinstance(default, dict) and not isinstance(parsed, dict):
            parsed = default
        d[out_key] = parsed
    return d


def get_sentiment_cache_latest(
    limit: int = 1,
    db_path: Optional[str] = None,
    ensure_schema: bool = True,
) -> list[dict]:
    """获取最新的情绪分析缓存记录。"""
    from core.new_read import get_sentiment_latest as _nr
    hit = _try_new(db_path, _nr, limit)
    if hit is not None:
        return hit
    if ensure_schema:
        init_db(db_path)
    conn = get_connection(db_path)
    try:
        cur = conn.execute(
            "SELECT * FROM sentiment_cache ORDER BY date DESC, time DESC LIMIT ?",
            (limit,),
        )
        return [_row_to_sentiment_cache(r) for r in cur.fetchall()]
    finally:
        conn.close()


def list_sentiment_cache_dates(
    db_path: Optional[str] = None,
) -> list[str]:
    """返回有情绪分析缓存的日期列表。"""
    from core.new_read import list_sentiment_dates as _nr
    hit = _try_new(db_path, _nr)
    if hit is not None:
        return hit
    init_db(db_path)
    conn = get_connection(db_path)
    try:
        cur = conn.execute(
            "SELECT DISTINCT date FROM sentiment_cache ORDER BY date DESC"
        )
        return [r["date"] for r in cur.fetchall()]
    finally:
        conn.close()


def list_sentiment_cache_by_date(
    date_str: str,
    db_path: Optional[str] = None,
) -> list[dict]:
    """获取某日所有情绪分析缓存记录。"""
    from core.new_read import list_sentiment_by_date as _nr
    hit = _try_new(db_path, _nr, date_str)
    if hit is not None:
        return hit
    init_db(db_path)
    conn = get_connection(db_path)
    try:
        cur = conn.execute(
            "SELECT * FROM sentiment_cache WHERE date = ? ORDER BY time DESC",
            (date_str,),
        )
        return [_row_to_sentiment_cache(r) for r in cur.fetchall()]
    finally:
        conn.close()


def search_sentiment_cache(
    keyword: str,
    limit: int = 50,
    db_path: Optional[str] = None,
) -> list[dict]:
    """搜索情绪分析缓存。"""
    from core.new_read import search_sentiment as _nr
    hit = _try_new(db_path, _nr, keyword, limit)
    if hit is not None:
        return hit
    init_db(db_path)
    conn = get_connection(db_path)
    kw = f"%{keyword}%"
    try:
        cur = conn.execute(
            """SELECT * FROM sentiment_cache
               WHERE level LIKE ? OR action LIKE ? OR direction LIKE ?
               ORDER BY date DESC, time DESC LIMIT ?""",
            (kw, kw, kw, limit),
        )
        return [_row_to_sentiment_cache(r) for r in cur.fetchall()]
    finally:
        conn.close()


def count_sentiment_cache_by_date(
    date_str: str,
    db_path: Optional[str] = None,
) -> int:
    """某日情绪分析缓存条数。"""
    from core.new_read import count_sentiment_by_date as _nr
    hit = _try_new(db_path, _nr, date_str)
    if hit is not None:
        return hit
    init_db(db_path)
    conn = get_connection(db_path)
    try:
        cur = conn.execute(
            "SELECT COUNT(*) FROM sentiment_cache WHERE date = ?",
            (date_str,),
        )
        row = cur.fetchone()
        return int(row[0]) if row else 0
    finally:
        conn.close()


# ---------- 红K线统计 kline_stats ----------


def _kline_stats_filters(
    *,
    date_str: Optional[str] = None,
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
    min_consecutive: int = 0,
    min_red_days: int = 0,
    min_period_days: int = 0,
) -> tuple[str, list[Any]]:
    where: list[str] = []
    params: list[Any] = []
    if date_str:
        where.append("date = ?")
        params.append(date_str)
    elif start_date and end_date:
        where.append("date BETWEEN ? AND ?")
        params.extend([start_date, end_date])
    if min_consecutive > 0:
        where.append("consecutive_red_days >= ?")
        params.append(int(min_consecutive))
    if min_red_days > 0:
        where.append("red_days_in_period >= ?")
        params.append(int(min_red_days))
    if min_period_days > 0:
        where.append("period_days >= ?")
        params.append(int(min_period_days))
    return (" WHERE " + " AND ".join(where)) if where else "", params


def list_kline_stats_dates(
    db_path: Optional[str] = None,
    ensure_schema: bool = True,
) -> list[str]:
    """返回有红K线统计的日期列表。优先 market.kline_stats。"""
    from core.new_read import list_kline_stats_dates as _nr
    hit = _try_new(db_path, _nr)
    if hit is not None:
        return hit
    if ensure_schema:
        init_db(db_path)
    conn = get_connection(db_path)
    try:
        cur = conn.execute(
            "SELECT DISTINCT date FROM kline_stats ORDER BY date DESC"
        )
        return [r["date"] for r in cur.fetchall()]
    finally:
        conn.close()


def get_kline_stats_latest_date(
    db_path: Optional[str] = None,
    ensure_schema: bool = True,
) -> Optional[str]:
    """返回最新一日红K线统计日期。优先 market.kline_stats。"""
    from core.new_read import get_kline_stats_latest_date as _nr
    hit = _try_new(db_path, _nr)
    if hit:
        return hit
    if ensure_schema:
        init_db(db_path)
    conn = get_connection(db_path)
    try:
        cur = conn.execute(
            "SELECT date FROM kline_stats ORDER BY date DESC LIMIT 1"
        )
        row = cur.fetchone()
        return row["date"] if row else None
    finally:
        conn.close()


def list_kline_stats_by_date(
    date_str: str,
    order_by: str = "consecutive_red_days",
    limit: int = 500,
    min_consecutive: int = 0,
    min_red_days: int = 0,
    min_period_days: int = 0,
    db_path: Optional[str] = None,
    ensure_schema: bool = True,
) -> list[dict]:
    """
    获取某日全A股红K线统计。

    order_by: consecutive_red_days / red_days_in_period / natural_red_days / period_change_pct
    """
    from core.new_read import list_kline_stats_by_date as _nr
    hit = _try_new(
        db_path,
        _nr,
        date_str,
        order_by,
        limit,
        min_consecutive,
        min_red_days,
        min_period_days,
        0,
    )
    if hit is not None:
        return hit
    if ensure_schema:
        init_db(db_path)
    conn = get_connection(db_path)
    allowed = {
        "consecutive_red_days",
        "red_days_in_period",
        "natural_red_days",
        "period_change_pct",
        "latest_pct_chg",
        "limit_up_days",
        "pseudo_red_days",
        "weighted_red_score",
    }
    if order_by not in allowed:
        order_by = "consecutive_red_days"
    try:
        where_sql, params = _kline_stats_filters(
            date_str=date_str,
            min_consecutive=min_consecutive,
            min_red_days=min_red_days,
            min_period_days=min_period_days,
        )
        params.append(limit)
        cur = conn.execute(
            f"SELECT * FROM kline_stats{where_sql} ORDER BY {order_by} DESC, code ASC LIMIT ?",
            params,
        )
        return [dict(r) for r in cur.fetchall()]
    finally:
        conn.close()


def list_kline_stats_by_date_range(
    start_date: str,
    end_date: str,
    order_by: str = "consecutive_red_days",
    limit: int = 50000,
    db_path: Optional[str] = None,
) -> list[dict]:
    """获取日期范围内的红K线统计。优先 market.kline_stats。"""
    from core.new_read import list_kline_stats_by_date_range as _nr
    hit = _try_new(db_path, _nr, start_date, end_date, order_by, limit)
    if hit is not None:
        return hit
    init_db(db_path)
    conn = get_connection(db_path)
    allowed = {
        "consecutive_red_days",
        "red_days_in_period",
        "natural_red_days",
        "period_change_pct",
        "latest_pct_chg",
        "limit_up_days",
        "pseudo_red_days",
        "weighted_red_score",
    }
    if order_by not in allowed:
        order_by = "consecutive_red_days"
    try:
        where_sql, params = _kline_stats_filters(start_date=start_date, end_date=end_date)
        params.append(limit)
        cur = conn.execute(
            f"SELECT * FROM kline_stats{where_sql} ORDER BY date DESC, {order_by} DESC, code ASC LIMIT ?",
            params,
        )
        return [dict(r) for r in cur.fetchall()]
    finally:
        conn.close()


def get_kline_stats_latest(
    limit: int = 500,
    db_path: Optional[str] = None,
) -> list[dict]:
    """获取最新一天的红K线统计。优先 market.kline_stats。"""
    latest_date = get_kline_stats_latest_date(db_path=db_path)
    if not latest_date:
        return []
    return list_kline_stats_by_date(latest_date, limit=limit, db_path=db_path)


def search_kline_stats(
    keyword: str,
    limit: int = 100,
    db_path: Optional[str] = None,
    ensure_schema: bool = True,
) -> list[dict]:
    """搜索红K线统计（按股票代码）。优先 market.kline_stats。"""
    from core.new_read import search_kline_stats as _nr
    hit = _try_new(db_path, _nr, keyword, limit)
    if hit is not None:
        return hit
    if ensure_schema:
        init_db(db_path)
    conn = get_connection(db_path)
    kw = f"%{keyword}%"
    try:
        cur = conn.execute(
            """SELECT * FROM kline_stats
               WHERE ts_code LIKE ? OR code LIKE ?
               ORDER BY date DESC, consecutive_red_days DESC LIMIT ?""",
            (kw, kw, limit),
        )
        return [dict(r) for r in cur.fetchall()]
    finally:
        conn.close()


def count_kline_stats_by_date(
    date_str: str,
    min_consecutive: int = 0,
    min_red_days: int = 0,
    min_period_days: int = 0,
    db_path: Optional[str] = None,
    ensure_schema: bool = True,
) -> int:
    """某日红K线统计条数。优先 market.kline_stats。"""
    from core.new_read import count_kline_stats_by_date as _nr
    hit = _try_new(db_path, _nr, date_str, min_consecutive, min_red_days, min_period_days, 0)
    if hit is not None:
        return hit
    if ensure_schema:
        init_db(db_path)
    conn = get_connection(db_path)
    try:
        where_sql, params = _kline_stats_filters(
            date_str=date_str,
            min_consecutive=min_consecutive,
            min_red_days=min_red_days,
            min_period_days=min_period_days,
        )
        cur = conn.execute(
            f"SELECT COUNT(*) FROM kline_stats{where_sql}",
            params,
        )
        row = cur.fetchone()
        return int(row[0]) if row else 0
    finally:
        conn.close()


# ---------- 全A股日线行情 daily_kline ----------


def upsert_daily_kline(
    items: list[dict],
    trade_date: str,
    db_path: Optional[str] = None,
) -> int:
    """
    写入某日全市场日线数据。
    使用 INSERT OR REPLACE，按 (trade_date, ts_code) 去重。

    2026-06-06 修复：从"逐行 INSERT 5500+ 行后单次 commit"改为 executemany +
    500 行/批 commit。原实现在某行撞 RDS 连接超时（Lost connection / timed out）时
    finally 触发 ROLLBACK 让整批回滚，daily_kline 自 2026-05-01 起再无新数据，
    crawl_kline_stats.py 兜底用 4 月旧数据写 kline_stats 产出错误统计 5 周。
    """
    if not items:
        return 0
    init_db(db_path)
    conn = get_connection(db_path)
    created_at = datetime.now(BEIJING_TZ).strftime("%Y-%m-%dT%H:%M:%S+08:00")
    try:
        # 抓取阶段可能让 RDS 连接 idle 数十秒后被断；executemany 前先 ping 复活
        try:
            inner = getattr(conn, "_conn", None)
            if inner is not None:
                inner.ping(reconnect=True)
        except Exception:
            pass

        rows = []
        for item in items:
            ts_code = item.get("ts_code", "")
            code = ts_code.split(".")[0] if "." in ts_code else ts_code
            rows.append((
                trade_date,
                ts_code,
                code,
                item.get("name", ""),
                item.get("open"),
                item.get("close"),
                item.get("high"),
                item.get("low"),
                item.get("pct_chg"),
                item.get("vol"),
                item.get("amount"),
                created_at,
            ))

        sql = """INSERT OR REPLACE INTO daily_kline (
            trade_date, ts_code, code, name,
            open, close, high, low, pct_chg, vol, amount, created_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"""
        _DK_CHUNK = 500
        written = 0
        for i in range(0, len(rows), _DK_CHUNK):
            conn.executemany(sql, rows[i:i + _DK_CHUNK])
            conn.commit()
            written += len(rows[i:i + _DK_CHUNK])
        return written
    finally:
        conn.close()


def _iso_trade_date(raw: Any) -> str:
    s = str(raw or "").strip()
    digits = s.replace("-", "")[:8]
    if len(digits) == 8 and digits.isdigit():
        return f"{digits[:4]}-{digits[4:6]}-{digits[6:8]}"
    return s[:10]


def _row_count(row: Any) -> int:
    if row is None:
        return 0
    if isinstance(row, dict) or hasattr(row, "keys"):
        if "n" in row:
            return int(row["n"] or 0)
        try:
            return int(row[0] or 0)
        except Exception:
            return int(next(iter(row.values())) or 0)
    return int(row[0] if row else 0)


def list_daily_kline_dates(db_path: Optional[str] = None) -> list[str]:
    """已有日线数据的日期列表（降序）。优先 market.daily_kline。"""
    init_db(db_path)
    conn = get_connection(db_path)
    try:
        try:
            cur = conn.execute(
                "SELECT DISTINCT trade_date FROM `market_daily_kline` ORDER BY trade_date DESC"
            )
            rows = [_iso_trade_date(r["trade_date"]) for r in cur.fetchall() if r and r["trade_date"]]
            if rows:
                return rows
        except Exception:
            pass
        cur = conn.execute(
            "SELECT DISTINCT trade_date FROM daily_kline ORDER BY trade_date DESC"
        )
        return [r["trade_date"] for r in cur.fetchall()]
    finally:
        conn.close()


def get_daily_kline_by_code(
    ts_code: str,
    limit: int = 60,
    db_path: Optional[str] = None,
) -> list[dict]:
    """获取某只股票的最近 N 天日线（按日期升序）。优先 market.daily_kline。"""
    init_db(db_path)
    conn = get_connection(db_path)
    code = ts_code.split(".")[0] if "." in ts_code else ts_code
    try:
        try:
            cur = conn.execute(
                """
                SELECT k.trade_date, i.symbol AS ts_code, i.code, i.name,
                       k.open, k.close, k.high, k.low, k.pct_chg, k.vol, k.amount
                  FROM `market_daily_kline` k
                  JOIN `core_instruments` i ON i.id = k.instrument_id
                 WHERE i.symbol = ? OR i.code = ?
                 ORDER BY k.trade_date DESC LIMIT ?
                """,
                (ts_code, code, limit),
            )
            rows = []
            for r in cur.fetchall():
                item = dict(r)
                item["trade_date"] = _iso_trade_date(item.get("trade_date"))
                rows.append(item)
            if rows:
                rows.reverse()
                return rows
        except Exception:
            pass
        cur = conn.execute(
            """SELECT * FROM daily_kline
               WHERE ts_code = ?
               ORDER BY trade_date DESC LIMIT ?""",
            (ts_code, limit),
        )
        rows = [dict(r) for r in cur.fetchall()]
        rows.reverse()
        return rows
    finally:
        conn.close()


def count_daily_kline_by_date(
    trade_date: str,
    db_path: Optional[str] = None,
) -> int:
    """某日日线条数。优先 market.daily_kline（A 股）。"""
    init_db(db_path)
    iso = _iso_trade_date(trade_date)
    compact = iso.replace("-", "")
    conn = get_connection(db_path)
    try:
        try:
            cur = conn.execute(
                """
                SELECT COUNT(*) AS n
                  FROM `market_daily_kline` k
                  JOIN `core_instruments` i ON i.id = k.instrument_id
                 WHERE k.trade_date = ?
                   AND i.market IN ('SH', 'SZ', 'BJ')
                """,
                (iso,),
            )
            n = _row_count(cur.fetchone())
            if n > 0:
                return n
        except Exception:
            pass
        cur = conn.execute(
            "SELECT COUNT(*) AS n FROM daily_kline WHERE trade_date IN (?, ?)",
            (trade_date, compact),
        )
        return _row_count(cur.fetchone())
    finally:
        conn.close()
