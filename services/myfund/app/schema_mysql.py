# -*- coding: utf-8 -*-
"""myfund MySQL 8.0 DDL（utf8mb4_unicode_ci / InnoDB）。时间列存 VARCHAR 以保持字符串语义。"""

TS = "VARCHAR(32) NOT NULL DEFAULT (DATE_FORMAT(NOW(), '%Y-%m-%d %H:%i:%s'))"
TS_NULL = "VARCHAR(32) NULL"

# 投递独立表：无外键，DROP/TRUNCATE 顺序放在 chat_message 之前即可。
CHAT_JOB_MYSQL_DDL = """
CREATE TABLE IF NOT EXISTS chat_job (
    id            BIGINT NOT NULL AUTO_INCREMENT,
    session_id    VARCHAR(64) NOT NULL,
    job_id        VARCHAR(64) NOT NULL,
    prompt        TEXT,
    model         VARCHAR(32),
    mode          VARCHAR(16),
    status        VARCHAR(16) NOT NULL DEFAULT 'running',
    result        MEDIUMTEXT NULL,
    error         TEXT NULL,
    created_at    DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    completed_at  DATETIME NULL,
    PRIMARY KEY (id),
    UNIQUE KEY uq_chat_job_job_id (job_id),
    KEY idx_chat_job_session (session_id),
    KEY idx_chat_job_status (status)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci
"""

MYSQL_TABLES = [
    "chat_job",
    "chat_message",
    "chat_session",
    "notification_outbox",
    "notification_binding",
    "notification_channel",
    "subscription",
    "watchlist_item",
    "watchlist_group",
    "user_point_transaction",
    "user_point_account",
    "user_memory",
    "automation_confirm",
    "automation_run",
    "automation_task",
    "message_channel",
    "task_template",
    "model",
    "quote_cache",
    "security_catalog",
    "fund_estimate_error",
    "fund_estimate_cache",
    "fund_nav_cache",
    "fund_nav_return",
    "gold_close_cache",
    "user",
]

