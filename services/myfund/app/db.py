# -*- coding: utf-8 -*-
"""存储层：建表 + 连接工具。默认 MySQL，DB_ENGINE=sqlite 可回滚。"""

import json
import logging
import os
import sqlite3
import uuid
from pathlib import Path
from typing import Any, Optional

logger = logging.getLogger(__name__)

from . import config
from .db_engine import (  # noqa: F401
    IntegrityError,
    OperationalError,
    get_mysql_conn,
    mysql_exec_multi,
)
from .schema_mysql import CHAT_JOB_MYSQL_DDL, MYSQL_SCHEMA, MYSQL_TABLES

SCHEMA = """
CREATE TABLE IF NOT EXISTS user (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    username      TEXT NOT NULL UNIQUE,
    password_hash TEXT NOT NULL,
    email         TEXT,
    google_sub    TEXT UNIQUE,
    display_name  TEXT,
    avatar_type   TEXT NOT NULL DEFAULT 'text',
    avatar_text   TEXT,
    avatar_color  TEXT,
    avatar_url    TEXT,
    preferences   TEXT NOT NULL DEFAULT '{}',
    role          TEXT NOT NULL DEFAULT 'user',
    enabled       INTEGER NOT NULL DEFAULT 1 CHECK (enabled IN (0, 1)),
    token_version INTEGER NOT NULL DEFAULT 0,
    created_at    TEXT NOT NULL DEFAULT (datetime('now'))
);
-- 邮箱唯一索引：老数据 email 多为 NULL，部分唯一索引允许多个 NULL 不冲突。
CREATE UNIQUE INDEX IF NOT EXISTS idx_user_email ON user(email) WHERE email IS NOT NULL;

CREATE TABLE IF NOT EXISTS watchlist_group (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id    INTEGER NOT NULL REFERENCES user(id) ON DELETE CASCADE,
    name       TEXT NOT NULL,
    is_default INTEGER NOT NULL DEFAULT 0 CHECK (is_default IN (0, 1)),
    sort       INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    UNIQUE (user_id, name)
);
CREATE INDEX IF NOT EXISTS idx_watchlist_group_user ON watchlist_group(user_id);
CREATE UNIQUE INDEX IF NOT EXISTS idx_watchlist_group_one_default
    ON watchlist_group(user_id) WHERE is_default = 1;

CREATE TABLE IF NOT EXISTS watchlist_item (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id    INTEGER NOT NULL REFERENCES user(id) ON DELETE CASCADE,
    type       TEXT NOT NULL CHECK (type IN ('stock', 'hk', 'us', 'fund')),
    symbol     TEXT NOT NULL,
    name       TEXT NOT NULL DEFAULT '',
    market     TEXT,
    exchange   TEXT,
    group_id   INTEGER REFERENCES watchlist_group(id) ON DELETE CASCADE,
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    UNIQUE (user_id, symbol)
);
CREATE INDEX IF NOT EXISTS idx_watchlist_item_user_type ON watchlist_item(user_id, type);
CREATE INDEX IF NOT EXISTS idx_watchlist_item_group ON watchlist_item(group_id);

CREATE TABLE IF NOT EXISTS security_catalog (
    id       INTEGER PRIMARY KEY AUTOINCREMENT,
    code     TEXT NOT NULL,
    name     TEXT NOT NULL DEFAULT '',
    type     TEXT NOT NULL CHECK (type IN ('stock', 'hk', 'us', 'fund')),
    market   TEXT NOT NULL CHECK (market IN ('CN', 'HK', 'US')),
    exchange TEXT NOT NULL,
    kw       TEXT NOT NULL DEFAULT '',
    UNIQUE (code, type)
);
CREATE INDEX IF NOT EXISTS idx_security_catalog_kw ON security_catalog(kw);

CREATE TABLE IF NOT EXISTS quote_cache (
    symbol     TEXT PRIMARY KEY,
    item_id    INTEGER,
    name       TEXT,
    price      REAL,
    change     REAL,
    change_pct REAL,
    market_cap REAL,
    day_high   REAL,
    day_low    REAL,
    high_52w   REAL,
    low_52w    REAL,
    updated_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_quote_cache_item ON quote_cache(item_id);

-- 策略预设模板：面向前端展示与管理员维护，JSON 字段以 TEXT 存储。
CREATE TABLE IF NOT EXISTS task_template (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    key          TEXT NOT NULL UNIQUE,
    task_type    TEXT NOT NULL,
    category     TEXT NOT NULL DEFAULT 'watch',
    title        TEXT NOT NULL,
    "desc"      TEXT NOT NULL DEFAULT '',
    prompt       TEXT NOT NULL,
    var_defaults TEXT NOT NULL DEFAULT '{}',
    schedule     TEXT NOT NULL DEFAULT '{}',
    enabled      INTEGER NOT NULL DEFAULT 1 CHECK (enabled IN (0, 1)),
    sort_order   INTEGER NOT NULL DEFAULT 0,
    created_by   INTEGER,
    created_at   TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at   TEXT NOT NULL DEFAULT (datetime('now')),
    card_config  TEXT NOT NULL DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS idx_task_template_category_sort
    ON task_template(category, sort_order, key);

-- 分析类子代理 prompt 模板：全局运营配置，派发时按 key 实时读取。
CREATE TABLE IF NOT EXISTS agent_prompt_templates (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    key              TEXT NOT NULL UNIQUE,
    name             TEXT NOT NULL,
    applicable_types TEXT NOT NULL,
    template_body    TEXT NOT NULL,
    enabled          INTEGER NOT NULL DEFAULT 1 CHECK (enabled IN (0, 1)),
    version          INTEGER NOT NULL DEFAULT 1,
    updated_by       INTEGER,
    created_at       TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at       TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_agent_prompt_templates_enabled
    ON agent_prompt_templates(enabled, key);

-- 模型目录：价格单位为点 / 1000 token。
CREATE TABLE IF NOT EXISTS model (
    id                    INTEGER PRIMARY KEY AUTOINCREMENT,
    key                   TEXT NOT NULL UNIQUE,
    name                  TEXT NOT NULL,
    backend               TEXT NOT NULL,
    provider              TEXT NOT NULL,
    base_url              TEXT NOT NULL DEFAULT '',
    api_key               TEXT NOT NULL DEFAULT '',
    timeout_sec           REAL NOT NULL DEFAULT 60,
    max_tokens            INTEGER NULL,
    temperature           REAL NULL,
    top_p                 REAL NULL,
    seed                  INTEGER NULL,
    extra_config          TEXT NOT NULL DEFAULT '{}',
    price_per_1k_input    REAL NOT NULL DEFAULT 1,
    price_per_1k_output   REAL NOT NULL DEFAULT 2,
    thinking_level        TEXT NOT NULL DEFAULT 'high',
    step_reflect          INTEGER NOT NULL DEFAULT 1 CHECK (step_reflect IN (0, 1)),
    enabled               INTEGER NOT NULL DEFAULT 1 CHECK (enabled IN (0, 1)),
    sort_order            INTEGER NOT NULL DEFAULT 0,
    is_default            INTEGER NOT NULL DEFAULT 0 CHECK (is_default IN (0, 1)),
    created_at            TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at            TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_model_enabled_sort ON model(enabled, sort_order, id);

-- 用户点数账户与流水：所有扣减/充值都保留可审计记录。
CREATE TABLE IF NOT EXISTS user_point_account (
    user_id       INTEGER PRIMARY KEY REFERENCES user(id) ON DELETE CASCADE,
    balance       INTEGER NOT NULL DEFAULT 0,
    total_granted INTEGER NOT NULL DEFAULT 0,
    updated_at    TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS user_point_transaction (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id       INTEGER NOT NULL REFERENCES user(id) ON DELETE CASCADE,
    delta         INTEGER NOT NULL,
    type          TEXT NOT NULL CHECK (type IN ('grant', 'consume', 'admin_adjust')),
    model_key     TEXT,
    tokens_input  INTEGER,
    tokens_output INTEGER,
    points        INTEGER,
    ref_id        TEXT,
    note          TEXT,
    created_at    TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_user_point_transaction_user
    ON user_point_transaction(user_id, id);
CREATE INDEX IF NOT EXISTS idx_user_point_transaction_ref
    ON user_point_transaction(user_id, type, ref_id);

-- 投资组合以不可变快照保存持仓事实；portfolio 只保存当前快照指针和乐观锁版本。
CREATE TABLE IF NOT EXISTS portfolio (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id             INTEGER NOT NULL REFERENCES user(id) ON DELETE CASCADE,
    name                TEXT NOT NULL,
    description         TEXT NOT NULL DEFAULT '',
    base_currency       TEXT NOT NULL DEFAULT 'CNY',
    status              TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'archived')),
    version             INTEGER NOT NULL DEFAULT 0,
    current_snapshot_id INTEGER,
    client_request_id   TEXT,
    created_at          TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at          TEXT NOT NULL DEFAULT (datetime('now')),
    UNIQUE (user_id, client_request_id)
);
CREATE INDEX IF NOT EXISTS idx_portfolio_user_status ON portfolio(user_id, status, id);

CREATE TABLE IF NOT EXISTS portfolio_snapshot (
    id                 INTEGER PRIMARY KEY AUTOINCREMENT,
    portfolio_id       INTEGER NOT NULL REFERENCES portfolio(id) ON DELETE CASCADE,
    user_id            INTEGER NOT NULL REFERENCES user(id) ON DELETE CASCADE,
    version            INTEGER NOT NULL,
    request_id         TEXT NOT NULL,
    as_of              TEXT NOT NULL,
    source             TEXT NOT NULL,
    valuation_currency TEXT NOT NULL,
    total_value        TEXT,
    positions_json     TEXT NOT NULL,
    content_hash       TEXT NOT NULL,
    created_at         TEXT NOT NULL DEFAULT (datetime('now')),
    UNIQUE (portfolio_id, version),
    UNIQUE (portfolio_id, request_id)
);
CREATE INDEX IF NOT EXISTS idx_portfolio_snapshot_user
    ON portfolio_snapshot(user_id, portfolio_id, version);

-- 一等策略领域：稳定身份与不可变 revision 分离，不再把 automation_task 当策略本身。
CREATE TABLE IF NOT EXISTS strategy (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id             INTEGER NOT NULL REFERENCES user(id) ON DELETE CASCADE,
    name                TEXT NOT NULL,
    description         TEXT NOT NULL DEFAULT '',
    status              TEXT NOT NULL DEFAULT 'draft' CHECK (status IN (
                            'draft', 'shadow', 'active', 'paused', 'archived'
                        )),
    current_revision_id INTEGER,
    client_request_id   TEXT,
    created_at          TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at          TEXT NOT NULL DEFAULT (datetime('now')),
    UNIQUE (user_id, client_request_id)
);
CREATE INDEX IF NOT EXISTS idx_strategy_user_status ON strategy(user_id, status, id);

CREATE TABLE IF NOT EXISTS strategy_revision (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    strategy_id       INTEGER NOT NULL REFERENCES strategy(id) ON DELETE CASCADE,
    user_id           INTEGER NOT NULL REFERENCES user(id) ON DELETE CASCADE,
    version           INTEGER NOT NULL,
    definition_json   TEXT NOT NULL,
    definition_hash   TEXT NOT NULL,
    state             TEXT NOT NULL DEFAULT 'draft' CHECK (state IN ('draft', 'validated', 'published')),
    based_on_revision_id INTEGER,
    created_by_type   TEXT NOT NULL DEFAULT 'user',
    change_note       TEXT NOT NULL DEFAULT '',
    created_at        TEXT NOT NULL DEFAULT (datetime('now')),
    UNIQUE (strategy_id, version),
    UNIQUE (strategy_id, definition_hash)
);
CREATE INDEX IF NOT EXISTS idx_strategy_revision_user
    ON strategy_revision(user_id, strategy_id, version);

-- 三期：自动化任务（正式 schema，取代二期占位表）
-- 四期：status 状态机 + proposal/clarification JSON + 审批时间
CREATE TABLE IF NOT EXISTS automation_task (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id       INTEGER NOT NULL REFERENCES user(id) ON DELETE CASCADE,
    name          TEXT NOT NULL,
    description   TEXT NOT NULL DEFAULT '',
    task_type     TEXT NOT NULL,
    schedule_type TEXT NOT NULL CHECK (schedule_type IN ('cron', 'interval', 'daily')),
    schedule_value TEXT NOT NULL,
    symbols       TEXT NOT NULL DEFAULT '[]',
    enabled       INTEGER NOT NULL DEFAULT 1 CHECK (enabled IN (0, 1)),
    status        TEXT NOT NULL DEFAULT 'draft' CHECK (status IN (
                      'draft',
                      'pending_approval',
                      'active',
                      'paused',
                      'rejected',
                      'completed',
                      'building',
                      'failed'
                  )),
    proposal      TEXT NOT NULL DEFAULT '{}',
    clarification TEXT NOT NULL DEFAULT '[]',
    timezone      TEXT NOT NULL DEFAULT 'Asia/Shanghai',
    approved_at   TEXT,
    rejected_reason TEXT NOT NULL DEFAULT '',
    prompt        TEXT,
    notify_channel TEXT,
    build_started_at TEXT,
    exec_lease_until TEXT,
    definition    TEXT NOT NULL DEFAULT '{}',
    source        TEXT NOT NULL DEFAULT 'custom',
    template_id   TEXT,
    plugin        TEXT,
    strategy_id   INTEGER,
    strategy_revision_id INTEGER,
    portfolio_id  INTEGER,
    definition_version INTEGER NOT NULL DEFAULT 0,
    created_at    TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_automation_task_user ON automation_task(user_id);
CREATE INDEX IF NOT EXISTS idx_automation_task_strategy
    ON automation_task(strategy_id, strategy_revision_id);

CREATE TABLE IF NOT EXISTS automation_task_version (
    id                   INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id              INTEGER NOT NULL REFERENCES automation_task(id) ON DELETE CASCADE,
    user_id              INTEGER NOT NULL REFERENCES user(id) ON DELETE CASCADE,
    version              INTEGER NOT NULL,
    content_json         TEXT NOT NULL,
    content_hash         TEXT NOT NULL,
    strategy_revision_id INTEGER,
    created_by           TEXT NOT NULL DEFAULT 'system',
    change_note          TEXT NOT NULL DEFAULT '',
    created_at           TEXT NOT NULL DEFAULT (datetime('now')),
    UNIQUE (task_id, version)
);
CREATE INDEX IF NOT EXISTS idx_automation_task_version_user
    ON automation_task_version(user_id, task_id, version);

CREATE TABLE IF NOT EXISTS subagent_registry (
    id                   INTEGER PRIMARY KEY AUTOINCREMENT,
    name                 TEXT NOT NULL UNIQUE,
    display_name         TEXT NOT NULL,
    description          TEXT NOT NULL,
    enabled              INTEGER NOT NULL DEFAULT 1 CHECK (enabled IN (0, 1)),
    agent_type           TEXT NOT NULL DEFAULT 'executor',
    model_alias          TEXT,
    constraint_file      TEXT,
    prompt_override      TEXT,
    tool_whitelist       TEXT NOT NULL DEFAULT '[]',
    tool_groups_override TEXT,
    readonly             INTEGER NOT NULL DEFAULT 1 CHECK (readonly IN (0, 1)),
    max_react_steps      INTEGER NOT NULL DEFAULT 8,
    token_quota          TEXT,
    timeout_seconds      INTEGER NOT NULL DEFAULT 120,
    audit_level          TEXT NOT NULL DEFAULT 'strict' CHECK (audit_level IN ('strict', 'trace', 'summary')),
    fallback_policy      TEXT,
    params_schema        TEXT,
    created_at           TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at           TEXT NOT NULL DEFAULT (datetime('now')),
    version              INTEGER NOT NULL DEFAULT 1
);
CREATE INDEX IF NOT EXISTS idx_subagent_registry_enabled
    ON subagent_registry(enabled, name);

CREATE TABLE IF NOT EXISTS subagent_registry_version (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    subagent_id   INTEGER NOT NULL REFERENCES subagent_registry(id) ON DELETE CASCADE,
    version       INTEGER NOT NULL,
    snapshot_json TEXT NOT NULL,
    content_hash  TEXT NOT NULL,
    created_by    TEXT NOT NULL DEFAULT 'system',
    change_note   TEXT NOT NULL DEFAULT '',
    created_at    TEXT NOT NULL DEFAULT (datetime('now')),
    UNIQUE (subagent_id, version)
);
CREATE INDEX IF NOT EXISTS idx_subagent_registry_version_lookup
    ON subagent_registry_version(subagent_id, version);

CREATE TABLE IF NOT EXISTS strategy_binding (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id             INTEGER NOT NULL REFERENCES user(id) ON DELETE CASCADE,
    strategy_id         INTEGER NOT NULL REFERENCES strategy(id) ON DELETE CASCADE,
    strategy_revision_id INTEGER NOT NULL REFERENCES strategy_revision(id) ON DELETE CASCADE,
    portfolio_id        INTEGER REFERENCES portfolio(id) ON DELETE SET NULL,
    automation_task_id  INTEGER REFERENCES automation_task(id) ON DELETE CASCADE,
    binding_key         TEXT NOT NULL,
    status              TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'paused', 'archived')),
    created_at          TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at          TEXT NOT NULL DEFAULT (datetime('now')),
    UNIQUE (user_id, binding_key),
    UNIQUE (automation_task_id)
);
CREATE INDEX IF NOT EXISTS idx_strategy_binding_strategy
    ON strategy_binding(user_id, strategy_id, status);

CREATE TABLE IF NOT EXISTS automation_run (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id      INTEGER,
    user_id      INTEGER,
    task_name    TEXT,
    status       TEXT NOT NULL CHECK (status IN (
                     'success', 'partial', 'failed', 'running', 'waiting_user',
                     'waiting_proposal', 'confirmed', 'silent'
                 )),
    trigger      TEXT NOT NULL DEFAULT 'schedule',
    started_at   TEXT,
    finished_at  TEXT,
    output_path  TEXT,
    output_name  TEXT,
    error        TEXT,
    warning      TEXT,
    outcome_status TEXT CHECK (outcome_status IN ('success', 'partial', 'emergency')),
    report_quality_score REAL,
    report_quality_band TEXT,
    pending_question TEXT,
    pending_choices  TEXT,
    confirm_answer   TEXT,
    confirmed_at     TEXT,
    pending_proposal TEXT,
    proposal_status  TEXT,
    strategy_id      INTEGER,
    strategy_revision_id INTEGER,
    portfolio_snapshot_id INTEGER,
    strategy_hash    TEXT,
    created_at   TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_automation_run_task ON automation_run(task_id);
CREATE INDEX IF NOT EXISTS idx_automation_run_user ON automation_run(user_id);
CREATE INDEX IF NOT EXISTS idx_automation_run_strategy
    ON automation_run(strategy_id, strategy_revision_id);

-- E2：报告反馈属于运行偏好，不进入任务定义/版本账本。
CREATE TABLE IF NOT EXISTS automation_task_feedback (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id    INTEGER NOT NULL REFERENCES automation_task(id) ON DELETE CASCADE,
    run_id     INTEGER NOT NULL REFERENCES automation_run(id) ON DELETE CASCADE,
    user_id    INTEGER NOT NULL REFERENCES user(id) ON DELETE CASCADE,
    helpful    INTEGER CHECK (helpful IN (0, 1)),
    comment    TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    UNIQUE (user_id, run_id)
);
CREATE INDEX IF NOT EXISTS idx_automation_task_feedback_task
    ON automation_task_feedback(user_id, task_id, id);

CREATE TABLE IF NOT EXISTS strategy_evaluation (
    id                   INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id              INTEGER NOT NULL REFERENCES user(id) ON DELETE CASCADE,
    strategy_id          INTEGER NOT NULL REFERENCES strategy(id) ON DELETE CASCADE,
    strategy_revision_id INTEGER NOT NULL REFERENCES strategy_revision(id) ON DELETE CASCADE,
    run_id               INTEGER NOT NULL REFERENCES automation_run(id) ON DELETE CASCADE,
    horizon              TEXT NOT NULL,
    benchmark            TEXT,
    status               TEXT NOT NULL DEFAULT 'pending' CHECK (status IN (
                             'pending', 'processing', 'completed', 'failed', 'cancelled'
                         )),
    contract_json        TEXT NOT NULL DEFAULT '{}',
    metrics_json         TEXT NOT NULL DEFAULT '{}',
    outcome_json         TEXT NOT NULL DEFAULT '{}',
    evidence_json        TEXT NOT NULL DEFAULT '[]',
    error                TEXT,
    user_rating          INTEGER CHECK (user_rating BETWEEN 1 AND 5),
    user_feedback        TEXT,
    evaluated_at         TEXT,
    created_at           TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at           TEXT NOT NULL DEFAULT (datetime('now')),
    UNIQUE (run_id, horizon)
);
CREATE INDEX IF NOT EXISTS idx_strategy_evaluation_due
    ON strategy_evaluation(user_id, status, id);

CREATE TABLE IF NOT EXISTS automation_confirm (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id    INTEGER,
    run_id     INTEGER,
    question   TEXT,
    answer     TEXT,
    created_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_automation_confirm_task ON automation_confirm(task_id);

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

CREATE TABLE IF NOT EXISTS notification_channel (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id    INTEGER NOT NULL REFERENCES user(id) ON DELETE CASCADE,
    platform   TEXT NOT NULL CHECK (platform IN (
                   'wechat', 'feishu', 'dingtalk', 'email', 'qq'
               )),
    enabled    INTEGER NOT NULL DEFAULT 1 CHECK (enabled IN (0, 1)),
    is_default INTEGER NOT NULL DEFAULT 0 CHECK (is_default IN (0, 1)),
    config     TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at TEXT NOT NULL DEFAULT (datetime('now')),
    UNIQUE (user_id, platform)
);
CREATE INDEX IF NOT EXISTS idx_notification_channel_user ON notification_channel(user_id);

CREATE TABLE IF NOT EXISTS notification_binding (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    channel_id       INTEGER NOT NULL REFERENCES notification_channel(id) ON DELETE CASCADE,
    platform         TEXT NOT NULL,
    platform_user_id TEXT NOT NULL,
    display_name     TEXT NOT NULL DEFAULT '',
    created_at       TEXT NOT NULL DEFAULT (datetime('now')),
    UNIQUE (channel_id, platform_user_id)
);
CREATE INDEX IF NOT EXISTS idx_notification_binding_channel ON notification_binding(channel_id);

CREATE TABLE IF NOT EXISTS notification_outbox (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id       INTEGER NOT NULL REFERENCES user(id) ON DELETE CASCADE,
    channel_id    INTEGER REFERENCES notification_channel(id) ON DELETE SET NULL,
    binding_id    INTEGER REFERENCES notification_binding(id) ON DELETE SET NULL,
    kind          TEXT NOT NULL,
    payload       TEXT NOT NULL DEFAULT '{}',
    status        TEXT NOT NULL DEFAULT 'pending' CHECK (status IN (
                      'pending', 'sent', 'failed', 'expired'
                  )),
    attempt_count INTEGER NOT NULL DEFAULT 0,
    next_attempt_at TEXT,
    max_attempts INTEGER NOT NULL DEFAULT 3,
    backoff_seconds REAL NOT NULL DEFAULT 3,
    idempotency_key TEXT NOT NULL UNIQUE,
    last_error    TEXT,
    created_at    TEXT NOT NULL DEFAULT (datetime('now')),
    sent_at       TEXT
);
CREATE INDEX IF NOT EXISTS idx_notification_outbox_user ON notification_outbox(user_id);
CREATE INDEX IF NOT EXISTS idx_notification_outbox_status ON notification_outbox(status);

CREATE TABLE IF NOT EXISTS subscription (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id           INTEGER NOT NULL REFERENCES user(id) ON DELETE CASCADE,
    watchlist_item_id INTEGER REFERENCES watchlist_item(id) ON DELETE CASCADE,
    schedule          TEXT NOT NULL DEFAULT 'daily',
    enabled           INTEGER NOT NULL DEFAULT 1,
    created_at        TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS chat_session (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    session_uuid   TEXT UNIQUE,
    user_id        INTEGER NOT NULL REFERENCES user(id) ON DELETE CASCADE,
    job_id         TEXT,
    message        TEXT NOT NULL,
    symbols        TEXT,
    status         TEXT NOT NULL DEFAULT 'pending',
    name           TEXT,
    is_pinned      INTEGER NOT NULL DEFAULT 0 CHECK (is_pinned IN (0, 1)),
    is_archived    INTEGER NOT NULL DEFAULT 0 CHECK (is_archived IN (0, 1)),
    updated_at     TEXT NOT NULL DEFAULT (datetime('now')),
    automation_id  INTEGER REFERENCES automation_task(id) ON DELETE SET NULL,
    created_at     TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_chat_session_user_job ON chat_session(user_id, job_id);
CREATE INDEX IF NOT EXISTS idx_chat_session_user_list ON chat_session(user_id, is_archived, is_pinned, updated_at);

CREATE TABLE IF NOT EXISTS chat_message (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id INTEGER NOT NULL REFERENCES chat_session(id) ON DELETE CASCADE,
    role       TEXT NOT NULL CHECK (role IN ('user', 'assistant')),
    content    TEXT NOT NULL,
    events     TEXT,
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_chat_message_session ON chat_message(session_id, id);

CREATE TABLE IF NOT EXISTS chat_job (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id   TEXT NOT NULL,
    job_id       TEXT NOT NULL UNIQUE,
    user_id      INTEGER,
    prompt       TEXT,
    model        TEXT,
    mode         TEXT,
    research_depth TEXT,
    research_context TEXT,
    status       TEXT NOT NULL DEFAULT 'running',
    result       TEXT,
    error        TEXT,
    created_at   TEXT NOT NULL DEFAULT (datetime('now')),
    completed_at TEXT,
    heartbeat_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_chat_job_session ON chat_job(session_id);
CREATE INDEX IF NOT EXISTS idx_chat_job_status ON chat_job(status);

-- H1b：跨会话用户记忆（持仓 / 偏好 / 关注标的 / 风险态度）
CREATE TABLE IF NOT EXISTS user_memory (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id    INTEGER NOT NULL REFERENCES user(id) ON DELETE CASCADE,
    what       TEXT NOT NULL,
    detail     TEXT NOT NULL DEFAULT '',
    source     TEXT,
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at TEXT NOT NULL DEFAULT (datetime('now')),
    UNIQUE (user_id, what)
);
CREATE INDEX IF NOT EXISTS idx_user_memory_user_created
    ON user_memory(user_id, created_at);

-- 自选基金：净值缓存 / 估算缓存 / 估算偏差（二期校准）
CREATE TABLE IF NOT EXISTS fund_nav_cache (
    code       TEXT PRIMARY KEY,
    name       TEXT NOT NULL DEFAULT '',
    nav        REAL,
    nav_date   TEXT,
    unit_nav   REAL,
    accum_nav  REAL,
    change     REAL,
    change_pct REAL,
    ret_3m     REAL,
    ret_6m     REAL,
    ret_12m    REAL,
    updated_at TEXT
);
CREATE TABLE IF NOT EXISTS fund_estimate_cache (
    code            TEXT PRIMARY KEY,
    strategy        TEXT,
    nav_prev        REAL,
    est_nav         REAL,
    est_change_pct  REAL,
    est_time        TEXT,
    breakdown_json  TEXT NOT NULL DEFAULT '{}',
    alpha           REAL,
    confidence      REAL,
    bias            REAL,
    bias_n          INTEGER,
    updated_at      TEXT
);
CREATE TABLE IF NOT EXISTS fund_estimate_error (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    code        TEXT NOT NULL,
    date        TEXT,
    est_pct     REAL,
    actual_pct  REAL,
    err         REAL,
    created_at  TEXT NOT NULL DEFAULT (datetime('now')),
    UNIQUE (code, date)
);
CREATE INDEX IF NOT EXISTS idx_fund_estimate_error_code
    ON fund_estimate_error(code, date);
CREATE UNIQUE INDEX IF NOT EXISTS uq_fund_estimate_error_code_date
    ON fund_estimate_error(code, date);

-- 黄金收盘涨幅缓存：按 (product, trade_date) upsert，不删历史。
CREATE TABLE IF NOT EXISTS gold_close_cache (
    product     TEXT NOT NULL,
    trade_date  TEXT NOT NULL,
    change_pct  REAL NOT NULL,
    updated_at  TEXT,
    PRIMARY KEY (product, trade_date)
);
"""


