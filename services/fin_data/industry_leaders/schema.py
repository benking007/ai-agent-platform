# -*- coding: utf-8 -*-
"""
industry_leaders 表结构与初始化。

复用主库 data/fin_data.db，所有表名以 industry_ 前缀，避免冲突。
"""

from __future__ import annotations

import sqlite3
from typing import Optional
import sys, os
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))


SCHEMA_SQL = """
-- 行业分类（一级/二级/三级，可来自申万、东财或自定义）
CREATE TABLE IF NOT EXISTS industry_categories (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    code         TEXT NOT NULL UNIQUE,        -- 行业代码 (sw/em 板块代码 或自定义键)
    name         TEXT NOT NULL,               -- 行业名称
    parent_code  TEXT,                        -- 父级行业代码
    level        INTEGER NOT NULL DEFAULT 1,  -- 1/2/3 级
    source       TEXT NOT NULL DEFAULT 'manual',  -- sw / em / yp_topic / manual
    description  TEXT,
    created_at   TEXT NOT NULL,
    updated_at   TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_industry_categories_parent
    ON industry_categories(parent_code);
CREATE INDEX IF NOT EXISTS idx_industry_categories_level
    ON industry_categories(level);


-- 行业龙头股池（核心表）
CREATE TABLE IF NOT EXISTS industry_leaders (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    industry_code   TEXT NOT NULL,            -- 关联 industry_categories.code
    stock_code      TEXT NOT NULL,            -- A 股 6 位；港股 5 位（前导零，如 00700）
    stock_name      TEXT NOT NULL,            -- 股票名称
    listing         TEXT NOT NULL DEFAULT 'CN', -- CN=A股+北交所(6位) / HK=港股(5位)
    tier            INTEGER NOT NULL DEFAULT 3,  -- 1=绝对龙头 2=次龙头 3=候选
    tag             TEXT NOT NULL DEFAULT 'candidate',  -- absolute/sub/candidate/fallen_angel
    source          TEXT NOT NULL DEFAULT 'manual',     -- manual/yp_topic/org_trade/kline_stats/xuangubao
    reason          TEXT,                     -- 入选理由
    score           REAL DEFAULT 0,           -- 综合评分（多源加权）
    start_date      TEXT NOT NULL,            -- 入池日 YYYY-MM-DD
    end_date        TEXT,                     -- 退池日（NULL 表示在池中）
    extra_json      TEXT,                     -- 扩展字段（市值、PE、技术指标等）
    created_at      TEXT NOT NULL,
    updated_at      TEXT NOT NULL,
    UNIQUE(industry_code, stock_code, listing, start_date)
);
CREATE INDEX IF NOT EXISTS idx_industry_leaders_industry_active
    ON industry_leaders(industry_code, end_date);
CREATE INDEX IF NOT EXISTS idx_industry_leaders_stock
    ON industry_leaders(stock_code);
CREATE INDEX IF NOT EXISTS idx_industry_leaders_tier
    ON industry_leaders(tier);


-- 龙头变更轨迹（便于复盘 / 审计）
CREATE TABLE IF NOT EXISTS industry_leader_history (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    leader_id     INTEGER NOT NULL,
    industry_code TEXT NOT NULL,
    stock_code    TEXT NOT NULL,
    change_type   TEXT NOT NULL,          -- added/promoted/demoted/removed/score_updated
    from_value    TEXT,                   -- 变更前快照（json）
    to_value      TEXT,                   -- 变更后快照（json）
    note          TEXT,
    created_at    TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_industry_leader_history_leader
    ON industry_leader_history(leader_id);
CREATE INDEX IF NOT EXISTS idx_industry_leader_history_stock
    ON industry_leader_history(stock_code);
"""


def get_db_path() -> str:
    """复用主库路径。"""
    from core.db import get_db_path as _main_db_path
    return _main_db_path()


def get_connection(db_path: Optional[str] = None):
    """获取数据库连接（MySQL 或 SQLite，由 db_config 决定）。"""
    from core.db_connection import get_connection as _get_conn
    return _get_conn(db_path=db_path)


def _migrate_industry_leaders(conn: sqlite3.Connection) -> None:
    """
    旧库迁移：增加 listing；若 UNIQUE 仍为 (industry, stock, start_date) 则整表重建为
    UNIQUE(industry_code, stock_code, listing, start_date)，以支持同一代码 A/H 并存。
    """
    row = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type='table' AND name='industry_leaders'"
    ).fetchone()
    if not row or not row[0]:
        return
    create_sql = row[0]
    compact = create_sql.replace(" ", "").replace("\n", "").lower()
    if "unique(industry_code,stock_code,listing,start_date)" in compact:
        return  # 已是新表结构（UNIQUE 含 listing）

    rows = conn.execute("PRAGMA table_info(industry_leaders)").fetchall()
    cols = {r[1] for r in rows}
    if "listing" not in cols:
        conn.execute(
            "ALTER TABLE industry_leaders ADD COLUMN listing TEXT NOT NULL DEFAULT 'CN'"
        )

    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS _il_mig_new (
            id              INTEGER PRIMARY KEY AUTOINCREMENT,
            industry_code   TEXT NOT NULL,
            stock_code      TEXT NOT NULL,
            stock_name      TEXT NOT NULL,
            listing         TEXT NOT NULL DEFAULT 'CN',
            tier            INTEGER NOT NULL DEFAULT 3,
            tag             TEXT NOT NULL DEFAULT 'candidate',
            source          TEXT NOT NULL DEFAULT 'manual',
            reason          TEXT,
            score           REAL DEFAULT 0,
            start_date      TEXT NOT NULL,
            end_date        TEXT,
            extra_json      TEXT,
            created_at      TEXT NOT NULL,
            updated_at      TEXT NOT NULL,
            UNIQUE(industry_code, stock_code, listing, start_date)
        );
        INSERT INTO _il_mig_new (
            id, industry_code, stock_code, stock_name, listing, tier, tag, source, reason, score,
            start_date, end_date, extra_json, created_at, updated_at
        )
        SELECT id, industry_code, stock_code, stock_name,
               COALESCE(listing, 'CN'), tier, tag, source, reason, score,
               start_date, end_date, extra_json, created_at, updated_at
        FROM industry_leaders;
        DROP TABLE industry_leaders;
        ALTER TABLE _il_mig_new RENAME TO industry_leaders;
        CREATE INDEX IF NOT EXISTS idx_industry_leaders_industry_active
            ON industry_leaders(industry_code, end_date);
        CREATE INDEX IF NOT EXISTS idx_industry_leaders_stock
            ON industry_leaders(stock_code);
        CREATE INDEX IF NOT EXISTS idx_industry_leaders_tier
            ON industry_leaders(tier);
        """
    )


def init_tables(db_path: Optional[str] = None) -> None:
    """创建 industry_leaders 相关表（幂等），并对旧库执行迁移。"""
    from core.db_connection import execute_schema, is_mysql
    conn = get_connection(db_path)
    try:
        execute_schema(conn, SCHEMA_SQL)
        if not is_mysql():
            _migrate_industry_leaders(conn)
        conn.commit()
    finally:
        conn.close()