MYSQL_SCHEMA = f"""
CREATE TABLE IF NOT EXISTS `user` (
    id            BIGINT NOT NULL AUTO_INCREMENT,
    username      VARCHAR(191) NOT NULL,
    password_hash TEXT NOT NULL,
    email         VARCHAR(191) NULL,
    google_sub    VARCHAR(191) NULL,
    display_name  TEXT NULL,
    avatar_type   VARCHAR(32) NOT NULL DEFAULT 'text',
    avatar_text   TEXT NULL,
    avatar_color  TEXT NULL,
    avatar_url    TEXT NULL,
    preferences   VARCHAR(8192) NOT NULL DEFAULT '{{}}',
    role          VARCHAR(32) NOT NULL DEFAULT 'user',
    enabled       TINYINT(1) NOT NULL DEFAULT 1 CHECK (enabled IN (0, 1)),
    created_at    {TS},
    PRIMARY KEY (id),
    UNIQUE KEY uq_user_username (username),
    UNIQUE KEY uq_user_google_sub (google_sub),
    UNIQUE KEY idx_user_email (email)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS watchlist_group (
    id         BIGINT NOT NULL AUTO_INCREMENT,
    user_id    BIGINT NOT NULL,
    name       VARCHAR(191) NOT NULL,
    is_default TINYINT(1) NOT NULL DEFAULT 0 CHECK (is_default IN (0, 1)),
    sort       INT NOT NULL DEFAULT 0,
    created_at {TS},
    PRIMARY KEY (id),
    UNIQUE KEY uq_watchlist_group_user_name (user_id, name),
    KEY idx_watchlist_group_user (user_id),
    CONSTRAINT fk_watchlist_group_user FOREIGN KEY (user_id) REFERENCES `user`(id) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS watchlist_item (
    id         BIGINT NOT NULL AUTO_INCREMENT,
    user_id    BIGINT NOT NULL,
    type       VARCHAR(16) NOT NULL CHECK (type IN ('stock', 'hk', 'us', 'fund')),
    symbol     VARCHAR(64) NOT NULL,
    name       VARCHAR(512) NOT NULL DEFAULT '',
    market     VARCHAR(16) NULL,
    exchange   VARCHAR(32) NULL,
    group_id   BIGINT NULL,
    created_at {TS},
    PRIMARY KEY (id),
    UNIQUE KEY uq_watchlist_item_user_symbol (user_id, symbol),
    KEY idx_watchlist_item_user_type (user_id, type),
    KEY idx_watchlist_item_group (group_id),
    CONSTRAINT fk_watchlist_item_user FOREIGN KEY (user_id) REFERENCES `user`(id) ON DELETE CASCADE,
    CONSTRAINT fk_watchlist_item_group FOREIGN KEY (group_id) REFERENCES watchlist_group(id) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS security_catalog (
    id       BIGINT NOT NULL AUTO_INCREMENT,
    code     VARCHAR(64) NOT NULL,
    name     TEXT NOT NULL,
    type     VARCHAR(16) NOT NULL CHECK (type IN ('stock', 'hk', 'us', 'fund')),
    market   VARCHAR(8) NOT NULL CHECK (market IN ('CN', 'HK', 'US')),
    exchange VARCHAR(32) NOT NULL,
    kw       VARCHAR(255) NOT NULL DEFAULT '',
    PRIMARY KEY (id),
    UNIQUE KEY uq_security_catalog_code_type (code, type),
    KEY idx_security_catalog_kw (kw)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS quote_cache (
    symbol     VARCHAR(64) NOT NULL,
    item_id    BIGINT NULL,
    name       TEXT NULL,
    price      DOUBLE NULL,
    `change`   DOUBLE NULL,
    change_pct DOUBLE NULL,
    market_cap DOUBLE NULL,
    day_high   DOUBLE NULL,
    day_low    DOUBLE NULL,
    high_52w   DOUBLE NULL,
    low_52w    DOUBLE NULL,
    updated_at {TS_NULL},
    PRIMARY KEY (symbol),
    KEY idx_quote_cache_item (item_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS task_template (
    id           BIGINT NOT NULL AUTO_INCREMENT,
    `key`        VARCHAR(64) NOT NULL,
    task_type    VARCHAR(64) NOT NULL,
    category     VARCHAR(64) NOT NULL DEFAULT 'watch',
    title        TEXT NOT NULL,
    `desc`       TEXT NOT NULL,
    prompt       TEXT NOT NULL,
    var_defaults TEXT NOT NULL,
    schedule     TEXT NOT NULL,
    enabled      TINYINT(1) NOT NULL DEFAULT 1 CHECK (enabled IN (0, 1)),
    sort_order   INT NOT NULL DEFAULT 0,
    created_by   BIGINT NULL,
    created_at   {TS},
    updated_at   {TS},
    card_config  TEXT NOT NULL,
    PRIMARY KEY (id),
    UNIQUE KEY uq_task_template_key (`key`),
    KEY idx_task_template_category_sort (category, sort_order, `key`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS model (
    id                    BIGINT NOT NULL AUTO_INCREMENT,
    `key`                 VARCHAR(64) NOT NULL,
    name                  TEXT NOT NULL,
    backend               VARCHAR(64) NOT NULL,
    provider              VARCHAR(64) NOT NULL,
    base_url              TEXT NOT NULL,
    api_key               TEXT NOT NULL,
    timeout_sec           DOUBLE NOT NULL DEFAULT 60,
    max_tokens            INT NULL,
    temperature           DOUBLE NULL,
    top_p                 DOUBLE NULL,
    seed                  BIGINT NULL,
    extra_config          TEXT NOT NULL,
    price_per_1k_input    DOUBLE NOT NULL DEFAULT 1,
    price_per_1k_output   DOUBLE NOT NULL DEFAULT 2,
    thinking_level        VARCHAR(32) NOT NULL DEFAULT 'high',
    step_reflect          TINYINT(1) NOT NULL DEFAULT 1 CHECK (step_reflect IN (0, 1)),
    enabled               TINYINT(1) NOT NULL DEFAULT 1 CHECK (enabled IN (0, 1)),
    sort_order            INT NOT NULL DEFAULT 0,
    is_default            TINYINT(1) NOT NULL DEFAULT 0 CHECK (is_default IN (0, 1)),
    created_at            {TS},
    updated_at            {TS},
    PRIMARY KEY (id),
    UNIQUE KEY uq_model_key (`key`),
    KEY idx_model_enabled_sort (enabled, sort_order, id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS user_point_account (
    user_id       BIGINT NOT NULL,
    balance       BIGINT NOT NULL DEFAULT 0,
    total_granted BIGINT NOT NULL DEFAULT 0,
    updated_at    {TS},
    PRIMARY KEY (user_id),
    CONSTRAINT fk_upa_user FOREIGN KEY (user_id) REFERENCES `user`(id) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS user_point_transaction (
    id            BIGINT NOT NULL AUTO_INCREMENT,
    user_id       BIGINT NOT NULL,
    delta         BIGINT NOT NULL,
    type          VARCHAR(32) NOT NULL CHECK (type IN ('grant', 'consume', 'admin_adjust')),
    model_key     VARCHAR(64) NULL,
    tokens_input  INT NULL,
    tokens_output INT NULL,
    points        INT NULL,
    ref_id        VARCHAR(191) NULL,
    note          TEXT NULL,
    created_at    {TS},
    PRIMARY KEY (id),
    KEY idx_user_point_transaction_user (user_id, id),
    KEY idx_user_point_transaction_ref (user_id, type, ref_id),
    UNIQUE KEY idx_user_point_tx_unique (user_id, type, ref_id),
    CONSTRAINT fk_upt_user FOREIGN KEY (user_id) REFERENCES `user`(id) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS automation_task (
    id              BIGINT NOT NULL AUTO_INCREMENT,
    user_id         BIGINT NOT NULL,
    name            TEXT NOT NULL,
    description     TEXT NOT NULL,
    task_type       VARCHAR(64) NOT NULL CHECK (task_type IN (
                      'W1_WATCH_TIME','W2_WATCH_REASON','W3_CONDITION',
                      'W4_PORTFOLIO_REVIEW','W5_INDUSTRY_CHAIN','W6_SCHEDULED_REPORT',
                      'F1_EPS','F1_FUND_PREVIEW','F2_EST_ALERT','F3_LOOKTHROUGH'
                    )),
    schedule_type   VARCHAR(32) NOT NULL CHECK (schedule_type IN ('cron', 'interval', 'daily')),
    schedule_value  TEXT NOT NULL,
    symbols         TEXT NOT NULL,
    enabled         TINYINT(1) NOT NULL DEFAULT 1 CHECK (enabled IN (0, 1)),
    status          VARCHAR(32) NOT NULL DEFAULT 'draft' CHECK (status IN (
                      'draft','pending_approval','active','paused',
                      'rejected','completed','building','failed'
                    )),
    proposal        TEXT NOT NULL,
    clarification   TEXT NOT NULL,
    timezone        VARCHAR(64) NOT NULL DEFAULT 'Asia/Shanghai',
    approved_at     {TS_NULL},
    rejected_reason VARCHAR(2048) NOT NULL DEFAULT '',
    prompt          TEXT NULL,
    notify_channel  TEXT NULL,
    build_started_at {TS_NULL},
    created_at      {TS},
    PRIMARY KEY (id),
    KEY idx_automation_task_user (user_id),
    CONSTRAINT fk_automation_task_user FOREIGN KEY (user_id) REFERENCES `user`(id) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS automation_run (
    id               BIGINT NOT NULL AUTO_INCREMENT,
    task_id          BIGINT NULL,
    user_id          BIGINT NULL,
    task_name        TEXT NULL,
    status           VARCHAR(32) NOT NULL CHECK (status IN (
                       'success','failed','running','waiting_user',
                       'waiting_proposal','confirmed'
                     )),
    `trigger`        VARCHAR(32) NOT NULL DEFAULT 'schedule',
    started_at       {TS_NULL},
    finished_at      {TS_NULL},
    output_path      TEXT NULL,
    output_name      TEXT NULL,
    error            TEXT NULL,
    warning          TEXT NULL,
    pending_question TEXT NULL,
    pending_choices  TEXT NULL,
    confirm_answer   TEXT NULL,
    confirmed_at     {TS_NULL},
    pending_proposal TEXT NULL,
    proposal_status  TEXT NULL,
    created_at       {TS},
    PRIMARY KEY (id),
    KEY idx_automation_run_task (task_id),
    KEY idx_automation_run_user (user_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS automation_confirm (
    id         BIGINT NOT NULL AUTO_INCREMENT,
    task_id    BIGINT NULL,
    run_id     BIGINT NULL,
    question   TEXT NULL,
    answer     TEXT NULL,
    created_at {TS_NULL},
    PRIMARY KEY (id),
    KEY idx_automation_confirm_task (task_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS message_channel (
    id           BIGINT NOT NULL AUTO_INCREMENT,
    user_id      BIGINT NOT NULL,
    channel_type VARCHAR(32) NOT NULL CHECK (channel_type IN ('wechat', 'email', 'telegram')),
    config_json  TEXT NOT NULL,
    enabled      TINYINT(1) NOT NULL DEFAULT 0 CHECK (enabled IN (0, 1)),
    created_at   {TS},
    PRIMARY KEY (id),
    UNIQUE KEY uq_message_channel_user_type (user_id, channel_type),
    CONSTRAINT fk_message_channel_user FOREIGN KEY (user_id) REFERENCES `user`(id) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS notification_channel (
    id         BIGINT NOT NULL AUTO_INCREMENT,
    user_id    BIGINT NOT NULL,
    platform   VARCHAR(32) NOT NULL CHECK (platform IN (
                   'wechat','feishu','dingtalk','email','qq'
               )),
    enabled    TINYINT(1) NOT NULL DEFAULT 1 CHECK (enabled IN (0, 1)),
    is_default TINYINT(1) NOT NULL DEFAULT 0 CHECK (is_default IN (0, 1)),
    config     TEXT NOT NULL,
    created_at {TS},
    updated_at {TS},
    PRIMARY KEY (id),
    UNIQUE KEY uq_notification_channel_user_platform (user_id, platform),
    KEY idx_notification_channel_user (user_id),
    CONSTRAINT fk_notification_channel_user FOREIGN KEY (user_id) REFERENCES `user`(id) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS notification_binding (
    id               BIGINT NOT NULL AUTO_INCREMENT,
    channel_id       BIGINT NOT NULL,
    platform         VARCHAR(32) NOT NULL,
    platform_user_id VARCHAR(191) NOT NULL,
    display_name     VARCHAR(191) NOT NULL DEFAULT '',
    created_at       {TS},
    PRIMARY KEY (id),
    UNIQUE KEY uq_notification_binding (channel_id, platform_user_id),
    KEY idx_notification_binding_channel (channel_id),
    CONSTRAINT fk_notification_binding_channel FOREIGN KEY (channel_id)
        REFERENCES notification_channel(id) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS notification_outbox (
    id            BIGINT NOT NULL AUTO_INCREMENT,
    user_id       BIGINT NOT NULL,
    channel_id    BIGINT NULL,
    binding_id    BIGINT NULL,
    kind          VARCHAR(64) NOT NULL,
    payload       TEXT NOT NULL,
    status        VARCHAR(32) NOT NULL DEFAULT 'pending' CHECK (status IN (
                      'pending','sent','failed','expired'
                  )),
    attempt_count INT NOT NULL DEFAULT 0,
    last_error    TEXT NULL,
    created_at    {TS},
    sent_at       {TS_NULL},
    PRIMARY KEY (id),
    KEY idx_notification_outbox_user (user_id),
    KEY idx_notification_outbox_status (status),
    CONSTRAINT fk_notification_outbox_user FOREIGN KEY (user_id) REFERENCES `user`(id) ON DELETE CASCADE,
    CONSTRAINT fk_notification_outbox_channel FOREIGN KEY (channel_id)
        REFERENCES notification_channel(id) ON DELETE SET NULL,
    CONSTRAINT fk_notification_outbox_binding FOREIGN KEY (binding_id)
        REFERENCES notification_binding(id) ON DELETE SET NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS subscription (
    id                BIGINT NOT NULL AUTO_INCREMENT,
    user_id           BIGINT NOT NULL,
    watchlist_item_id BIGINT NULL,
    schedule          VARCHAR(64) NOT NULL DEFAULT 'daily',
    enabled           TINYINT(1) NOT NULL DEFAULT 1,
    created_at        {TS},
    PRIMARY KEY (id),
    CONSTRAINT fk_subscription_user FOREIGN KEY (user_id) REFERENCES `user`(id) ON DELETE CASCADE,
    CONSTRAINT fk_subscription_item FOREIGN KEY (watchlist_item_id)
        REFERENCES watchlist_item(id) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS chat_session (
    id            BIGINT NOT NULL AUTO_INCREMENT,
    session_uuid  VARCHAR(64) NOT NULL,
    user_id       BIGINT NOT NULL,
    job_id        VARCHAR(128) NULL,
    message       TEXT NOT NULL,
    symbols       TEXT NULL,
    status        VARCHAR(32) NOT NULL DEFAULT 'pending',
    name          TEXT NULL,
    is_pinned     TINYINT(1) NOT NULL DEFAULT 0 CHECK (is_pinned IN (0, 1)),
    is_archived   TINYINT(1) NOT NULL DEFAULT 0 CHECK (is_archived IN (0, 1)),
    updated_at    {TS},
    automation_id BIGINT NULL,
    created_at    {TS},
    PRIMARY KEY (id),
    UNIQUE KEY uq_chat_session_uuid (session_uuid),
    KEY idx_chat_session_user_job (user_id, job_id),
    KEY idx_chat_session_user_list (user_id, is_archived, is_pinned, updated_at),
    CONSTRAINT fk_chat_session_user FOREIGN KEY (user_id) REFERENCES `user`(id) ON DELETE CASCADE,
    CONSTRAINT fk_chat_session_automation FOREIGN KEY (automation_id)
        REFERENCES automation_task(id) ON DELETE SET NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS chat_message (
    id         BIGINT NOT NULL AUTO_INCREMENT,
    session_id BIGINT NOT NULL,
    role       VARCHAR(16) NOT NULL CHECK (role IN ('user', 'assistant')),
    content    TEXT NOT NULL,
    events     TEXT NULL,
    created_at {TS},
    PRIMARY KEY (id),
    KEY idx_chat_message_session (session_id, id),
    CONSTRAINT fk_chat_message_session FOREIGN KEY (session_id)
        REFERENCES chat_session(id) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

{CHAT_JOB_MYSQL_DDL};

CREATE TABLE IF NOT EXISTS user_memory (
    id         BIGINT NOT NULL AUTO_INCREMENT,
    user_id    BIGINT NOT NULL,
    what       VARCHAR(191) NOT NULL,
    detail     TEXT NOT NULL,
    source     TEXT NULL,
    created_at {TS},
    updated_at {TS},
    PRIMARY KEY (id),
    UNIQUE KEY uq_user_memory_user_what (user_id, what),
    KEY idx_user_memory_user_created (user_id, created_at),
    CONSTRAINT fk_user_memory_user FOREIGN KEY (user_id) REFERENCES `user`(id) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS fund_nav_cache (
    code       VARCHAR(32) NOT NULL,
    name       VARCHAR(512) NOT NULL DEFAULT '',
    nav        DOUBLE NULL,
    nav_date   VARCHAR(16) NULL,
    unit_nav   DOUBLE NULL,
    accum_nav  DOUBLE NULL,
    `change`   DOUBLE NULL,
    change_pct DOUBLE NULL,
    ret_3m     DOUBLE NULL,
    ret_6m     DOUBLE NULL,
    ret_12m    DOUBLE NULL,
    updated_at {TS_NULL},
    PRIMARY KEY (code)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- 区间收益持久表：由定时任务按净值日期变化驱动重算（当日净值/涨幅走实时穿透，不落此表）
CREATE TABLE IF NOT EXISTS fund_nav_return (
    code       VARCHAR(32) NOT NULL,
    nav_date   VARCHAR(16) NULL,
    ret_3m     DOUBLE NULL,
    ret_6m     DOUBLE NULL,
    ret_12m    DOUBLE NULL,
    updated_at {TS_NULL},
    PRIMARY KEY (code)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS fund_estimate_cache (
    code            VARCHAR(32) NOT NULL,
    strategy        TEXT NULL,
    nav_prev        DOUBLE NULL,
    est_nav         DOUBLE NULL,
    est_change_pct  DOUBLE NULL,
    est_time        VARCHAR(32) NULL,
    breakdown_json  TEXT NOT NULL,
    alpha           DOUBLE NULL,
    confidence      DOUBLE NULL,
    bias            DOUBLE NULL,
    bias_n          INT NULL,
    updated_at      {TS_NULL},
    PRIMARY KEY (code)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS fund_estimate_error (
    id          BIGINT NOT NULL AUTO_INCREMENT,
    code        VARCHAR(32) NOT NULL,
    date        VARCHAR(16) NULL,
    est_pct     DOUBLE NULL,
    actual_pct  DOUBLE NULL,
    err         DOUBLE NULL,
    created_at  {TS},
    PRIMARY KEY (id),
    UNIQUE KEY uq_fund_estimate_error_code_date (code, date),
    KEY idx_fund_estimate_error_code (code, date)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS gold_close_cache (
    product     VARCHAR(64) NOT NULL,
    trade_date  VARCHAR(16) NOT NULL,
    change_pct  DOUBLE NOT NULL,
    updated_at  {TS_NULL},
    PRIMARY KEY (product, trade_date)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
"""