def _ensure_data_dir() -> None:
    Path(config.DB_PATH).parent.mkdir(parents=True, exist_ok=True)


def is_mysql() -> bool:
    engine = (getattr(config, "DB_ENGINE", None) or "mysql").strip().lower()
    return engine == "mysql"


class _ClosingSqliteConnection(sqlite3.Connection):
    """Commit/rollback and close when used as a context manager.

    ``sqlite3.Connection.__exit__`` only completes the transaction; it does not
    close the file descriptor.  The application consistently uses
    ``with get_conn()`` as an ownership boundary, so mirror the MySQL wrapper's
    close-on-exit behaviour for SQLite as well.
    """

    def __exit__(self, exc_type, exc, tb):
        try:
            return super().__exit__(exc_type, exc, tb)
        finally:
            self.close()


def _is_mysql_conn(conn) -> bool:
    """当前连接是否 MySQL 包装。内存 sqlite 回归在 DB_ENGINE=mysql 下仍走 SQLite DDL。"""
    return hasattr(conn, "executescript_native")


def get_conn():
    """返回 sqlite3 兼容连接；``with`` 退出时提交/回滚并释放连接。"""
    if is_mysql():
        return get_mysql_conn(config)
    _ensure_data_dir()
    conn = sqlite3.connect(
        config.DB_PATH,
        timeout=10,
        factory=_ClosingSqliteConnection,
    )
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode = WAL")
    conn.execute("PRAGMA busy_timeout = 5000")
    return conn


