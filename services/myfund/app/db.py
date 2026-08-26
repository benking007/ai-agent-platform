# -*- coding: utf-8 -*-
"""SQLite 存储层：建表 + 连接工具。首次启动自动建表（幂等）。"""
import sqlite3
from pathlib import Path

from . import config

SCHEMA = """
CREATE TABLE IF NOT EXISTS user (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    username      TEXT NOT NULL UNIQUE,
    password_hash TEXT NOT NULL,
    email         TEXT,
    google_sub    TEXT UNIQUE,
    created_at    TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS watchlist_item (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id    INTEGER NOT NULL REFERENCES user(id) ON DELETE CASCADE,
    type       TEXT NOT NULL CHECK (type IN ('stock', 'fund')),
    symbol     TEXT NOT NULL,
    name       TEXT NOT NULL DEFAULT '',
    market     TEXT,
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    UNIQUE (user_id, type, symbol)
);
CREATE INDEX IF NOT EXISTS idx_watchlist_item_user_type ON watchlist_item(user_id, type);

-- 三期：自动化任务（正式 schema，取代二期占位表）
CREATE TABLE IF NOT EXISTS automation_task (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id       INTEGER NOT NULL REFERENCES user(id) ON DELETE CASCADE,
    name          TEXT NOT NULL,
    description   TEXT NOT NULL DEFAULT '',
    task_type     TEXT NOT NULL CHECK (task_type IN (
                      'W1_WATCH_TIME',
                      'W2_WATCH_REASON',
                      'W3_CONDITION',
                      'W4_PORTFOLIO_REVIEW',
                      'W5_INDUSTRY_CHAIN',
                      'W6_SCHEDULED_REPORT'
                  )),
    schedule_type TEXT NOT NULL CHECK (schedule_type IN ('cron', 'interval', 'daily')),
    schedule_value TEXT NOT NULL,
    symbols       TEXT NOT NULL DEFAULT '[]',
    enabled       INTEGER NOT NULL DEFAULT 1 CHECK (enabled IN (0, 1)),
    created_at    TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_automation_task_user ON automation_task(user_id);

-- 三期：消息通道配置（user_id + channel_type 唯一）
CREATE TABLE IF NOT EXISTS message_channel (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id      INTEGER NOT NULL REFERENCES user(id) ON DELETE CASCADE,
    channel_type TEXT NOT NULL CHECK (channel_type IN ('wechat', 'email', 'telegram')),
    config_json  TEXT NOT NULL DEFAULT '{}',
    enabled      INTEGER NOT NULL DEFAULT 0 CHECK (enabled IN (0, 1)),
    created_at   TEXT NOT NULL DEFAULT (datetime('now')),
    UNIQUE (user_id, channel_type)
);

CREATE TABLE IF NOT EXISTS subscription (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id           INTEGER NOT NULL REFERENCES user(id) ON DELETE CASCADE,
    watchlist_item_id INTEGER REFERENCES watchlist_item(id) ON DELETE CASCADE,
    schedule          TEXT NOT NULL DEFAULT 'daily',
    enabled           INTEGER NOT NULL DEFAULT 1,
    created_at        TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS chat_session (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id    INTEGER NOT NULL REFERENCES user(id) ON DELETE CASCADE,
    job_id     TEXT,
    message    TEXT NOT NULL,
    symbols    TEXT,
    status     TEXT NOT NULL DEFAULT 'pending',
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_chat_session_user_job ON chat_session(user_id, job_id);
"""


def _ensure_data_dir() -> None:
    Path(config.DB_PATH).parent.mkdir(parents=True, exist_ok=True)


def get_conn() -> sqlite3.Connection:
    """返回带 Row factory 与外键约束的 SQLite 连接。"""
    _ensure_data_dir()
    conn = sqlite3.connect(config.DB_PATH, timeout=10)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode = WAL")
    conn.execute("PRAGMA busy_timeout = 5000")
    return conn


_EXPECTED_COLUMNS = {
    "automation_task": {
        "id", "user_id", "name", "description", "task_type",
        "schedule_type", "schedule_value", "symbols", "enabled", "created_at",
    },
    "message_channel": {
        "id", "user_id", "channel_type", "config_json", "enabled", "created_at",
    },
}


def _migrate(conn: sqlite3.Connection) -> None:
    """三期迁移：旧版占位表（config_json/status/channel 等列）与新 schema 不符，
    无生产数据，直接 DROP 后由 SCHEMA 重建。已符合新 schema 的表保留数据。"""
    for table, expected in _EXPECTED_COLUMNS.items():
        rows = conn.execute(f"PRAGMA table_info({table})").fetchall()
        if not rows:
            continue  # 表不存在，由 SCHEMA 创建
        actual = {r[1] for r in rows}
        if not expected.issubset(actual):
            conn.execute(f"DROP TABLE IF EXISTS {table}")


def init_db() -> None:
    """首次启动自动建表（幂等，可重复调用）。"""
    _ensure_data_dir()
    with get_conn() as conn:
        _migrate(conn)
        conn.executescript(SCHEMA)