def table_columns(conn, table: str) -> set[str]:
    """跨引擎列名集合（information_schema / PRAGMA table_info）。"""
    rows = conn.execute(f"PRAGMA table_info({table})").fetchall()
    return {r[1] for r in rows}


_EXPECTED_COLUMNS = {
    "automation_task": {
        "id", "user_id", "name", "description", "task_type",
        "schedule_type", "schedule_value", "symbols", "enabled", "created_at",
        "status", "proposal", "clarification", "timezone", "approved_at",
        "rejected_reason",
    },
    "message_channel": {
        "id", "user_id", "channel_type", "config_json", "enabled", "created_at",
    },
}

# chat_session 有 chat_message 外键，缺列用 ALTER 补，避免 DROP 级联删消息。
_CHAT_SESSION_EXTRA_COLUMNS = {
    "name": "TEXT",
    "is_pinned": "INTEGER NOT NULL DEFAULT 0",
    "is_archived": "INTEGER NOT NULL DEFAULT 0",
    "updated_at": "TEXT",
    "automation_id": "INTEGER",
}

# 模型连接配置：旧库逐列补齐，避免重建 model 表丢失已有模型与计费配置。
_MODEL_EXTRA_COLUMNS = {
    "base_url": "TEXT NOT NULL DEFAULT ''",
    "api_key": "TEXT NOT NULL DEFAULT ''",
    "timeout_sec": "REAL NOT NULL DEFAULT 60",
    "max_tokens": "INTEGER NULL",
    "temperature": "REAL NULL",
    "top_p": "REAL NULL",
    "seed": "INTEGER NULL",
    "extra_config": "TEXT NOT NULL DEFAULT '{}'",
}


def _migrate_chat_session_columns(conn: sqlite3.Connection) -> None:
    """为已有 chat_session 补会话管理列；新库由 SCHEMA 直接建齐。"""
    rows = conn.execute("PRAGMA table_info(chat_session)").fetchall()
    if not rows:
        return
    actual = {r[1] for r in rows}
    for col, decl in _CHAT_SESSION_EXTRA_COLUMNS.items():
        if col not in actual:
            conn.execute(f"ALTER TABLE chat_session ADD COLUMN {col} {decl}")
    conn.execute(
        "UPDATE chat_session SET updated_at = COALESCE(updated_at, created_at, datetime('now')) "
        "WHERE updated_at IS NULL OR updated_at = ''"
    )
    ensure_chat_session_uuid_column(conn)


def _migrate_user_columns(conn: sqlite3.Connection) -> None:
    """为已有 user 表补充角色、资料与启用状态列；新库由 SCHEMA 直接建齐。"""
    rows = conn.execute("PRAGMA table_info(user)").fetchall()
    if not rows:
        return
    cols = {r[1] for r in rows}
    if "role" not in cols:
        conn.execute("ALTER TABLE user ADD COLUMN role TEXT NOT NULL DEFAULT 'user'")
    if "enabled" not in cols:
        conn.execute(
            "ALTER TABLE user ADD COLUMN enabled INTEGER NOT NULL DEFAULT 1"
        )
    extra_columns = {
        "display_name": "TEXT",
        "avatar_type": "TEXT NOT NULL DEFAULT 'text'",
        "avatar_text": "TEXT",
        "avatar_color": "TEXT",
        "avatar_url": "TEXT",
        "preferences": "TEXT NOT NULL DEFAULT '{}'",
        "token_version": "INTEGER NOT NULL DEFAULT 0",
    }
    for name, declaration in extra_columns.items():
        if name not in cols:
            conn.execute(f"ALTER TABLE user ADD COLUMN {name} {declaration}")
            cols.add(name)


def _migrate_model_columns(conn: sqlite3.Connection) -> None:
    """为已有 model 表补充真实 API 连接配置列；新库由 SCHEMA 直接建齐。"""
    rows = conn.execute("PRAGMA table_info(model)").fetchall()
    if not rows:
        return
    actual = {r[1] for r in rows}
    for col, decl in _MODEL_EXTRA_COLUMNS.items():
        if col not in actual:
            conn.execute(f"ALTER TABLE model ADD COLUMN {col} {decl}")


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
    _migrate_chat_session_columns(conn)


def _watchlist_item_needs_rebuild(conn: sqlite3.Connection) -> bool:
    """老库 watchlist_item 缺 group_id/exchange，或 type/唯一约束仍是一期定义。"""
    rows = conn.execute("PRAGMA table_info(watchlist_item)").fetchall()
    if not rows:
        return False
    cols = {r[1] for r in rows}
    if "group_id" not in cols or "exchange" not in cols:
        return True
    sql_row = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type='table' AND name='watchlist_item'"
    ).fetchone()
    sql = (sql_row[0] if sql_row else "") or ""
    if "hk" not in sql or "UNIQUE (user_id, type, symbol)" in sql:
        return True
    return False


def _rebuild_watchlist_item(conn: sqlite3.Connection) -> None:
    """重建 watchlist_item：扩 type、加 group_id/exchange、唯一约束改为 (user_id, symbol)。"""
    if is_mysql():
        return
    cols = {r[1] for r in conn.execute("PRAGMA table_info(watchlist_item)").fetchall()}
    select_exchange = "exchange" if "exchange" in cols else "NULL"
    select_group = "group_id" if "group_id" in cols else "NULL"
    conn.execute("PRAGMA foreign_keys = OFF")
    conn.execute(
        """
        CREATE TABLE watchlist_item_new (
            id         INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id    INTEGER NOT NULL REFERENCES user(id) ON DELETE CASCADE,
            type       TEXT NOT NULL CHECK (type IN ('stock', 'hk', 'us', 'fund')),
            symbol     TEXT NOT NULL,
            name       TEXT NOT NULL DEFAULT '',
            market     TEXT,
            exchange   TEXT,
            group_id   INTEGER REFERENCES watchlist_group(id) ON DELETE CASCADE,
            created_at TEXT NOT NULL DEFAULT (datetime('now')),
            UNIQUE (user_id, symbol)
        )
        """
    )
    conn.execute(
        f"""
        INSERT INTO watchlist_item_new
            (id, user_id, type, symbol, name, market, exchange, group_id, created_at)
        SELECT id, user_id, type, symbol, name, market, {select_exchange}, {select_group}, created_at
        FROM watchlist_item
        """
    )
    conn.execute("DROP TABLE watchlist_item")
    conn.execute("ALTER TABLE watchlist_item_new RENAME TO watchlist_item")
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_watchlist_item_user_type ON watchlist_item(user_id, type)"
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_watchlist_item_group ON watchlist_item(group_id)"
    )
    conn.execute("PRAGMA foreign_keys = ON")


def _backfill_watchlist_groups(conn: sqlite3.Connection) -> None:
    """老数据：每用户建默认组，把 group_id 为空的条目归入默认组。"""
    user_ids = [
        r[0]
        for r in conn.execute(
            "SELECT DISTINCT user_id FROM watchlist_item WHERE group_id IS NULL"
        ).fetchall()
    ]
    orphans = [
        r[0]
        for r in conn.execute(
            "SELECT id FROM user WHERE id NOT IN (SELECT user_id FROM watchlist_group)"
            " AND id IN (SELECT DISTINCT user_id FROM watchlist_item)"
        ).fetchall()
    ]
    for uid in sorted(set(user_ids + orphans)):
        row = conn.execute(
            "SELECT id FROM watchlist_group WHERE user_id = ? AND is_default = 1",
            (uid,),
        ).fetchone()
        if row is None:
            cur = conn.execute(
                "INSERT INTO watchlist_group (user_id, name, is_default, sort) "
                "VALUES (?, '默认', 1, 0)",
                (uid,),
            )
            gid = cur.lastrowid
        else:
            gid = row[0]
        conn.execute(
            "UPDATE watchlist_item SET group_id = ? WHERE user_id = ? AND group_id IS NULL",
            (gid, uid),
        )


def _migrate_watchlist(conn: sqlite3.Connection) -> None:
    """自选分组改造：新库走 SCHEMA；老库 ALTER/重建 + 默认组回填。"""
    if _watchlist_item_needs_rebuild(conn):
        _rebuild_watchlist_item(conn)
    else:
        cols = {r[1] for r in conn.execute("PRAGMA table_info(watchlist_item)").fetchall()}
        if cols and "group_id" not in cols:
            conn.execute("ALTER TABLE watchlist_item ADD COLUMN group_id INTEGER")
        if cols and "exchange" not in cols:
            conn.execute("ALTER TABLE watchlist_item ADD COLUMN exchange TEXT")
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_watchlist_item_group ON watchlist_item(group_id)"
        )
    _backfill_watchlist_groups(conn)


def _mysql_drop_all(conn) -> None:
    conn.execute("SET FOREIGN_KEY_CHECKS = 0")
    for table in MYSQL_TABLES:
        conn.execute(f"DROP TABLE IF EXISTS `{table}`")
    conn.execute("SET FOREIGN_KEY_CHECKS = 1")


def _mysql_table_names(conn) -> set[str]:
    return {
        r[0]
        for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table'"
        ).fetchall()
    }


def _mysql_tables_ready(conn) -> bool:
    return set(MYSQL_TABLES).issubset(_mysql_table_names(conn))


def _mysql_legacy_core_ready(conn) -> bool:
    """Whether an old deployment is complete enough for read/write compatibility mode.

    Missing strategy-platform tables are expected during a DBA-first rolling migration.
    Missing the old core tables instead means a wrong/blank database and must remain a
    startup error; swallowing CREATE permission failures in that case would only defer
    the failure to an arbitrary request.
    """
    return {
        "user",
        "model",
        "task_template",
        "automation_task",
        "automation_run",
    }.issubset(_mysql_table_names(conn))


def _mysql_truncate_all(conn) -> None:
    """清数据、保留 schema，并重置 AUTO_INCREMENT。

    默认走一次性 MULTI_STATEMENTS 连接（不进池），把当前表清单 TRUNCATE
    打成一条，避开逐表 RDS RTT；失败则回退到当前连接逐表执行。
    """
    parts = ["SET FOREIGN_KEY_CHECKS=0"]
    parts.extend(f"TRUNCATE TABLE `{t}`" for t in MYSQL_TABLES)
    parts.append("SET FOREIGN_KEY_CHECKS=1")
    try:
        mysql_exec_multi(config, ";".join(parts) + ";")
        return
    except Exception:
        conn.execute("SET FOREIGN_KEY_CHECKS = 0")
        for table in MYSQL_TABLES:
            conn.execute(f"TRUNCATE TABLE `{table}`")
        conn.execute("SET FOREIGN_KEY_CHECKS = 1")


_TEST_RESET_DONE = False
_MYSQL_POST_DONE = False

_chat_job_ensured = False
_chat_job_columns_cache: Optional[set[str]] = None


def _mysql_add_column_if_missing(conn, table: str, column: str, decl: str) -> None:
    cols = table_columns(conn, table)
    if cols and column not in cols:
        try:
            conn.execute(f"ALTER TABLE `{table}` ADD COLUMN `{column}` {decl}")
        except OperationalError as exc:
            # 权限隔离（myfund@% 无 ALTER）：自动补列被 DB 引擎拒绝。
            # 不崩溃（服务自愈优先），提示用 scripts/migrate_schema.py 以 DBA 账号执行。
            code = str(exc)
            if "denied" in code or "1142" in code or "1044" in code:
                logger.warning(
                    "ALTER TABLE %s ADD COLUMN %s 被拒绝（无 DDL 权限），"
                    "schema 变更请用 scripts/migrate_schema.py 以 DBA 账号执行",
                    table,
                    column,
                )
                return
            raise


def _mysql_add_index_if_missing(
    conn,
    table: str,
    index_name: str,
    columns: tuple[str, ...],
    *,
    unique: bool = False,
) -> None:
    available_columns = table_columns(conn, table)
    if not available_columns or not set(columns).issubset(available_columns):
        return
    row = conn.execute(
        "SELECT COUNT(*) AS n FROM INFORMATION_SCHEMA.STATISTICS "
        "WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = ? AND INDEX_NAME = ?",
        (table, index_name),
    ).fetchone()
    count = row["n"] if row is not None and "n" in row.keys() else (row[0] if row else 0)
    if int(count or 0) > 0:
        return
    safe_columns = ", ".join(f"`{name}`" for name in columns)
    kind = "UNIQUE INDEX" if unique else "INDEX"
    try:
        conn.execute(
            f"ALTER TABLE `{table}` ADD {kind} `{index_name}` ({safe_columns})"
        )
    except OperationalError as exc:
        code = str(exc)
        if "denied" in code or "1142" in code or "1044" in code:
            logger.warning(
                "ADD INDEX %s.%s 被拒绝（无 DDL 权限）；请走 DBA schema 迁移",
                table,
                index_name,
            )
            return
        raise


def _mysql_drop_automation_task_type_checks(conn) -> None:
    """移除旧 MySQL task_type 枚举 CHECK；常见标签仍由应用层作为建议提供。"""
    if not table_columns(conn, "automation_task"):
        return
    try:
        rows = conn.execute(
            "SELECT tc.CONSTRAINT_NAME AS constraint_name, "
            "cc.CHECK_CLAUSE AS check_clause "
            "FROM INFORMATION_SCHEMA.TABLE_CONSTRAINTS tc "
            "JOIN INFORMATION_SCHEMA.CHECK_CONSTRAINTS cc "
            "ON cc.CONSTRAINT_SCHEMA = tc.CONSTRAINT_SCHEMA "
            "AND cc.CONSTRAINT_NAME = tc.CONSTRAINT_NAME "
            "WHERE tc.TABLE_SCHEMA = DATABASE() "
            "AND tc.TABLE_NAME = 'automation_task' "
            "AND tc.CONSTRAINT_TYPE = 'CHECK'"
        ).fetchall()
    except Exception:
        logger.warning("读取 automation_task CHECK 约束失败，跳过自动迁移", exc_info=True)
        return
    task_type_checks = []
    for row in rows:
        keys = row.keys() if hasattr(row, "keys") else []
        name = row["constraint_name"] if "constraint_name" in keys else row[0]
        clause = row["check_clause"] if "check_clause" in keys else row[1]
        if "task_type" in str(clause or "").lower():
            task_type_checks.append(str(name or ""))
    if not task_type_checks:
        return

    # MariaDB 把列内联 CHECK 命名为列名，但不支持 DROP CHECK；重新声明列会
    # 原子删除该列的旧内联 CHECK。MySQL 也接受 MODIFY COLUMN。
    try:
        conn.execute(
            "ALTER TABLE `automation_task` "
            "MODIFY COLUMN `task_type` VARCHAR(64) NOT NULL"
        )
        return
    except Exception:
        logger.warning(
            "通过 MODIFY COLUMN 移除 automation_task task_type CHECK 失败，"
            "尝试按约束名删除",
            exc_info=True,
        )

    # MySQL 8 的显式命名 CHECK 使用 DROP CHECK；兼容少数旧 MariaDB 版本的
    # DROP CONSTRAINT。两种都失败时保留启动能力并提示 DBA 手工迁移。
    for name in task_type_checks:
        safe_name = name.replace("`", "``")
        if not safe_name:
            continue
        try:
            conn.execute(f"ALTER TABLE `automation_task` DROP CHECK `{safe_name}`")
            continue
        except Exception:
            pass
        try:
            conn.execute(f"ALTER TABLE `automation_task` DROP CONSTRAINT `{safe_name}`")
        except Exception:
            logger.warning(
                "移除 automation_task task_type CHECK 失败 constraint=%s；"
                "请用 DBA 账号执行 schema 迁移",
                safe_name,
                exc_info=True,
            )


def _migrate_mysql(conn) -> None:
    """幂等：information_schema 判断列，只 ADD COLUMN，不再重建表。"""
    if not table_columns(conn, "chat_session"):
        return
    extras = {
        "chat_session": {
            "name": "TEXT",
            "is_pinned": "TINYINT(1) NOT NULL DEFAULT 0",
            "is_archived": "TINYINT(1) NOT NULL DEFAULT 0",
            "updated_at": "VARCHAR(32) NULL",
            "automation_id": "BIGINT NULL",
        },
        "user": {
            "role": "VARCHAR(32) NOT NULL DEFAULT 'user'",
            "enabled": "TINYINT(1) NOT NULL DEFAULT 1",
            "display_name": "TEXT",
            "avatar_type": "VARCHAR(32) NOT NULL DEFAULT 'text'",
            "avatar_text": "TEXT",
            "avatar_color": "TEXT",
            "avatar_url": "TEXT",
            "preferences": "VARCHAR(8192) NOT NULL DEFAULT '{}'",
            "token_version": "INT NOT NULL DEFAULT 0",
        },
        "model": {
            "base_url": "TEXT NOT NULL",
            "api_key": "TEXT NOT NULL",
            "timeout_sec": "DOUBLE NOT NULL DEFAULT 60",
            "max_tokens": "INT NULL",
            "temperature": "DOUBLE NULL",
            "top_p": "DOUBLE NULL",
            "seed": "BIGINT NULL",
            "extra_config": "VARCHAR(8192) NOT NULL DEFAULT '{}'",
        },
        "task_template": {
            "card_config": "VARCHAR(8192) NOT NULL DEFAULT '{}'",
        },
        "automation_task": {
            "prompt": "TEXT",
            "notify_channel": "TEXT",
            "build_started_at": "VARCHAR(32) NULL",
            "exec_lease_until": "DATETIME NULL",
            "definition": "LONGTEXT NULL",
            "source": "VARCHAR(64) NOT NULL DEFAULT 'custom'",
            "template_id": "VARCHAR(64) NULL",
            "plugin": "VARCHAR(128) NULL",
            "strategy_id": "BIGINT NULL",
            "strategy_revision_id": "BIGINT NULL",
            "portfolio_id": "BIGINT NULL",
            "definition_version": "BIGINT NOT NULL DEFAULT 0",
        },
        "automation_run": {
            "task_name": "TEXT",
            "pending_question": "TEXT",
            "pending_choices": "TEXT",
            "confirm_answer": "TEXT",
            "confirmed_at": "VARCHAR(32) NULL",
            "pending_proposal": "TEXT",
            "proposal_status": "TEXT",
            "warning": "TEXT NULL",
            "outcome_status": "VARCHAR(16) NULL",
            "report_quality_score": "DOUBLE NULL",
            "report_quality_band": "VARCHAR(16) NULL",
            "strategy_id": "BIGINT NULL",
            "strategy_revision_id": "BIGINT NULL",
            "portfolio_snapshot_id": "BIGINT NULL",
            "strategy_hash": "CHAR(64) NULL",
        },
        "notification_channel": {
            "is_default": "TINYINT(1) NOT NULL DEFAULT 0",
        },
        "notification_outbox": {
            "next_attempt_at": "DATETIME NULL",
            "max_attempts": "INT NOT NULL DEFAULT 3",
            "backoff_seconds": "DOUBLE NOT NULL DEFAULT 3",
            "idempotency_key": "VARCHAR(128) NULL",
        },
        "fund_estimate_cache": {
            "bias": "DOUBLE NULL",
            "bias_n": "INT NULL",
        },
        "watchlist_item": {
            "group_id": "BIGINT NULL",
            "exchange": "VARCHAR(32) NULL",
        },
        "chat_job": {
            "user_id": "BIGINT NULL",
        },
    }
    for table, cols in extras.items():
        if not table_columns(conn, table):
            continue
        for name, decl in cols.items():
            _mysql_add_column_if_missing(conn, table, name, decl)
    _mysql_add_index_if_missing(
        conn,
        "automation_task",
        "idx_automation_task_strategy",
        ("strategy_id", "strategy_revision_id"),
    )
    _mysql_add_index_if_missing(
        conn,
        "automation_run",
        "idx_automation_run_strategy",
        ("strategy_id", "strategy_revision_id"),
    )
    if "idempotency_key" in table_columns(conn, "notification_outbox"):
        conn.execute(
            "UPDATE notification_outbox "
            "SET idempotency_key = CONCAT('legacy-', id) "
            "WHERE idempotency_key IS NULL OR idempotency_key = ''"
        )
        _mysql_add_index_if_missing(
            conn,
            "notification_outbox",
            "uq_notification_outbox_idempotency",
            ("idempotency_key",),
            unique=True,
        )
    _mysql_drop_automation_task_type_checks(conn)
    ensure_automation_run_warning_column(conn)
    conn.execute(
        "UPDATE chat_session SET updated_at = COALESCE(updated_at, created_at, NOW()) "
        "WHERE updated_at IS NULL OR updated_at = ''"
    )
    ensure_chat_session_uuid_column(conn)


# TRUNCATE/DROP 只允许作用在测试库上（P0 事故防护：2026-08-31 cursor 裸跑
# pytest 直连生产库 myfund 被清空）。生产库名（myfund / fin-data 等）一律拒绝。
_TEST_DB_NAMES = {"myfund_test", "myfund_test_local"}


def _assert_reset_target_is_test_db() -> None:
    """MYFUND_TEST_RESET=1 触发 TRUNCATE/DROP 前校验目标库是测试库。

    防止测试套件经环境变量串扰直连生产库时把 24 表清空。
    允许：白名单测试库名，或以 _test / test_ 结尾/开头的库名。
    拒绝：生产库名（myfund 等）。
    """
    db_name = (getattr(config, "MYFUND_DB_NAME", "") or "").strip().lower()
    if not db_name:
        raise RuntimeError(
            "MYFUND_TEST_RESET=1 但无法解析目标库名，拒绝 TRUNCATE/DROP"
        )
    if db_name in _TEST_DB_NAMES:
        return
    if db_name.endswith("_test") or db_name.startswith("test_"):
        return
    raise RuntimeError(
        f"MYFUND_TEST_RESET=1 的目标库 {db_name!r} 不是测试库，"
        "拒绝 TRUNCATE/DROP（防止误清生产库）"
    )


def init_db() -> None:
    """首次启动自动建表（幂等，可重复调用）。

    MySQL：CREATE TABLE IF NOT EXISTS + information_schema 补列。
    MYFUND_TEST_RESET=1：缺表才建；已存在则只 TRUNCATE 清数据（不 DROP）。
    SQLite：保留原 SCHEMA / 重建表迁移，供回滚。
    """
    if is_mysql():
        global _TEST_RESET_DONE, _MYSQL_POST_DONE, _chat_job_ensured, _chat_job_columns_cache
        with get_conn() as conn:
            reset = os.getenv("MYFUND_TEST_RESET", "").strip().lower() in {
                "1",
                "true",
                "yes",
            }
            if reset and not _TEST_RESET_DONE:
                _assert_reset_target_is_test_db()
                if _mysql_tables_ready(conn):
                    _mysql_truncate_all(conn)
                else:
                    _mysql_drop_all(conn)
                    if hasattr(conn, "executescript_native"):
                        conn.executescript_native(MYSQL_SCHEMA)
                    else:
                        conn.executescript(MYSQL_SCHEMA)
                _TEST_RESET_DONE = True
                _MYSQL_POST_DONE = False
                _chat_job_ensured = False
                _chat_job_columns_cache = None
            elif not _mysql_tables_ready(conn):
                try:
                    if hasattr(conn, "executescript_native"):
                        conn.executescript_native(MYSQL_SCHEMA)
                    else:
                        conn.executescript(MYSQL_SCHEMA)
                    _MYSQL_POST_DONE = False
                    _chat_job_ensured = False
                    _chat_job_columns_cache = None
                except OperationalError as exc:
                    code = str(exc).lower()
                    if "denied" not in code and "1142" not in code and "1044" not in code:
                        raise
                    if not _mysql_legacy_core_ready(conn):
                        raise
                    # 生产服务账号按设计没有 CREATE/ALTER 权限。允许旧 API 在
                    # DBA-first 滚动迁移前继续启动；新领域 API 会明确返回 503。
                    logger.warning(
                        "MySQL schema 不完整且服务账号无 DDL 权限；"
                        "请先运行 scripts/migrate_schema.py，旧功能保持可用",
                        exc_info=True,
                    )
            # 测试重置：schema 已是当前 DDL，跳过 information_schema 补列；
            # 同进程后续 init_db 不再 migrate/seed（模块间由子进程隔离）。
            if not _MYSQL_POST_DONE:
                # _migrate_mysql 幂等补列（information_schema 判断）；reset 时也跑，
                # 兼容「常驻旧测试库 IF NOT EXISTS 未重建」导致的新列缺失。
                _migrate_mysql(conn)
                if not reset:
                    _backfill_watchlist_groups(conn)
                    _ensure_point_tx_unique(conn)
                from .templates import seed_default_templates

                seed_default_templates(conn)
                from .models import seed_default_models

                seed_default_models(conn)
                try:
                    from .agent_prompt_templates import (
                        seed_default_agent_prompt_templates,
                    )

                    seed_default_agent_prompt_templates(conn)
                except Exception:
                    logger.warning(
                        "agent prompt template table unavailable; legacy prompts remain active",
                        exc_info=True,
                    )
                try:
                    from .subagent_registry import seed_builtin_subagents

                    seed_builtin_subagents(conn)
                except Exception:
                    logger.warning(
                        "subagent registry unavailable; runtime will use builtin fallback",
                        exc_info=True,
                    )
                _MYSQL_POST_DONE = True
            ensure_chat_job_table(conn, _force=True)
            ensure_chat_session_uuid_column(conn)
            from .maintenance import ensure_app_settings_table

            ensure_app_settings_table(conn)
            try:
                from .automation_config import ensure_automation_config_table

                ensure_automation_config_table(conn)
            except Exception:
                logger.warning(
                    "automation_config table unavailable; DB defaults remain optional",
                    exc_info=True,
                )
            try:
                from .chat_gate_config import ensure_chat_gate_config_tables

                ensure_chat_gate_config_tables(conn)
            except Exception:
                logger.warning(
                    "chat gate config tables unavailable; runtime will use env/defaults",
                    exc_info=True,
                )
        return

    _ensure_data_dir()
    with get_conn() as conn:
        _migrate(conn)
        _migrate_watchlist_item_columns(conn)
        _migrate_user_columns(conn)
        _migrate_model_columns(conn)
        conn.executescript(SCHEMA)
        _ensure_user_memory_table(conn)
        ensure_chat_job_table(conn, _force=True)
        ensure_chat_session_uuid_column(conn)
        from .maintenance import ensure_app_settings_table

        ensure_app_settings_table(conn)
        try:
            from .automation_config import ensure_automation_config_table

            ensure_automation_config_table(conn)
        except Exception:
            logger.warning(
                "automation_config table unavailable; DB defaults remain optional",
                exc_info=True,
            )
        try:
            from .chat_gate_config import ensure_chat_gate_config_tables

            ensure_chat_gate_config_tables(conn)
        except Exception:
            logger.warning(
                "chat gate config tables unavailable; runtime will use env/defaults",
                exc_info=True,
            )
        _ensure_fund_cache_tables(conn)
        _migrate_fund_estimate_columns(conn)
        _backfill_watchlist_groups(conn)
        _migrate_automation_runtime(conn)
        _migrate_notification_tables(conn)
        _migrate_task_template_card_config(conn)
        _rebuild_automation_task_if_type_stale(conn)
        _ensure_point_tx_unique(conn)
        from .templates import seed_default_templates

        seed_default_templates(conn)
        from .models import seed_default_models

        seed_default_models(conn)
        from .agent_prompt_templates import seed_default_agent_prompt_templates

        seed_default_agent_prompt_templates(conn)
        from .subagent_registry import seed_builtin_subagents

        seed_builtin_subagents(conn)


_AUTOMATION_RUN_CONFIRM_COLUMNS = {
    "pending_question": "TEXT",
    "pending_choices": "TEXT",
    "confirm_answer": "TEXT",
    "confirmed_at": "TEXT",
    "pending_proposal": "TEXT",
    "proposal_status": "TEXT",
    "warning": "TEXT",
}

_AUTOMATION_TASK_TYPES_SQL = "task_type TEXT NOT NULL"

_AUTOMATION_TASK_STATUSES_SQL = (
    "status TEXT NOT NULL DEFAULT 'draft' CHECK (status IN ("
    "'draft', 'pending_approval', 'active', 'paused', "
    "'rejected', 'completed', 'building', 'failed'))"
)

_AUTOMATION_RUN_STATUSES_SQL = (
    "status TEXT NOT NULL CHECK (status IN ("
    "'success', 'partial', 'failed', 'running', 'waiting_user', "
    "'waiting_proposal', 'confirmed', 'silent'))"
)


def _rebuild_automation_task_if_status_stale(conn: sqlite3.Connection) -> None:
    """SQLite 无法 ALTER CHECK：老库缺 building / failed 时重建 automation_task。"""
    if _is_mysql_conn(conn):
        return
    sql_row = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type='table' AND name='automation_task'"
    ).fetchone()
    sql = (sql_row[0] if sql_row else "") or ""
    if "building" in sql and "'failed'" in sql:
        return
    cols = {
        r[1] for r in conn.execute("PRAGMA table_info(automation_task)").fetchall()
    }
    if not cols or "status" not in cols:
        return

    def src(name: str, fallback: str = "NULL") -> str:
        return name if name in cols else fallback

    conn.execute("PRAGMA foreign_keys = OFF")
    conn.execute(
        f"""
        CREATE TABLE automation_task_new (
            id            INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id       INTEGER NOT NULL REFERENCES user(id) ON DELETE CASCADE,
            name          TEXT NOT NULL,
            description   TEXT NOT NULL DEFAULT '',
            {_AUTOMATION_TASK_TYPES_SQL},
            schedule_type TEXT NOT NULL,
            schedule_value TEXT NOT NULL,
            symbols       TEXT NOT NULL DEFAULT '[]',
            enabled       INTEGER NOT NULL DEFAULT 1 CHECK (enabled IN (0, 1)),
            {_AUTOMATION_TASK_STATUSES_SQL},
            proposal      TEXT NOT NULL DEFAULT '{{}}',
            clarification TEXT NOT NULL DEFAULT '[]',
            timezone      TEXT NOT NULL DEFAULT 'Asia/Shanghai',
            approved_at   TEXT,
            rejected_reason TEXT NOT NULL DEFAULT '',
            prompt        TEXT,
            notify_channel TEXT,
            build_started_at TEXT,
            exec_lease_until TEXT,
            definition    TEXT NOT NULL DEFAULT '{{}}',
            source        TEXT NOT NULL DEFAULT 'custom',
            template_id   TEXT,
            plugin        TEXT,
            strategy_id   INTEGER,
            strategy_revision_id INTEGER,
            portfolio_id  INTEGER,
            definition_version INTEGER NOT NULL DEFAULT 0,
            created_at    TEXT NOT NULL DEFAULT (datetime('now'))
        )
        """
    )
    conn.execute(
        f"""
        INSERT INTO automation_task_new (
            id, user_id, name, description, task_type, schedule_type,
            schedule_value, symbols, enabled, status, proposal, clarification,
            timezone, approved_at, rejected_reason, prompt, notify_channel,
            build_started_at, exec_lease_until, definition, source,
            template_id, plugin, strategy_id, strategy_revision_id,
            portfolio_id, definition_version, created_at
        )
        SELECT
            id, {src("user_id")}, {src("name")}, {src("description", "''")},
            {src("task_type")}, {src("schedule_type")}, {src("schedule_value")},
            {src("symbols", "'[]'")}, {src("enabled", "1")},
            status, {src("proposal", "'{{}}'")}, {src("clarification", "'[]'")},
            COALESCE({src("timezone", "'Asia/Shanghai'")}, 'Asia/Shanghai'),
            {src("approved_at")},
            COALESCE({src("rejected_reason", "''")}, ''),
            {src("prompt")}, {src("notify_channel")},
            {src("build_started_at")}, {src("exec_lease_until")},
            COALESCE({src("definition", "'{{}}'")}, '{{}}'),
            COALESCE({src("source", "'custom'")}, 'custom'),
            {src("template_id")}, {src("plugin")},
            {src("strategy_id")}, {src("strategy_revision_id")},
            {src("portfolio_id")},
            COALESCE({src("definition_version", "0")}, 0),
            COALESCE({src("created_at", "datetime('now')")}, datetime('now'))
        FROM automation_task
        """
    )
    conn.execute("DROP TABLE automation_task")
    conn.execute("ALTER TABLE automation_task_new RENAME TO automation_task")
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_automation_task_user ON automation_task(user_id)"
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_automation_task_strategy "
        "ON automation_task(strategy_id, strategy_revision_id)"
    )
    conn.execute("PRAGMA foreign_keys = ON")


def _migrate_task_template_card_config(conn: sqlite3.Connection) -> None:
    """幂等：老库 task_template 补 card_config JSON 列。"""
    cols = {r[1] for r in conn.execute("PRAGMA table_info(task_template)").fetchall()}
    if cols and "card_config" not in cols:
        conn.execute(
            "ALTER TABLE task_template ADD COLUMN card_config TEXT NOT NULL DEFAULT '{}'"
        )


def _rebuild_automation_task_if_type_stale(conn: sqlite3.Connection) -> None:
    """SQLite 无法 ALTER CHECK：老库仍限制 task_type 枚举时重建。"""
    if _is_mysql_conn(conn):
        return
    sql_row = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type='table' AND name='automation_task'"
    ).fetchone()
    sql = (sql_row[0] if sql_row else "") or ""
    if "task_type in" not in sql.lower():
        return
    cols = {
        r[1] for r in conn.execute("PRAGMA table_info(automation_task)").fetchall()
    }
    if not cols or "task_type" not in cols:
        return

    def src(name: str, fallback: str = "NULL") -> str:
        return name if name in cols else fallback

    conn.execute("PRAGMA foreign_keys = OFF")
    conn.execute(
        f"""
        CREATE TABLE automation_task_new (
            id            INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id       INTEGER NOT NULL REFERENCES user(id) ON DELETE CASCADE,
            name          TEXT NOT NULL,
            description   TEXT NOT NULL DEFAULT '',
            {_AUTOMATION_TASK_TYPES_SQL},
            schedule_type TEXT NOT NULL,
            schedule_value TEXT NOT NULL,
            symbols       TEXT NOT NULL DEFAULT '[]',
            enabled       INTEGER NOT NULL DEFAULT 1 CHECK (enabled IN (0, 1)),
            {_AUTOMATION_TASK_STATUSES_SQL},
            proposal      TEXT NOT NULL DEFAULT '{{}}',
            clarification TEXT NOT NULL DEFAULT '[]',
            timezone      TEXT NOT NULL DEFAULT 'Asia/Shanghai',
            approved_at   TEXT,
            rejected_reason TEXT NOT NULL DEFAULT '',
            prompt        TEXT,
            notify_channel TEXT,
            build_started_at TEXT,
            exec_lease_until TEXT,
            definition    TEXT NOT NULL DEFAULT '{{}}',
            source        TEXT NOT NULL DEFAULT 'custom',
            template_id   TEXT,
            plugin        TEXT,
            strategy_id   INTEGER,
            strategy_revision_id INTEGER,
            portfolio_id  INTEGER,
            definition_version INTEGER NOT NULL DEFAULT 0,
            created_at    TEXT NOT NULL DEFAULT (datetime('now'))
        )
        """
    )
    conn.execute(
        f"""
        INSERT INTO automation_task_new (
            id, user_id, name, description, task_type, schedule_type,
            schedule_value, symbols, enabled, status, proposal, clarification,
            timezone, approved_at, rejected_reason, prompt, notify_channel,
            build_started_at, exec_lease_until, definition, source,
            template_id, plugin, strategy_id, strategy_revision_id,
            portfolio_id, definition_version, created_at
        )
        SELECT
            id, {src("user_id")}, {src("name")}, {src("description", "''")},
            {src("task_type")}, {src("schedule_type")}, {src("schedule_value")},
            {src("symbols", "'[]'")}, {src("enabled", "1")},
            status, {src("proposal", "'{{}}'")}, {src("clarification", "'[]'")},
            COALESCE({src("timezone", "'Asia/Shanghai'")}, 'Asia/Shanghai'),
            {src("approved_at")},
            COALESCE({src("rejected_reason", "''")}, ''),
            {src("prompt")}, {src("notify_channel")},
            {src("build_started_at")}, {src("exec_lease_until")},
            COALESCE({src("definition", "'{{}}'")}, '{{}}'),
            COALESCE({src("source", "'custom'")}, 'custom'),
            {src("template_id")}, {src("plugin")},
            {src("strategy_id")}, {src("strategy_revision_id")},
            {src("portfolio_id")},
            COALESCE({src("definition_version", "0")}, 0),
            COALESCE({src("created_at", "datetime('now')")}, datetime('now'))
        FROM automation_task
        """
    )
    conn.execute("DROP TABLE automation_task")
    conn.execute("ALTER TABLE automation_task_new RENAME TO automation_task")
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_automation_task_user ON automation_task(user_id)"
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_automation_task_strategy "
        "ON automation_task(strategy_id, strategy_revision_id)"
    )
    conn.execute("PRAGMA foreign_keys = ON")


def ensure_automation_run_warning_column(conn) -> bool:
    """幂等：automation_run 补 warning TEXT NULL。

    MySQL 查 INFORMATION_SCHEMA.COLUMNS 后 ALTER；SQLite 用 PRAGMA table_info。
    已存在返回 False，新加返回 True。表不存在则跳过。
    """
    if _is_mysql_conn(conn):
        row = conn.execute(
            "SELECT COUNT(*) AS n FROM INFORMATION_SCHEMA.COLUMNS "
            "WHERE TABLE_SCHEMA = DATABASE() "
            "AND TABLE_NAME = 'automation_run' AND COLUMN_NAME = 'warning'"
        ).fetchone()
        n = 0
        if row is not None:
            n = row["n"] if hasattr(row, "keys") and "n" in row.keys() else row[0]
        if int(n or 0) > 0:
            return False
        tables = conn.execute(
            "SELECT COUNT(*) AS n FROM INFORMATION_SCHEMA.TABLES "
            "WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'automation_run'"
        ).fetchone()
        tn = 0
        if tables is not None:
            tn = (
                tables["n"]
                if hasattr(tables, "keys") and "n" in tables.keys()
                else tables[0]
            )
        if int(tn or 0) == 0:
            return False
        conn.execute("ALTER TABLE automation_run ADD COLUMN warning TEXT NULL")
        return True
    cols = {r[1] for r in conn.execute("PRAGMA table_info(automation_run)").fetchall()}
    if not cols or "warning" in cols:
        return False
    conn.execute("ALTER TABLE automation_run ADD COLUMN warning TEXT")
    return True


def _migrate_automation_runtime(conn: sqlite3.Connection) -> None:
    """幂等：老库 automation_task 补 prompt / notify_channel；扩 status CHECK
    （building / failed）；automation_run 补 task_name / 确认列 / warning；建 automation_confirm。

    不把这些列放进 _EXPECTED_COLUMNS，避免缺列时 DROP 整表丢数据。
    """
    rows = conn.execute("PRAGMA table_info(automation_task)").fetchall()
    cols = {r[1] for r in rows}
    if cols and "prompt" not in cols:
        conn.execute("ALTER TABLE automation_task ADD COLUMN prompt TEXT")
    if cols and "notify_channel" not in cols:
        conn.execute("ALTER TABLE automation_task ADD COLUMN notify_channel TEXT")
    if cols:
        _rebuild_automation_task_if_status_stale(conn)
    cols = {r[1] for r in conn.execute("PRAGMA table_info(automation_task)").fetchall()}
    if cols and "build_started_at" not in cols:
        conn.execute("ALTER TABLE automation_task ADD COLUMN build_started_at TEXT")
    cols = {r[1] for r in conn.execute("PRAGMA table_info(automation_task)").fetchall()}
    if cols and "exec_lease_until" not in cols:
        conn.execute("ALTER TABLE automation_task ADD COLUMN exec_lease_until TEXT")
    task_draft_columns = {
        "definition": "TEXT NOT NULL DEFAULT '{}'",
        "source": "TEXT NOT NULL DEFAULT 'custom'",
        "template_id": "TEXT",
        "plugin": "TEXT",
        "strategy_id": "INTEGER",
        "strategy_revision_id": "INTEGER",
        "portfolio_id": "INTEGER",
        "definition_version": "INTEGER NOT NULL DEFAULT 0",
    }
    cols = {r[1] for r in conn.execute("PRAGMA table_info(automation_task)").fetchall()}
    for name, declaration in task_draft_columns.items():
        if cols and name not in cols:
            conn.execute(
                f"ALTER TABLE automation_task ADD COLUMN {name} {declaration}"
            )
            cols.add(name)
    run_cols = {
        r[1] for r in conn.execute("PRAGMA table_info(automation_run)").fetchall()
    }
    if run_cols and "task_name" not in run_cols:
        conn.execute("ALTER TABLE automation_run ADD COLUMN task_name TEXT")
        run_cols.add("task_name")
    for col, decl in _AUTOMATION_RUN_CONFIRM_COLUMNS.items():
        if run_cols and col not in run_cols:
            conn.execute(f"ALTER TABLE automation_run ADD COLUMN {col} {decl}")
            run_cols.add(col)
    run_identity_columns = {
        "strategy_id": "INTEGER",
        "strategy_revision_id": "INTEGER",
        "portfolio_snapshot_id": "INTEGER",
        "strategy_hash": "TEXT",
    }
    for col, decl in run_identity_columns.items():
        if run_cols and col not in run_cols:
            conn.execute(f"ALTER TABLE automation_run ADD COLUMN {col} {decl}")
            run_cols.add(col)
    run_outcome_columns = {
        "outcome_status": "TEXT",
        "report_quality_score": "REAL",
        "report_quality_band": "TEXT",
    }
    for col, decl in run_outcome_columns.items():
        if run_cols and col not in run_cols:
            conn.execute(f"ALTER TABLE automation_run ADD COLUMN {col} {decl}")
            run_cols.add(col)
    if ensure_automation_run_warning_column(conn):
        run_cols.add("warning")
    if run_cols:
        _rebuild_automation_run_if_status_stale(conn)
    conn.execute(
        "CREATE TABLE IF NOT EXISTS automation_confirm ("
        "id INTEGER PRIMARY KEY AUTOINCREMENT, "
        "task_id INTEGER, run_id INTEGER, question TEXT, answer TEXT, created_at TEXT)"
    )
    _relax_automation_confirm_run_id(conn)
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_automation_run_task ON automation_run(task_id)"
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_automation_run_user ON automation_run(user_id)"
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_automation_task_strategy "
        "ON automation_task(strategy_id, strategy_revision_id)"
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_automation_run_strategy "
        "ON automation_run(strategy_id, strategy_revision_id)"
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_automation_confirm_task ON automation_confirm(task_id)"
    )


def _relax_automation_confirm_run_id(conn: sqlite3.Connection) -> None:
    """幂等：若旧库 automation_confirm.run_id 为 NOT NULL，重建为可空（补充信息无 run）。"""
    if _is_mysql_conn(conn):
        return
    info = conn.execute("PRAGMA table_info(automation_confirm)").fetchall()
    if not info:
        return
    run_col = next((r for r in info if r[1] == "run_id"), None)
    if run_col is None or int(run_col[3] or 0) == 0:
        return
    conn.execute("PRAGMA foreign_keys = OFF")
    conn.execute(
        "CREATE TABLE automation_confirm_new ("
        "id INTEGER PRIMARY KEY AUTOINCREMENT, "
        "task_id INTEGER, run_id INTEGER, question TEXT, answer TEXT, created_at TEXT)"
    )
    conn.execute(
        "INSERT INTO automation_confirm_new "
        "(id, task_id, run_id, question, answer, created_at) "
        "SELECT id, task_id, run_id, question, answer, created_at FROM automation_confirm"
    )
    conn.execute("DROP TABLE automation_confirm")
    conn.execute("ALTER TABLE automation_confirm_new RENAME TO automation_confirm")
    conn.execute("PRAGMA foreign_keys = ON")


def _rebuild_automation_run_if_status_stale(conn: sqlite3.Connection) -> None:
    """SQLite 无法 ALTER CHECK：老库缺运行终态时重建。"""
    if _is_mysql_conn(conn):
        return
    sql_row = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type='table' AND name='automation_run'"
    ).fetchone()
    sql = (sql_row[0] if sql_row else "") or ""
    if (
        "waiting_user" in sql
        and "waiting_proposal" in sql
        and "silent" in sql
        and "'partial'" in sql
    ):
        return
    cols = {
        r[1] for r in conn.execute("PRAGMA table_info(automation_run)").fetchall()
    }
    if not cols:
        return

    def src(name: str, fallback: str = "NULL") -> str:
        return name if name in cols else fallback

    conn.execute("PRAGMA foreign_keys = OFF")
    conn.execute(
        f"""
        CREATE TABLE automation_run_new (
            id           INTEGER PRIMARY KEY AUTOINCREMENT,
            task_id      INTEGER,
            user_id      INTEGER,
            task_name    TEXT,
            {_AUTOMATION_RUN_STATUSES_SQL},
            trigger      TEXT NOT NULL DEFAULT 'schedule',
            started_at   TEXT,
            finished_at  TEXT,
            output_path  TEXT,
            output_name  TEXT,
            error        TEXT,
            warning      TEXT,
            outcome_status TEXT CHECK (outcome_status IN ('success', 'partial', 'emergency')),
            report_quality_score REAL,
            report_quality_band TEXT,
            pending_question TEXT,
            pending_choices  TEXT,
            confirm_answer   TEXT,
            confirmed_at     TEXT,
            pending_proposal TEXT,
            proposal_status  TEXT,
            strategy_id      INTEGER,
            strategy_revision_id INTEGER,
            portfolio_snapshot_id INTEGER,
            strategy_hash    TEXT,
            created_at   TEXT NOT NULL DEFAULT (datetime('now'))
        )
        """
    )
    conn.execute(
        f"""
        INSERT INTO automation_run_new (
            id, task_id, user_id, task_name, status, trigger,
            started_at, finished_at, output_path, output_name, error, warning,
            outcome_status, report_quality_score, report_quality_band,
            pending_question, pending_choices, confirm_answer, confirmed_at,
            pending_proposal, proposal_status, strategy_id,
            strategy_revision_id, portfolio_snapshot_id, strategy_hash, created_at
        )
        SELECT
            id, {src("task_id")}, {src("user_id")}, {src("task_name")},
            status, {src("trigger", "'schedule'")},
            {src("started_at")}, {src("finished_at")},
            {src("output_path")}, {src("output_name")}, {src("error")},
            {src("warning")},
            {src("outcome_status")}, {src("report_quality_score")},
            {src("report_quality_band")},
            {src("pending_question")}, {src("pending_choices")},
            {src("confirm_answer")}, {src("confirmed_at")},
            {src("pending_proposal")}, {src("proposal_status")},
            {src("strategy_id")}, {src("strategy_revision_id")},
            {src("portfolio_snapshot_id")}, {src("strategy_hash")},
            {src("created_at", "datetime('now')")}
        FROM automation_run
        """
    )
    conn.execute("DROP TABLE automation_run")
    conn.execute("ALTER TABLE automation_run_new RENAME TO automation_run")
    conn.execute("PRAGMA foreign_keys = ON")


_NOTIFICATION_DDL = """
CREATE TABLE IF NOT EXISTS notification_channel (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id    INTEGER NOT NULL REFERENCES user(id) ON DELETE CASCADE,
    platform   TEXT NOT NULL CHECK (platform IN (
                   'wechat', 'feishu', 'dingtalk', 'email', 'qq'
               )),
    enabled    INTEGER NOT NULL DEFAULT 1 CHECK (enabled IN (0, 1)),
    is_default INTEGER NOT NULL DEFAULT 0 CHECK (is_default IN (0, 1)),
    config     TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at TEXT NOT NULL DEFAULT (datetime('now')),
    UNIQUE (user_id, platform)
);
CREATE INDEX IF NOT EXISTS idx_notification_channel_user ON notification_channel(user_id);

CREATE TABLE IF NOT EXISTS notification_binding (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    channel_id       INTEGER NOT NULL REFERENCES notification_channel(id) ON DELETE CASCADE,
    platform         TEXT NOT NULL,
    platform_user_id TEXT NOT NULL,
    display_name     TEXT NOT NULL DEFAULT '',
    created_at       TEXT NOT NULL DEFAULT (datetime('now')),
    UNIQUE (channel_id, platform_user_id)
);
CREATE INDEX IF NOT EXISTS idx_notification_binding_channel ON notification_binding(channel_id);

CREATE TABLE IF NOT EXISTS notification_outbox (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id       INTEGER NOT NULL REFERENCES user(id) ON DELETE CASCADE,
    channel_id    INTEGER REFERENCES notification_channel(id) ON DELETE SET NULL,
    binding_id    INTEGER REFERENCES notification_binding(id) ON DELETE SET NULL,
    kind          TEXT NOT NULL,
    payload       TEXT NOT NULL DEFAULT '{}',
    status        TEXT NOT NULL DEFAULT 'pending' CHECK (status IN (
                      'pending', 'sent', 'failed', 'expired'
                  )),
    attempt_count INTEGER NOT NULL DEFAULT 0,
    next_attempt_at TEXT,
    max_attempts INTEGER NOT NULL DEFAULT 3,
    backoff_seconds REAL NOT NULL DEFAULT 3,
    idempotency_key TEXT NOT NULL UNIQUE,
    last_error    TEXT,
    created_at    TEXT NOT NULL DEFAULT (datetime('now')),
    sent_at       TEXT
);
CREATE INDEX IF NOT EXISTS idx_notification_outbox_user ON notification_outbox(user_id);
CREATE INDEX IF NOT EXISTS idx_notification_outbox_status ON notification_outbox(status);
"""


def _migrate_notification_tables(conn: sqlite3.Connection) -> None:
    """幂等：建 notification tables，并补齐默认渠道与 outbox 重试字段。"""
    conn.executescript(_NOTIFICATION_DDL)
    cols = {
        r[1] for r in conn.execute("PRAGMA table_info(notification_channel)").fetchall()
    }
    if cols and "is_default" not in cols:
        conn.execute(
            "ALTER TABLE notification_channel "
            "ADD COLUMN is_default INTEGER NOT NULL DEFAULT 0"
        )
    outbox_cols = {
        r[1] for r in conn.execute("PRAGMA table_info(notification_outbox)").fetchall()
    }
    outbox_extras = {
        "next_attempt_at": "TEXT",
        "max_attempts": "INTEGER NOT NULL DEFAULT 3",
        "backoff_seconds": "REAL NOT NULL DEFAULT 3",
        "idempotency_key": "TEXT",
    }
    for name, declaration in outbox_extras.items():
        if outbox_cols and name not in outbox_cols:
            conn.execute(
                f"ALTER TABLE notification_outbox ADD COLUMN {name} {declaration}"
            )
    conn.execute(
        "UPDATE notification_outbox SET idempotency_key = 'legacy-' || id "
        "WHERE idempotency_key IS NULL OR idempotency_key = ''"
    )
    conn.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS uq_notification_outbox_idempotency "
        "ON notification_outbox(idempotency_key)"
    )


_USER_MEMORY_DDL = """
CREATE TABLE IF NOT EXISTS user_memory (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id    INTEGER NOT NULL REFERENCES user(id) ON DELETE CASCADE,
    what       TEXT NOT NULL,
    detail     TEXT NOT NULL DEFAULT '',
    source     TEXT,
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at TEXT NOT NULL DEFAULT (datetime('now')),
    UNIQUE (user_id, what)
);
CREATE INDEX IF NOT EXISTS idx_user_memory_user_created
    ON user_memory(user_id, created_at);
"""


def _ensure_user_memory_table(conn: sqlite3.Connection) -> None:
    """幂等：建 user_memory 及 (user_id, created_at) 索引。新库 SCHEMA 已含同表。"""
    if _is_mysql_conn(conn):
        return
    conn.executescript(_USER_MEMORY_DDL)


_CHAT_JOB_SQLITE_DDL = """
CREATE TABLE IF NOT EXISTS chat_job (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id   TEXT NOT NULL,
    job_id       TEXT NOT NULL UNIQUE,
    user_id      INTEGER,
    prompt       TEXT,
    model        TEXT,
    mode         TEXT,
    research_depth TEXT,
    research_context TEXT,
    status       TEXT NOT NULL DEFAULT 'running',
    result       TEXT,
    error        TEXT,
    created_at   TEXT NOT NULL DEFAULT (datetime('now')),
    completed_at TEXT,
    heartbeat_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_chat_job_session ON chat_job(session_id);
CREATE INDEX IF NOT EXISTS idx_chat_job_status ON chat_job(status);
"""


def _chat_job_session_id_is_int(conn) -> bool:
    """chat_job.session_id 是否仍是整型（旧 DDL，需重建）。"""
    cols = table_columns(conn, "chat_job")
    if "session_id" not in cols:
        return False
    rows = conn.execute("PRAGMA table_info(chat_job)").fetchall()
    for row in rows:
        name = row[1] if not isinstance(row, dict) else row.get("name")
        typ = row[2] if not isinstance(row, dict) else row.get("type")
        if str(name) != "session_id":
            continue
        kind = str(typ or "").lower()
        if "char" in kind or kind == "text" or kind.startswith("text("):
            return False
        return kind in {"int", "integer", "bigint", "tinyint", "smallint"} or (
            "int" in kind and "text" not in kind
        )
    return False


def _rebuild_chat_job_table(conn) -> None:
    """DROP + CREATE：session_id 改为 VARCHAR(64) / TEXT。表新建无数据。"""
    conn.execute("DROP TABLE IF EXISTS chat_job")
    if _is_mysql_conn(conn):
        conn.execute(CHAT_JOB_MYSQL_DDL)
        return
    conn.executescript(_CHAT_JOB_SQLITE_DDL)


def ensure_chat_job_table(conn, *, _force: bool = False) -> None:
    """幂等创建 / 重建 chat_job。session_id 存 session_uuid（VARCHAR/TEXT）。

    init_db() 调用后设置进程级缓存，后续 CRUD 热路径跳过重复的
    table_columns / PRAGMA 查询。传入 ``_force=True`` 可绕过缓存
    （仅用于 init_db 本身）。
    """
    global _chat_job_ensured, _chat_job_columns_cache
    if _chat_job_ensured and not _force:
        return
    cols = table_columns(conn, "chat_job")
    if cols and _chat_job_session_id_is_int(conn):
        _rebuild_chat_job_table(conn)
        _chat_job_columns_cache = table_columns(conn, "chat_job")
        _chat_job_ensured = True
        return
    if cols:
        if "user_id" not in cols:
            if _is_mysql_conn(conn):
                conn.execute("ALTER TABLE chat_job ADD COLUMN user_id BIGINT NULL")
            else:
                conn.execute("ALTER TABLE chat_job ADD COLUMN user_id INTEGER")
        if "heartbeat_at" not in cols:
            if _is_mysql_conn(conn):
                if config.MYFUND_DB_NAME in _TEST_DB_NAMES:
                    conn.execute(
                        "ALTER TABLE chat_job ADD COLUMN heartbeat_at DATETIME NULL"
                    )
            else:
                conn.execute("ALTER TABLE chat_job ADD COLUMN heartbeat_at TEXT")
        if "research_depth" not in cols:
            if _is_mysql_conn(conn):
                if config.MYFUND_DB_NAME in _TEST_DB_NAMES:
                    conn.execute(
                        "ALTER TABLE chat_job ADD COLUMN research_depth VARCHAR(16) NULL"
                    )
            else:
                conn.execute("ALTER TABLE chat_job ADD COLUMN research_depth TEXT")
        if "research_context" not in cols:
            if _is_mysql_conn(conn):
                if config.MYFUND_DB_NAME in _TEST_DB_NAMES:
                    conn.execute(
                        "ALTER TABLE chat_job ADD COLUMN research_context MEDIUMTEXT NULL"
                    )
            else:
                conn.execute("ALTER TABLE chat_job ADD COLUMN research_context TEXT")
        _chat_job_columns_cache = table_columns(conn, "chat_job")
        _chat_job_ensured = True
        return
    if _is_mysql_conn(conn):
        conn.execute(CHAT_JOB_MYSQL_DDL)
    else:
        conn.executescript(_CHAT_JOB_SQLITE_DDL)
    _chat_job_columns_cache = table_columns(conn, "chat_job")
    _chat_job_ensured = True


def _row_to_mapping(row) -> Optional[dict[str, Any]]:
    if row is None:
        return None
    if isinstance(row, dict):
        return dict(row)
    keys = row.keys() if hasattr(row, "keys") else []
    return {str(k): row[k] for k in keys}


def insert_chat_job(  # pylint: disable=too-many-arguments,too-many-positional-arguments
    conn,
    session_id_uuid: str,
    job_id: str,
    prompt: Optional[str] = None,
    model: Optional[str] = None,
    mode: Optional[str] = None,
    user_id: Optional[int] = None,
    research_decision: Optional[dict[str, Any]] = None,
) -> None:
    """写入一条投递。session_id 为 session_uuid。"""
    ensure_chat_job_table(conn)
    uid = int(user_id) if user_id is not None else None
    decision = research_decision if isinstance(research_decision, dict) else None
    depth = str((decision or {}).get("depth") or "")
    if depth not in {"quick", "focused", "comprehensive"}:
        depth = ""
    research_context = (
        json.dumps(decision, ensure_ascii=False, separators=(",", ":"))
        if decision is not None
        else None
    )
    columns = _chat_job_columns_cache or table_columns(conn, "chat_job")
    insert_names = ["session_id", "job_id", "user_id", "prompt", "model", "mode"]
    insert_values: list[Any] = [
        str(session_id_uuid),
        str(job_id),
        uid,
        prompt,
        model,
        mode,
    ]
    update_clauses = [
        "session_id = ?",
        "user_id = COALESCE(?, user_id)",
        "prompt = ?",
        "model = ?",
        "mode = ?",
    ]
    update_values: list[Any] = [str(session_id_uuid), uid, prompt, model, mode]
    if "research_depth" in columns:
        insert_names.append("research_depth")
        insert_values.append(depth or None)
        update_clauses.append("research_depth = ?")
        update_values.append(depth or None)
    if "research_context" in columns:
        insert_names.append("research_context")
        insert_values.append(research_context)
        update_clauses.append("research_context = ?")
        update_values.append(research_context)
    try:
        conn.execute(
            f"INSERT INTO chat_job ({', '.join(insert_names)}, status) "
            f"VALUES ({', '.join('?' for _ in insert_names)}, 'running')",
            tuple(insert_values),
        )
    except IntegrityError:
        conn.execute(
            f"UPDATE chat_job SET {', '.join(update_clauses)}, status = 'running' "
            "WHERE job_id = ?",
            (*update_values, str(job_id)),
        )


def finish_chat_job(
    conn,
    job_id: str,
    status: str,
    result: Optional[str] = None,
    error: Optional[str] = None,
) -> None:
    """终态回写 chat_job（done / failed / stopped）。"""
    ensure_chat_job_table(conn)
    if _is_mysql_conn(conn):
        conn.execute(
            "UPDATE chat_job SET status = ?, result = ?, error = ?, "
            "completed_at = NOW() WHERE job_id = ?",
            (status, result, error, job_id),
        )
        return
    conn.execute(
        "UPDATE chat_job SET status = ?, result = ?, error = ?, "
        "completed_at = datetime('now') WHERE job_id = ?",
        (status, result, error, job_id),
    )


def get_chat_job(
    conn, job_id: str, user_id: Optional[int] = None
) -> Optional[dict[str, Any]]:
    """按 job_id 取一条投递；传入 user_id 时校验归属。"""
    ensure_chat_job_table(conn)
    row = conn.execute(
        "SELECT * FROM chat_job WHERE job_id = ?",
        (job_id,),
    ).fetchone()
    mapping = _row_to_mapping(row)
    if mapping is None or user_id is None:
        return mapping
    stored = mapping.get("user_id")
    if stored is not None and int(stored) != int(user_id):
        return None
    return mapping


def get_latest_chat_job(conn, session_id_uuid: str) -> Optional[dict[str, Any]]:
    """该 session 最近一条 chat_job（按 id 倒序）。"""
    ensure_chat_job_table(conn)
    row = conn.execute(
        "SELECT * FROM chat_job WHERE session_id = ? ORDER BY id DESC LIMIT 1",
        (str(session_id_uuid),),
    ).fetchone()
    return _row_to_mapping(row)


def _has_unique_session_uuid(conn) -> bool:
    if _is_mysql_conn(conn):
        row = conn.execute(
            "SELECT 1 FROM information_schema.statistics "
            "WHERE table_schema = DATABASE() AND table_name = 'chat_session' "
            "AND index_name = 'uq_chat_session_uuid' LIMIT 1"
        ).fetchone()
        return row is not None
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'index' "
        "AND name = 'uq_chat_session_uuid'"
    ).fetchone()
    return row is not None


def ensure_chat_session_uuid_column(conn) -> None:
    """幂等：chat_session 补 session_uuid，存量行 uuid4 回填，UNIQUE。"""
    cols = table_columns(conn, "chat_session")
    if not cols:
        return
    if "session_uuid" not in cols:
        if _is_mysql_conn(conn):
            conn.execute(
                "ALTER TABLE chat_session ADD COLUMN session_uuid VARCHAR(64) NULL"
            )
        else:
            conn.execute("ALTER TABLE chat_session ADD COLUMN session_uuid TEXT")
    rows = conn.execute(
        "SELECT id FROM chat_session "
        "WHERE session_uuid IS NULL OR session_uuid = ''"
    ).fetchall()
    for row in rows:
        conn.execute(
            "UPDATE chat_session SET session_uuid = ? WHERE id = ?",
            (str(uuid.uuid4()), row["id"]),
        )
    if _has_unique_session_uuid(conn):
        return
    if _is_mysql_conn(conn):
        try:
            conn.execute(
                "ALTER TABLE chat_session ADD UNIQUE KEY uq_chat_session_uuid (session_uuid)"
            )
        except OperationalError:
            return
        return
    conn.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS uq_chat_session_uuid "
        "ON chat_session(session_uuid)"
    )


_FUND_CACHE_DDL = """
CREATE TABLE IF NOT EXISTS fund_nav_cache (
    code       TEXT PRIMARY KEY,
    name       TEXT NOT NULL DEFAULT '',
    nav        REAL,
    nav_date   TEXT,
    unit_nav   REAL,
    accum_nav  REAL,
    change     REAL,
    change_pct REAL,
    ret_3m     REAL,
    ret_6m     REAL,
    ret_12m    REAL,
    updated_at TEXT
);
CREATE TABLE IF NOT EXISTS fund_estimate_cache (
    code            TEXT PRIMARY KEY,
    strategy        TEXT,
    nav_prev        REAL,
    est_nav         REAL,
    est_change_pct  REAL,
    est_time        TEXT,
    breakdown_json  TEXT NOT NULL DEFAULT '{}',
    alpha           REAL,
    confidence      REAL,
    bias            REAL,
    bias_n          INTEGER,
    updated_at      TEXT
);
CREATE TABLE IF NOT EXISTS fund_estimate_error (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    code        TEXT NOT NULL,
    date        TEXT,
    est_pct     REAL,
    actual_pct  REAL,
    err         REAL,
    created_at  TEXT NOT NULL DEFAULT (datetime('now')),
    UNIQUE (code, date)
);
CREATE INDEX IF NOT EXISTS idx_fund_estimate_error_code
    ON fund_estimate_error(code, date);
CREATE UNIQUE INDEX IF NOT EXISTS uq_fund_estimate_error_code_date
    ON fund_estimate_error(code, date);

CREATE TABLE IF NOT EXISTS gold_close_cache (
    product     TEXT NOT NULL,
    trade_date  TEXT NOT NULL,
    change_pct  REAL NOT NULL,
    updated_at  TEXT,
    PRIMARY KEY (product, trade_date)
);
"""


def _ensure_fund_cache_tables(conn: sqlite3.Connection) -> None:
    """幂等：建自选基金净值/估算缓存表。新库 SCHEMA 已含同表。"""
    if _is_mysql_conn(conn):
        return
    conn.executescript(_FUND_CACHE_DDL)
    _migrate_fund_estimate_columns(conn)


def _migrate_fund_estimate_columns(conn: sqlite3.Connection) -> None:
    """老库补 bias/bias_n，并给误差表加 (code, date) 唯一约束。"""
    cols = {r[1] for r in conn.execute("PRAGMA table_info(fund_estimate_cache)").fetchall()}
    if cols and "bias" not in cols:
        conn.execute("ALTER TABLE fund_estimate_cache ADD COLUMN bias REAL")
    if cols and "bias_n" not in cols:
        conn.execute("ALTER TABLE fund_estimate_cache ADD COLUMN bias_n INTEGER")
    try:
        conn.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS uq_fund_estimate_error_code_date "
            "ON fund_estimate_error(code, date)"
        )
    except Exception:  # noqa: BLE001
        conn.execute(
            """
            DELETE FROM fund_estimate_error
            WHERE id NOT IN (
                SELECT MIN(id) FROM fund_estimate_error GROUP BY code, date
            )
            """
        )
        conn.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS uq_fund_estimate_error_code_date "
            "ON fund_estimate_error(code, date)"
        )


def _ensure_point_tx_unique(conn: sqlite3.Connection) -> None:
    """去重后为 (user_id, type, ref_id) 建 UNIQUE，防双扣。

    SQLite 用部分索引（忽略空 ref_id）；MySQL UNIQUE 允许多 NULL，
    空串仍受约束——应用层 ref_id 为空时写 NULL。
    """
    conn.execute(
        "DELETE FROM user_point_transaction WHERE id NOT IN ("
        "  SELECT id FROM ("
        "    SELECT MIN(id) AS id FROM user_point_transaction "
        "    GROUP BY user_id, type, IFNULL(ref_id, '')"
        "  ) _ptx"
        ")"
    )
    if is_mysql():
        return
    conn.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS idx_user_point_tx_unique "
        "ON user_point_transaction(user_id, type, ref_id) "
        "WHERE ref_id IS NOT NULL AND ref_id != ''"
    )


def _migrate_watchlist_item_columns(conn: sqlite3.Connection) -> None:
    """仅在 SCHEMA 之前做老表列结构迁移（不建组表、不回填）。"""
    if _watchlist_item_needs_rebuild(conn):
        _rebuild_watchlist_item(conn)
    else:
        cols = {r[1] for r in conn.execute("PRAGMA table_info(watchlist_item)").fetchall()}
        if cols and "group_id" not in cols:
            conn.execute("ALTER TABLE watchlist_item ADD COLUMN group_id INTEGER")
        if cols and "exchange" not in cols:
            conn.execute("ALTER TABLE watchlist_item ADD COLUMN exchange TEXT")
