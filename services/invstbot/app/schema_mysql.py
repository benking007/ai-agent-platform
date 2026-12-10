"""myfund MySQL 8.0 DDL；业务时间保留字符串语义，执行租约使用 DATETIME。"""

TS = "VARCHAR(32) NOT NULL DEFAULT (DATE_FORMAT(NOW(), '%Y-%m-%d %H:%i:%s'))"
TS_NULL = "VARCHAR(32) NULL"

AUTOMATION_RUN_STATUS_VALUES_SQL = (
    "'success','partial','failed','running','waiting_user',"
    "'waiting_proposal','confirmed','silent','no_hit','insufficient_points'"
)

# 投递独立表：无外键，DROP/TRUNCATE 顺序放在 chat_message 之前即可。
CHAT_JOB_MYSQL_DDL = """
CREATE TABLE IF NOT EXISTS chat_job (
    id            BIGINT NOT NULL AUTO_INCREMENT,
    session_id    VARCHAR(64) NOT NULL,
    job_id        VARCHAR(64) NOT NULL,
    user_id       BIGINT NULL,
    prompt        TEXT,
    model         VARCHAR(32),
    mode          VARCHAR(16),
    research_depth VARCHAR(16) NULL,
    research_context MEDIUMTEXT NULL,
    status        VARCHAR(16) NOT NULL DEFAULT 'running',
    result        MEDIUMTEXT NULL,
    error         TEXT NULL,
    created_at    DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    completed_at  DATETIME NULL,
    heartbeat_at  DATETIME NULL,
    PRIMARY KEY (id),
    UNIQUE KEY uq_chat_job_job_id (job_id),
    KEY idx_chat_job_session (session_id),
    KEY idx_chat_job_status (status)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci
"""

MYSQL_TABLES = [
    "user_investment_profile",
    "knowledge_edge",
    "knowledge_entity",
    "knowledge_doc",
    "chat_gate_config_audit",
    "chat_gate_config",
    "chat_job",
    "chat_share",
    "artifact_share",
    "chat_message",
    "chat_session",
    "notification_outbox",
    "notification_binding",
    "notification_channel",
    "subscription",
    "holding_transactions",
    "holdings",
    "watchlist_item",
    "watchlist_group",
    "user_point_transaction",
    "pending_point_charge",
    "payment_order",
    "user_point_account",
    "user_memory",
    "automation_confirm",
    "strategy_evaluation",
    "screen_badcase",
    "automation_task_feedback",
    "automation_run",
    "strategy_binding",
    "subagent_registry_version",
    "subagent_registry",
    "automation_task_version",
    "automation_task",
    "strategy_revision",
    "strategy",
    "portfolio_snapshot",
    "portfolio",
    "message_channel",
    "agent_prompt_templates",
    "task_template",
    "model",
    "quote_cache",
    "security_catalog",
    "security_master",
    "fund_estimate_error",
    "fund_estimate_cache",
    "fund_nav_cache",
    "gold_close_cache",
    "user",
]

MYSQL_SCHEMA = f"""
CREATE TABLE IF NOT EXISTS user_investment_profile (
    user_id BIGINT NOT NULL PRIMARY KEY,
    investment_goal VARCHAR(500) NOT NULL DEFAULT '',
    risk_preference VARCHAR(500) NOT NULL DEFAULT '',
    focus_areas VARCHAR(500) NOT NULL DEFAULT '',
    analysis_habits VARCHAR(500) NOT NULL DEFAULT '',
    updated_at VARCHAR(32) NOT NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS security_master (
    symbol VARCHAR(32),
    ts_code VARCHAR(32),
    name VARCHAR(64),
    name_en VARCHAR(128) NULL,
    market VARCHAR(32) NULL,
    asset_type VARCHAR(16),
    source VARCHAR(32),
    updated_at DOUBLE,
    instrument_type VARCHAR(16) NULL,
    governance_flag VARCHAR(16) NULL,
    PRIMARY KEY (ts_code)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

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
    account_kind  VARCHAR(16) NOT NULL DEFAULT 'local',
    external_id_hash CHAR(64) NULL,
    external_id_masked VARCHAR(24) NULL,
    last_seen_at  VARCHAR(32) NULL,
    enabled       TINYINT(1) NOT NULL DEFAULT 1 CHECK (enabled IN (0, 1)),
    token_version INT NOT NULL DEFAULT 0,
    created_at    {TS},
    PRIMARY KEY (id),
    UNIQUE KEY uq_user_username (username),
    UNIQUE KEY uq_user_google_sub (google_sub),
    UNIQUE KEY uk_user_ext_hash (external_id_hash),
    UNIQUE KEY idx_user_email (email)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS holdings (
    id            BIGINT NOT NULL AUTO_INCREMENT,
    user_id       BIGINT NOT NULL,
    asset_type    VARCHAR(16) NOT NULL CHECK (asset_type IN ('stock','hk','us','fund','gold')),
    gold_sub_type VARCHAR(16) NULL CHECK (gold_sub_type IN ('accumulated','physical')),
    symbol        VARCHAR(64) NOT NULL,
    name          VARCHAR(512) NOT NULL DEFAULT '',
    market        VARCHAR(8) NOT NULL DEFAULT 'CN',
    currency      VARCHAR(8) NOT NULL DEFAULT 'CNY',
    quantity      VARCHAR(80) NULL,
    cost_price    VARCHAR(80) NULL,
    cost_amount   VARCHAR(80) NULL,
    bank_code     VARCHAR(32) NULL,
    buy_date      VARCHAR(10) NULL,
    account       VARCHAR(128) NULL,
    note          VARCHAR(512) NULL,
    status        VARCHAR(16) NOT NULL DEFAULT 'active' CHECK (status IN ('active','archived')),
    created_at    {TS},
    updated_at    {TS},
    PRIMARY KEY (id),
    KEY idx_holdings_user (user_id, asset_type),
    CONSTRAINT fk_holdings_user FOREIGN KEY (user_id) REFERENCES `user`(id) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS holding_transactions (
    id         BIGINT NOT NULL AUTO_INCREMENT,
    holding_id BIGINT NOT NULL,
    trade_date VARCHAR(10) NOT NULL,
    type       VARCHAR(16) NOT NULL CHECK (type IN ('buy','sell','dividend','split','fee')),
    quantity   VARCHAR(80) NULL,
    price      VARCHAR(80) NULL,
    fee        VARCHAR(80) NOT NULL DEFAULT '0',
    note       VARCHAR(512) NULL,
    created_at {TS},
    PRIMARY KEY (id),
    KEY idx_txn_holding (holding_id),
    CONSTRAINT fk_txn_holding FOREIGN KEY (holding_id) REFERENCES holdings(id) ON DELETE CASCADE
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
    instrument_type VARCHAR(16) NULL,
    governance_flag VARCHAR(16) NULL,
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
    as_of      VARCHAR(64) NULL,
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

CREATE TABLE IF NOT EXISTS agent_prompt_templates (
    id               BIGINT NOT NULL AUTO_INCREMENT,
    `key`            VARCHAR(64) NOT NULL,
    name             VARCHAR(200) NOT NULL,
    applicable_types TEXT NOT NULL,
    template_body    MEDIUMTEXT NOT NULL,
    enabled          TINYINT(1) NOT NULL DEFAULT 1 CHECK (enabled IN (0, 1)),
    version          INT NOT NULL DEFAULT 1,
    updated_by       BIGINT NULL,
    created_at       DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at       DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (id),
    UNIQUE KEY uq_agent_prompt_templates_key (`key`),
    KEY idx_agent_prompt_templates_enabled (enabled, `key`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- 列名 price_per_1k_* 为历史名称，不改列。
-- 扣点除数是 2000（app.points.TOKENS_PER_PRICE_UNIT），有效单位为点 / 2000 token。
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
    price_per_1k_input    DOUBLE NOT NULL DEFAULT 0.57,
    price_per_1k_output   DOUBLE NOT NULL DEFAULT 2.30,
    thinking_level        VARCHAR(32) NOT NULL DEFAULT 'high',
    step_reflect          TINYINT(1) NOT NULL DEFAULT 1 CHECK (step_reflect IN (0, 1)),
    enabled               TINYINT(1) NOT NULL DEFAULT 1 CHECK (enabled IN (0, 1)),
    sort_order            INT NOT NULL DEFAULT 0,
    is_default            TINYINT(1) NOT NULL DEFAULT 0 CHECK (is_default IN (0, 1)),
    catalog               VARCHAR(16) NOT NULL DEFAULT 'myfund',
    created_at            {TS},
    updated_at            {TS},
    PRIMARY KEY (id),
    UNIQUE KEY uq_model_key (`key`),
    KEY idx_model_enabled_sort (enabled, sort_order, id),
    KEY idx_model_catalog (catalog, enabled, is_default)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS mybot_model_pref (
    id            BIGINT NOT NULL,
    selected_key  VARCHAR(64) NOT NULL,
    updated_at    DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS user_point_account (
    user_id       BIGINT NOT NULL,
    balance       BIGINT NOT NULL DEFAULT 0,
    total_granted BIGINT NOT NULL DEFAULT 0,
    reserved      BIGINT NOT NULL DEFAULT 0,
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

CREATE TABLE IF NOT EXISTS pending_point_charge (
    ref_id     VARCHAR(191) NOT NULL,
    user_id    BIGINT NOT NULL,
    kind       VARCHAR(32) NOT NULL,
    run_id     BIGINT NULL,
    payload    LONGTEXT NOT NULL,
    created_at {TS},
    PRIMARY KEY (ref_id),
    KEY idx_pending_point_charge_user (user_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS payment_order (
    id          BIGINT NOT NULL AUTO_INCREMENT,
    ordernum    VARCHAR(191) NOT NULL,
    user_id     BIGINT NULL,
    money_raw   VARCHAR(64) NOT NULL,
    money_yuan  DECIMAL(12,2) NULL,
    title       VARCHAR(191) NULL,
    points      BIGINT NULL,
    status      VARCHAR(32) NOT NULL,
    raw_payload MEDIUMTEXT NULL,
    created_at  {TS},
    updated_at  {TS},
    PRIMARY KEY (id),
    UNIQUE KEY uq_payment_order_ordernum (ordernum)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS portfolio (
    id                  BIGINT NOT NULL AUTO_INCREMENT,
    user_id             BIGINT NOT NULL,
    name                VARCHAR(191) NOT NULL,
    description         TEXT NOT NULL,
    base_currency       VARCHAR(8) NOT NULL DEFAULT 'CNY',
    status              VARCHAR(16) NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'archived')),
    version             INT NOT NULL DEFAULT 0,
    current_snapshot_id BIGINT NULL,
    client_request_id   VARCHAR(128) NULL,
    created_at          {TS},
    updated_at          {TS},
    PRIMARY KEY (id),
    UNIQUE KEY uq_portfolio_user_request (user_id, client_request_id),
    KEY idx_portfolio_user_status (user_id, status, id),
    CONSTRAINT fk_portfolio_user FOREIGN KEY (user_id) REFERENCES `user`(id) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS portfolio_snapshot (
    id                 BIGINT NOT NULL AUTO_INCREMENT,
    portfolio_id       BIGINT NOT NULL,
    user_id            BIGINT NOT NULL,
    version            INT NOT NULL,
    request_id         VARCHAR(128) NOT NULL,
    as_of              VARCHAR(32) NOT NULL,
    source             VARCHAR(32) NOT NULL,
    valuation_currency VARCHAR(8) NOT NULL,
    total_value        VARCHAR(80) NULL,
    positions_json     LONGTEXT NOT NULL,
    content_hash       CHAR(64) NOT NULL,
    created_at         {TS},
    PRIMARY KEY (id),
    UNIQUE KEY uq_portfolio_snapshot_version (portfolio_id, version),
    UNIQUE KEY uq_portfolio_snapshot_request (portfolio_id, request_id),
    KEY idx_portfolio_snapshot_user (user_id, portfolio_id, version),
    CONSTRAINT fk_portfolio_snapshot_portfolio FOREIGN KEY (portfolio_id) REFERENCES portfolio(id) ON DELETE CASCADE,
    CONSTRAINT fk_portfolio_snapshot_user FOREIGN KEY (user_id) REFERENCES `user`(id) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS strategy (
    id                  BIGINT NOT NULL AUTO_INCREMENT,
    user_id             BIGINT NOT NULL,
    name                VARCHAR(191) NOT NULL,
    description         TEXT NOT NULL,
    status              VARCHAR(16) NOT NULL DEFAULT 'draft' CHECK (status IN (
                            'draft','shadow','active','paused','archived'
                        )),
    current_revision_id BIGINT NULL,
    client_request_id   VARCHAR(128) NULL,
    created_at          {TS},
    updated_at          {TS},
    PRIMARY KEY (id),
    UNIQUE KEY uq_strategy_user_request (user_id, client_request_id),
    KEY idx_strategy_user_status (user_id, status, id),
    CONSTRAINT fk_strategy_user FOREIGN KEY (user_id) REFERENCES `user`(id) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS strategy_revision (
    id                   BIGINT NOT NULL AUTO_INCREMENT,
    strategy_id          BIGINT NOT NULL,
    user_id              BIGINT NOT NULL,
    version              INT NOT NULL,
    definition_json      LONGTEXT NOT NULL,
    definition_hash      CHAR(64) NOT NULL,
    state                VARCHAR(16) NOT NULL DEFAULT 'draft' CHECK (state IN ('draft','validated','published')),
    based_on_revision_id BIGINT NULL,
    created_by_type      VARCHAR(32) NOT NULL DEFAULT 'user',
    change_note          VARCHAR(2048) NOT NULL DEFAULT '',
    created_at           {TS},
    PRIMARY KEY (id),
    UNIQUE KEY uq_strategy_revision_version (strategy_id, version),
    UNIQUE KEY uq_strategy_revision_hash (strategy_id, definition_hash),
    KEY idx_strategy_revision_user (user_id, strategy_id, version),
    CONSTRAINT fk_strategy_revision_strategy FOREIGN KEY (strategy_id) REFERENCES strategy(id) ON DELETE CASCADE,
    CONSTRAINT fk_strategy_revision_user FOREIGN KEY (user_id) REFERENCES `user`(id) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS automation_task (
    id              BIGINT NOT NULL AUTO_INCREMENT,
    user_id         BIGINT NOT NULL,
    name            TEXT NOT NULL,
    description     TEXT NOT NULL,
    task_type       VARCHAR(64) NOT NULL,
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
    exec_lease_until DATETIME NULL,
    schedule_requeue_pending TINYINT NOT NULL DEFAULT 0,
    definition      LONGTEXT NULL,
    source          VARCHAR(64) NOT NULL DEFAULT 'custom',
    template_id     VARCHAR(64) NULL,
    plugin          VARCHAR(128) NULL,
    strategy_id     BIGINT NULL,
    strategy_revision_id BIGINT NULL,
    portfolio_id    BIGINT NULL,
    definition_version BIGINT NOT NULL DEFAULT 0,
    bot_id          BIGINT NULL,
    created_at      {TS},
    PRIMARY KEY (id),
    KEY idx_automation_task_user (user_id),
    KEY idx_automation_task_user_bot (user_id, bot_id),
    KEY idx_automation_task_strategy (strategy_id, strategy_revision_id),
    CONSTRAINT fk_automation_task_user FOREIGN KEY (user_id) REFERENCES `user`(id) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS automation_task_version (
    id                   BIGINT NOT NULL AUTO_INCREMENT,
    task_id              BIGINT NOT NULL,
    user_id              BIGINT NOT NULL,
    version              BIGINT NOT NULL,
    content_json         LONGTEXT NOT NULL,
    content_hash         CHAR(64) NOT NULL,
    strategy_revision_id BIGINT NULL,
    created_by           VARCHAR(64) NOT NULL DEFAULT 'system',
    change_note          VARCHAR(2048) NOT NULL DEFAULT '',
    created_at           {TS},
    PRIMARY KEY (id),
    UNIQUE KEY uq_automation_task_version (task_id, version),
    KEY idx_automation_task_version_user (user_id, task_id, version),
    CONSTRAINT fk_automation_task_version_task FOREIGN KEY (task_id) REFERENCES automation_task(id) ON DELETE CASCADE,
    CONSTRAINT fk_automation_task_version_user FOREIGN KEY (user_id) REFERENCES `user`(id) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS subagent_registry (
    id                   BIGINT NOT NULL AUTO_INCREMENT,
    name                 VARCHAR(64) NOT NULL,
    display_name         VARCHAR(128) NOT NULL,
    description          VARCHAR(512) NOT NULL,
    enabled              TINYINT(1) NOT NULL DEFAULT 1 CHECK (enabled IN (0, 1)),
    agent_type           VARCHAR(32) NOT NULL DEFAULT 'executor',
    model_alias          VARCHAR(64) NULL,
    constraint_file      VARCHAR(255) NULL,
    prompt_override      TEXT NULL,
    tool_whitelist       JSON NOT NULL,
    tool_groups_override JSON NULL,
    readonly             TINYINT(1) NOT NULL DEFAULT 1 CHECK (readonly IN (0, 1)),
    max_react_steps      INT NOT NULL DEFAULT 8,
    token_quota          JSON NULL,
    timeout_seconds      INT NOT NULL DEFAULT 120,
    audit_level          VARCHAR(16) NOT NULL DEFAULT 'strict' CHECK (audit_level IN ('strict','trace','summary')),
    fallback_policy      JSON NULL,
    params_schema        JSON NULL,
    created_at           {TS},
    updated_at           {TS},
    version              BIGINT NOT NULL DEFAULT 1,
    PRIMARY KEY (id),
    UNIQUE KEY uq_subagent_registry_name (name),
    KEY idx_subagent_registry_enabled (enabled, name)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS subagent_registry_version (
    id            BIGINT NOT NULL AUTO_INCREMENT,
    subagent_id   BIGINT NOT NULL,
    version       BIGINT NOT NULL,
    snapshot_json LONGTEXT NOT NULL,
    content_hash  CHAR(64) NOT NULL,
    created_by    VARCHAR(64) NOT NULL DEFAULT 'system',
    change_note   VARCHAR(2048) NOT NULL DEFAULT '',
    created_at    {TS},
    PRIMARY KEY (id),
    UNIQUE KEY uq_subagent_registry_version (subagent_id, version),
    KEY idx_subagent_registry_version_lookup (subagent_id, version),
    CONSTRAINT fk_subagent_registry_version_registry
        FOREIGN KEY (subagent_id) REFERENCES subagent_registry(id) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS strategy_binding (
    id                   BIGINT NOT NULL AUTO_INCREMENT,
    user_id              BIGINT NOT NULL,
    strategy_id          BIGINT NOT NULL,
    strategy_revision_id BIGINT NOT NULL,
    portfolio_id         BIGINT NULL,
    automation_task_id   BIGINT NULL,
    binding_key          VARCHAR(191) NOT NULL,
    status               VARCHAR(16) NOT NULL DEFAULT 'active' CHECK (status IN ('active','paused','archived')),
    created_at           {TS},
    updated_at           {TS},
    PRIMARY KEY (id),
    UNIQUE KEY uq_strategy_binding_key (user_id, binding_key),
    UNIQUE KEY uq_strategy_binding_task (automation_task_id),
    KEY idx_strategy_binding_strategy (user_id, strategy_id, status),
    CONSTRAINT fk_strategy_binding_user FOREIGN KEY (user_id) REFERENCES `user`(id) ON DELETE CASCADE,
    CONSTRAINT fk_strategy_binding_strategy FOREIGN KEY (strategy_id) REFERENCES strategy(id) ON DELETE CASCADE,
    CONSTRAINT fk_strategy_binding_revision FOREIGN KEY (strategy_revision_id) REFERENCES strategy_revision(id) ON DELETE CASCADE,
    CONSTRAINT fk_strategy_binding_portfolio FOREIGN KEY (portfolio_id) REFERENCES portfolio(id) ON DELETE SET NULL,
    CONSTRAINT fk_strategy_binding_task FOREIGN KEY (automation_task_id) REFERENCES automation_task(id) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS automation_run (
    id               BIGINT NOT NULL AUTO_INCREMENT,
    task_id          BIGINT NULL,
    user_id          BIGINT NULL,
    task_name        TEXT NULL,
    status           VARCHAR(32) NOT NULL CHECK (status IN (
                       {AUTOMATION_RUN_STATUS_VALUES_SQL}
                     )),
    `trigger`        VARCHAR(32) NOT NULL DEFAULT 'schedule',
    started_at       {TS_NULL},
    finished_at      {TS_NULL},
    output_path      TEXT NULL,
    output_name      TEXT NULL,
    error            TEXT NULL,
    warning          TEXT NULL,
    sentinel_results LONGTEXT NULL,
    outcome_status   VARCHAR(16) NULL CHECK (outcome_status IN (
                         'success','partial','emergency'
                       )),
    report_quality_score DOUBLE NULL,
    report_quality_band VARCHAR(16) NULL,
    pending_question TEXT NULL,
    pending_choices  TEXT NULL,
    confirm_answer   TEXT NULL,
    confirmed_at     {TS_NULL},
    pending_proposal TEXT NULL,
    proposal_status  TEXT NULL,
    strategy_id      BIGINT NULL,
    strategy_revision_id BIGINT NULL,
    portfolio_snapshot_id BIGINT NULL,
    strategy_hash    CHAR(64) NULL,
    schedule_requeue TINYINT NOT NULL DEFAULT 0,
    created_at       {TS},
    PRIMARY KEY (id),
    KEY idx_automation_run_task (task_id),
    KEY idx_automation_run_user (user_id),
    KEY idx_automation_run_strategy (strategy_id, strategy_revision_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS automation_task_feedback (
    id         BIGINT NOT NULL AUTO_INCREMENT,
    task_id    BIGINT NOT NULL,
    run_id     BIGINT NOT NULL,
    user_id    BIGINT NOT NULL,
    helpful    TINYINT(1) NULL CHECK (helpful IN (0, 1)),
    comment    TEXT NOT NULL,
    created_at {TS},
    PRIMARY KEY (id),
    UNIQUE KEY uq_automation_task_feedback_run_user (user_id, run_id),
    KEY idx_automation_task_feedback_task (user_id, task_id, id),
    CONSTRAINT fk_automation_task_feedback_task
        FOREIGN KEY (task_id) REFERENCES automation_task(id) ON DELETE CASCADE,
    CONSTRAINT fk_automation_task_feedback_run
        FOREIGN KEY (run_id) REFERENCES automation_run(id) ON DELETE CASCADE,
    CONSTRAINT fk_automation_task_feedback_user
        FOREIGN KEY (user_id) REFERENCES `user`(id) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS screen_badcase (
    id                BIGINT NOT NULL AUTO_INCREMENT,
    created_at        DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
    tool              VARCHAR(64) NULL,
    user_id           INT NULL,
    surface           VARCHAR(32) NOT NULL CHECK (surface IN ('chat', 'automation')),
    trace_id          VARCHAR(64) NULL,
    task_id           BIGINT NULL,
    raw_query         TEXT NOT NULL,
    stage             VARCHAR(32) NOT NULL,
    fail_code         VARCHAR(48) NOT NULL,
    reason            VARCHAR(512) NOT NULL,
    parsed_contract   TEXT NULL,
    upstream_response TEXT NULL,
    reviewed          TINYINT(1) NOT NULL DEFAULT 0 CHECK (reviewed IN (0, 1)),
    review_note       VARCHAR(1024) NULL,
    fail_category     VARCHAR(32) NOT NULL DEFAULT 'upstream',
    call_id           VARCHAR(64) NULL,
    owner             VARCHAR(64) NULL,
    fix_version       VARCHAR(128) NULL,
    regression_sample TEXT NULL,
    verified          TINYINT(1) NOT NULL DEFAULT 0 CHECK (verified IN (0, 1)),
    record_source     VARCHAR(32) NOT NULL DEFAULT 'prod',
    PRIMARY KEY (id),
    CONSTRAINT chk_screen_badcase_stage CHECK (stage IN (
        'intent_parse','executor_route','upstream_reject','empty_result',
        'tool_call','upstream_io'
    )),
    CONSTRAINT chk_screen_badcase_fail_code CHECK (fail_code IN (
        'intent_unknown','field_unsupported','value_out_of_range',
        'composite_untranslatable','upstream_reject','empty_result',
        'policy_blocked','tool_exception','upstream_unreachable',
        'upstream_timeout','upstream_http_error',
        'validation','translation','semantic_mismatch'
    )),
    CONSTRAINT chk_screen_badcase_fail_category CHECK (fail_category IN (
        'validation','translation','upstream','semantic_mismatch'
    )),
    KEY idx_screen_badcase_fail_code (fail_code),
    KEY idx_screen_badcase_reviewed_created (reviewed, created_at),
    KEY idx_screen_badcase_tool_created (tool, created_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS strategy_evaluation (
    id                   BIGINT NOT NULL AUTO_INCREMENT,
    user_id              BIGINT NOT NULL,
    strategy_id          BIGINT NOT NULL,
    strategy_revision_id BIGINT NOT NULL,
    run_id               BIGINT NOT NULL,
    horizon              VARCHAR(64) NOT NULL,
    benchmark            VARCHAR(64) NULL,
    status               VARCHAR(16) NOT NULL DEFAULT 'pending' CHECK (status IN (
                             'pending','processing','completed','failed','cancelled'
                         )),
    contract_json        LONGTEXT NOT NULL,
    metrics_json         LONGTEXT NOT NULL,
    outcome_json         LONGTEXT NOT NULL,
    evidence_json        LONGTEXT NOT NULL,
    error                TEXT NULL,
    user_rating          TINYINT NULL CHECK (user_rating BETWEEN 1 AND 5),
    user_feedback        TEXT NULL,
    evaluated_at         {TS_NULL},
    created_at           {TS},
    updated_at           {TS},
    PRIMARY KEY (id),
    UNIQUE KEY uq_strategy_evaluation_run_horizon (run_id, horizon),
    KEY idx_strategy_evaluation_due (user_id, status, id),
    CONSTRAINT fk_strategy_evaluation_user FOREIGN KEY (user_id) REFERENCES `user`(id) ON DELETE CASCADE,
    CONSTRAINT fk_strategy_evaluation_strategy FOREIGN KEY (strategy_id) REFERENCES strategy(id) ON DELETE CASCADE,
    CONSTRAINT fk_strategy_evaluation_revision FOREIGN KEY (strategy_revision_id) REFERENCES strategy_revision(id) ON DELETE CASCADE,
    CONSTRAINT fk_strategy_evaluation_run FOREIGN KEY (run_id) REFERENCES automation_run(id) ON DELETE CASCADE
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
                   'wechat','feishu','dingtalk','email','qq','telegram'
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
                      'pending','sent','failed','expired','delivering','outcome_unknown'
                  )),
    attempt_count INT NOT NULL DEFAULT 0,
    next_attempt_at {TS_NULL},
    max_attempts  INT NOT NULL DEFAULT 3,
    backoff_seconds DOUBLE NOT NULL DEFAULT 3,
    idempotency_key VARCHAR(128) NOT NULL,
    automation_run_id BIGINT NULL,
    last_error    TEXT NULL,
    created_at    {TS},
    sent_at       {TS_NULL},
    PRIMARY KEY (id),
    UNIQUE KEY uq_notification_outbox_idempotency (idempotency_key),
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

CREATE TABLE IF NOT EXISTS artifact_share (
    token       CHAR(32) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
    user_id     INT NOT NULL,
    task_id     BIGINT NOT NULL,
    run_id      BIGINT NOT NULL,
    rel_path    VARCHAR(512) COLLATE utf8mb4_bin NOT NULL,
    created_at  DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
    revoked_at  DATETIME(6) NULL,
    PRIMARY KEY (token),
    UNIQUE KEY uq_artifact_share_run_path (user_id, task_id, run_id, rel_path)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS chat_share (
    id          BIGINT NOT NULL AUTO_INCREMENT,
    token       CHAR(16) NOT NULL,
    user_id     INT NOT NULL,
    session_id  VARCHAR(64) NOT NULL,
    title       VARCHAR(200) NULL,
    message_ids JSON NOT NULL,
    status      VARCHAR(16) NOT NULL DEFAULT 'active' CHECK (status IN ('active','closed')),
    created_at  DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
    closed_at   DATETIME(6) NULL,
    PRIMARY KEY (id),
    UNIQUE KEY uq_chat_share_token (token),
    KEY idx_chat_share_user_created (user_id, created_at)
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

CREATE TABLE IF NOT EXISTS chat_gate_config (
    id         TINYINT UNSIGNED NOT NULL,
    payload    JSON NOT NULL,
    updated_by BIGINT NULL,
    updated_at DATETIME NOT NULL,
    PRIMARY KEY (id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS chat_gate_config_audit (
    id         BIGINT NOT NULL AUTO_INCREMENT,
    config_key VARCHAR(64) NOT NULL,
    old_value  VARCHAR(64) NOT NULL,
    new_value  VARCHAR(64) NOT NULL,
    changed_by BIGINT NOT NULL,
    changed_at DATETIME NOT NULL,
    PRIMARY KEY (id),
    KEY idx_chat_gate_audit_key_time (config_key, changed_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS knowledge_doc (
    id          BIGINT NOT NULL AUTO_INCREMENT,
    user_id     BIGINT NOT NULL,
    rel_path    VARCHAR(512) NOT NULL,
    kind        VARCHAR(16) NOT NULL DEFAULT 'automation',
    title       TEXT NULL,
    task_id     BIGINT NULL,
    run_id      BIGINT NULL,
    doc_date    VARCHAR(16) NULL,
    sha256      CHAR(64) NOT NULL,
    status      VARCHAR(16) NOT NULL DEFAULT 'pending',
    error       TEXT NULL,
    entity_count INT NOT NULL DEFAULT 0,
    relation_pending INT NOT NULL DEFAULT 0,
    created_at  {TS},
    updated_at  {TS_NULL},
    PRIMARY KEY (id),
    UNIQUE KEY uq_knowledge_doc_user_path (user_id, rel_path),
    KEY idx_knowledge_doc_user_task (user_id, task_id),
    KEY idx_knowledge_doc_status (status)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS knowledge_entity (
    id          BIGINT NOT NULL AUTO_INCREMENT,
    user_id     BIGINT NOT NULL,
    entity_type VARCHAR(16) NOT NULL,
    code        VARCHAR(64) NULL,
    name        VARCHAR(256) NOT NULL,
    meta        TEXT NULL,
    doc_count   INT NOT NULL DEFAULT 0,
    mention_total INT NOT NULL DEFAULT 0,
    first_seen  VARCHAR(32) NULL,
    last_seen   VARCHAR(32) NULL,
    created_at  {TS},
    updated_at  {TS_NULL},
    PRIMARY KEY (id),
    UNIQUE KEY uq_knowledge_entity_user_type_key (user_id, entity_type, code, name),
    KEY idx_knowledge_entity_user_type (user_id, entity_type),
    KEY idx_knowledge_entity_user_doc_count (user_id, doc_count)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS knowledge_edge (
    id          BIGINT NOT NULL AUTO_INCREMENT,
    user_id     BIGINT NOT NULL,
    source_id   BIGINT NOT NULL,
    target_id   BIGINT NOT NULL,
    source_kind VARCHAR(8) NOT NULL,
    target_kind VARCHAR(8) NOT NULL,
    rel_type    VARCHAR(24) NOT NULL,
    weight      INT NOT NULL DEFAULT 1,
    doc_ids     TEXT NULL,
    relation_note TEXT NULL,
    relation_type VARCHAR(32) NULL,
    relation_checked INT NOT NULL DEFAULT 0,
    created_at  {TS},
    PRIMARY KEY (id),
    UNIQUE KEY uq_knowledge_edge_pair (
        user_id, source_kind, source_id, target_kind, target_id, rel_type
    ),
    KEY idx_knowledge_edge_user_rel (user_id, rel_type),
    KEY idx_knowledge_edge_user_source (user_id, source_kind, source_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
"""

from .workflow_signal_schema import signal_ddl

MYSQL_SCHEMA += signal_ddl(True)
MYSQL_TABLES.extend(["signal_state", "signal_history"])

from .script_field_schema import script_field_ddl

MYSQL_SCHEMA += script_field_ddl(True)
MYSQL_TABLES.append("script_field_cache")

# 渠道安装只留凭证。盯盘配额和 QQ/飞书绑定在 ext_watch_install。
# 历史迁移 20260924 / 20260925 保持原样；旧库用 20260927_ext_watch_install.sql 拆列。
EXT_WATCH_INSTALL_MYSQL_DDL = """
CREATE TABLE IF NOT EXISTS ext_watch_install (
  install_id       VARCHAR(40)  NOT NULL,
  quota_watch      INT          NOT NULL DEFAULT 10,
  qq_app_id        VARCHAR(128) NULL,
  qq_secret_enc    TEXT         NULL,
  qq_user_openid   VARCHAR(255) NULL,
  qq_bind_task_id  VARCHAR(255) NULL,
  qq_bind_key      TEXT         NULL,
  fs_app_id        VARCHAR(128) NULL,
  fs_secret_enc    TEXT         NULL,
  fs_user_openid   VARCHAR(255) NULL,
  fs_bind_device_code TEXT      NULL,
  PRIMARY KEY (install_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
"""

EXT_WATCH_MYSQL_DDL = """
CREATE TABLE IF NOT EXISTS ext_install (
  install_id       VARCHAR(40)  NOT NULL,
  secret_hash      CHAR(64)     NOT NULL,
  display_name     VARCHAR(64)  NULL,
  notify_default   JSON         NULL,
  status           VARCHAR(16)  NOT NULL DEFAULT 'active',
  created_at       VARCHAR(32)  NOT NULL,
  last_seen_at     VARCHAR(32)  NULL,
  PRIMARY KEY (install_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
""" + EXT_WATCH_INSTALL_MYSQL_DDL + """

CREATE TABLE IF NOT EXISTS ext_watch (
  watch_id           VARCHAR(40)  NOT NULL,
  install_id         VARCHAR(40)  NOT NULL,
  client_ref         VARCHAR(64)  NULL,
  symbol             VARCHAR(32)  NOT NULL,
  market             VARCHAR(16)  NOT NULL DEFAULT 'A',
  condition_json     JSON         NOT NULL,
  condition_text     VARCHAR(255) NOT NULL,
  notify_json        JSON         NOT NULL,
  status             VARCHAR(16)  NOT NULL DEFAULT 'enabled',
  interval_sec       INT          NOT NULL DEFAULT 300,
  note               VARCHAR(255) NULL,
  last_checked_at    VARCHAR(32)  NULL,
  last_hit_at        VARCHAR(32)  NULL,
  hit_count          INT          NOT NULL DEFAULT 0,
  notify_count_today INT          NOT NULL DEFAULT 0,
  notify_date        VARCHAR(10)  NULL,
  created_at         VARCHAR(32)  NOT NULL,
  updated_at         VARCHAR(32)  NOT NULL,
  PRIMARY KEY (watch_id),
  UNIQUE KEY uk_install_client (install_id, client_ref),
  KEY idx_status (status)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS ext_watch_event (
  id            BIGINT AUTO_INCREMENT PRIMARY KEY,
  watch_id      VARCHAR(40) NOT NULL,
  install_id    VARCHAR(40) NOT NULL,
  checked_at    VARCHAR(32) NOT NULL,
  result        VARCHAR(16) NOT NULL,   -- hit / error
  payload_json  JSON        NULL,
  notified      TINYINT     NOT NULL DEFAULT 0,
  notify_result VARCHAR(64) NULL,
  created_at    VARCHAR(32) NOT NULL,
  KEY idx_watch_time (watch_id, checked_at),
  KEY idx_install_time (install_id, checked_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
"""
MYSQL_SCHEMA += EXT_WATCH_MYSQL_DDL
MYSQL_TABLES.extend(
    ["ext_watch_event", "ext_watch", "ext_watch_install", "ext_install"]
)

# Daily channel usage; matches the production table and 20260923 migration.
EXT_CHANNEL_USAGE_MYSQL_DDL = """
CREATE TABLE IF NOT EXISTS ext_channel_usage (
  id          BIGINT NOT NULL AUTO_INCREMENT,
  ext_id_hash CHAR(64) NOT NULL,
  usage_date  DATE NOT NULL,
  cnt         INT NOT NULL DEFAULT 0,
  created_at  TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
  updated_at  TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  user_id     BIGINT NULL,
  PRIMARY KEY (id),
  UNIQUE KEY uk_ext_date (ext_id_hash, usage_date)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
"""
MYSQL_SCHEMA += EXT_CHANNEL_USAGE_MYSQL_DDL
MYSQL_TABLES.append("ext_channel_usage")

# Step A: additive, repeatable DDL; no backfill and no changes to legacy tables.
# Binary keys preserve the exact UTF-8 identity (including case/trailing spaces).
# Sizes allow the existing 40/64-character limits at four UTF-8 bytes per char.
# Empty client_ref is the installation fallback, never NULL (unique-key semantics).
EXT_CHANNEL_IDENTITY_MYSQL_DDL = """
CREATE TABLE IF NOT EXISTS ext_channel_identity (
  install_id   VARBINARY(160) NOT NULL,
  client_ref   VARBINARY(256) NOT NULL DEFAULT '',
  user_id      BIGINT NOT NULL,
  created_at   VARCHAR(32) NOT NULL,
  last_seen_at VARCHAR(32) NOT NULL,
  PRIMARY KEY (install_id, client_ref),
  UNIQUE KEY uk_channel_identity_user (user_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
"""
MYSQL_SCHEMA += EXT_CHANNEL_IDENTITY_MYSQL_DDL
MYSQL_TABLES.append("ext_channel_identity")

# Step B: install-level ownership applies to current and future sub-identities.
# All claim timestamps are UTC; raw pairing codes and IPs are not stored.
EXT_CHANNEL_CLAIM_MYSQL_DDL = """
CREATE TABLE IF NOT EXISTS ext_install_claim (
  install_id    VARBINARY(160) NOT NULL,
  owner_user_id BIGINT NOT NULL,
  claimed_at    DATETIME NOT NULL,
  PRIMARY KEY (install_id),
  KEY idx_install_claim_owner (owner_user_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS ext_claim_code (
  code_hash       CHAR(64) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
  owner_user_id   BIGINT NOT NULL,
  created_at      DATETIME NOT NULL,
  expires_at      DATETIME NOT NULL,
  used_at         DATETIME NULL,
  used_install_id VARBINARY(160) NULL,
  revoked_at      DATETIME NULL,
  PRIMARY KEY (code_hash),
  KEY idx_claim_code_owner (owner_user_id),
  KEY idx_claim_code_expiry (expires_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS ext_claim_rate (
  bucket_key   CHAR(64) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
  window_start BIGINT NOT NULL,
  attempts     INT NOT NULL DEFAULT 0,
  PRIMARY KEY (bucket_key)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
"""
MYSQL_SCHEMA += EXT_CHANNEL_CLAIM_MYSQL_DDL
MYSQL_TABLES.extend(["ext_install_claim", "ext_claim_code", "ext_claim_rate"])

# mybot 独立站点用的注册表和运行记录。无外键，避免打乱既有 TRUNCATE 顺序。
MYSQL_SCHEMA += """
CREATE TABLE IF NOT EXISTS mybot (
    id              BIGINT NOT NULL AUTO_INCREMENT,
    user_id         BIGINT NOT NULL,
    name            VARCHAR(64) NOT NULL,
    persona         TEXT NOT NULL,
    work_agreement_json TEXT,
    enabled         TINYINT(1) NOT NULL DEFAULT 1,
    expert_mounted  TINYINT(1) NOT NULL DEFAULT 1,
    delivery_peer_bot_id BIGINT NULL,
    icon            VARCHAR(191) NULL,
    created_at      DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at      DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
    PRIMARY KEY (id),
    KEY idx_mybot_user (user_id, id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS mybot_run (
    id           BIGINT NOT NULL AUTO_INCREMENT,
    user_id      BIGINT NOT NULL,
    bot_id       BIGINT NOT NULL,
    status       VARCHAR(16) NOT NULL,
    user_message TEXT NOT NULL,
    answer       MEDIUMTEXT NULL,
    error        TEXT NULL,
    proposal_id  BIGINT NULL,
    progress_json TEXT NULL,
    stream_json  MEDIUMTEXT NULL,
    origin       VARCHAR(16) NOT NULL DEFAULT 'message',
    schedule_task_id BIGINT NULL,
    peer_call_id VARCHAR(64) NULL,
    peer_bot_id  BIGINT NULL,
    client_request_id VARCHAR(128) CHARACTER SET ascii COLLATE ascii_bin NULL,
    request_fingerprint CHAR(64) NULL,
    execution_owner VARCHAR(64) NULL,
    execution_lease_until DATETIME NULL,
    created_at   DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    finished_at  DATETIME NULL,
    PRIMARY KEY (id),
    KEY idx_mybot_run_bot (bot_id, id),
    KEY idx_mybot_run_user (user_id, id),
    KEY idx_mybot_run_schedule (schedule_task_id, id),
    KEY idx_mybot_run_peer (peer_call_id),
    KEY idx_mybot_run_recovery (status, execution_lease_until, created_at),
    UNIQUE KEY uq_mybot_message_request (user_id, bot_id, client_request_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS mybot_task_approval (
    id            BIGINT NOT NULL AUTO_INCREMENT,
    user_id       BIGINT NOT NULL,
    bot_id        BIGINT NOT NULL,
    kind          VARCHAR(32) NOT NULL,
    fingerprint   CHAR(64) NOT NULL,
    payload_json  MEDIUMTEXT NOT NULL,
    card_text     TEXT NOT NULL,
    status        VARCHAR(16) NOT NULL,
    reuse_task_id BIGINT NULL,
    actor         VARCHAR(32) NOT NULL,
    run_id        BIGINT NULL,
    task_id       BIGINT NULL,
    created_at    DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    approved_at   DATETIME NULL,
    consumed_at   DATETIME NULL,
    PRIMARY KEY (id),
    KEY idx_mybot_task_approval_open (user_id, bot_id, kind, fingerprint, status)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS library_item (
    id           BIGINT NOT NULL AUTO_INCREMENT,
    user_id      BIGINT NOT NULL,
    bot_id       BIGINT NOT NULL,
    kind         VARCHAR(16) NOT NULL,
    title        VARCHAR(191) NOT NULL,
    summary      TEXT NULL,
    url          TEXT NULL,
    storage_key  VARCHAR(255) NULL,
    mime         VARCHAR(128) NULL,
    size_bytes   BIGINT NULL,
    source       VARCHAR(32) NOT NULL,
    source_ref   VARCHAR(64) NOT NULL,
    created_at   DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (id),
    UNIQUE KEY uq_library_item_ref (user_id, bot_id, source, source_ref),
    KEY idx_library_item_bot (user_id, bot_id, id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS mybot_page_share (
    id BIGINT NOT NULL AUTO_INCREMENT,
    user_id BIGINT NOT NULL,
    bot_id BIGINT NOT NULL,
    library_item_id BIGINT NOT NULL,
    title VARCHAR(191) NOT NULL,
    markdown MEDIUMTEXT NOT NULL,
    token VARCHAR(43) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
    created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    revoked_at DATETIME NULL,
    PRIMARY KEY (id),
    UNIQUE KEY uq_mybot_page_share_token (token),
    KEY idx_mybot_page_share_owner (user_id, bot_id, id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS expert_call (
    id               VARCHAR(64) NOT NULL,
    user_id          BIGINT NOT NULL,
    bot_id           BIGINT NOT NULL,
    session_id       VARCHAR(128) NULL,
    idempotency_key  VARCHAR(128) NOT NULL,
    request_hash     CHAR(64) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
    status           VARCHAR(32) NOT NULL,
    answer_json      MEDIUMTEXT NULL,
    error_json       TEXT NULL,
    billing_json     TEXT NULL,
    tool_trace_json  TEXT NULL,
    request_json     MEDIUMTEXT NULL,
    created_at       DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at       DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
    PRIMARY KEY (id),
    UNIQUE KEY uq_expert_call_user_key (user_id, idempotency_key),
    KEY idx_expert_call_bot (bot_id, id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS mybot_route_decision (
    id                  BIGINT NOT NULL AUTO_INCREMENT,
    run_id              BIGINT NOT NULL,
    bank_version        VARCHAR(32) NOT NULL,
    answers_json        TEXT NOT NULL,
    confidence          DOUBLE NOT NULL,
    shadow_destination  VARCHAR(32) NOT NULL,
    live_destination    VARCHAR(16) NOT NULL,
    fallback            TINYINT(1) NOT NULL DEFAULT 0,
    corrected           TINYINT(1) NOT NULL DEFAULT 0,
    created_at          DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (id),
    KEY idx_mybot_route_decision_run (run_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS route_example (
    id              BIGINT NOT NULL AUTO_INCREMENT,
    text            TEXT NOT NULL,
    gold_route      VARCHAR(32) NOT NULL,
    source          VARCHAR(32) NOT NULL,
    status          VARCHAR(32) NOT NULL DEFAULT 'pending_review',
    bot_id          BIGINT NULL,
    user_id         BIGINT NULL,
    decision_id     BIGINT NULL,
    created_at      DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (id),
    KEY idx_route_example_gold (gold_route, status),
    KEY idx_route_example_dedupe (gold_route, text(191))
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS route_question_bank (
    id              BIGINT NOT NULL AUTO_INCREMENT,
    version         VARCHAR(32) NOT NULL,
    status          VARCHAR(32) NOT NULL,
    questions_json  MEDIUMTEXT NOT NULL,
    source          VARCHAR(32) NOT NULL DEFAULT 'builtin',
    created_by      BIGINT NULL,
    created_at      DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (id),
    UNIQUE KEY uq_route_question_bank_version (version),
    KEY idx_route_question_bank_status (status, id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS route_model_release (
    id              BIGINT NOT NULL AUTO_INCREMENT,
    bank_version    VARCHAR(32) NOT NULL,
    backend         VARCHAR(32) NOT NULL,
    checkpoint      VARCHAR(255) NULL,
    metrics_json    TEXT NOT NULL,
    active          TINYINT(1) NOT NULL DEFAULT 0,
    created_at      DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (id),
    KEY idx_route_model_release_active (active, id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS route_keyword (
    id              BIGINT NOT NULL AUTO_INCREMENT,
    group_name      VARCHAR(64) NOT NULL,
    pattern         VARCHAR(255) NOT NULL,
    match_type      VARCHAR(16) NOT NULL DEFAULT 'contains',
    destination     VARCHAR(16) NOT NULL,
    intent          VARCHAR(32) NOT NULL,
    reason          VARCHAR(64) NOT NULL,
    enabled         TINYINT(1) NOT NULL DEFAULT 1,
    priority        INT NOT NULL DEFAULT 0,
    source          VARCHAR(32) NOT NULL DEFAULT 'seed',
    created_at      DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at      DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
    PRIMARY KEY (id),
    UNIQUE KEY uq_route_keyword_group_pattern (group_name, pattern),
    KEY idx_route_keyword_group (group_name, enabled, priority, id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS route_trigger (
    id              BIGINT NOT NULL AUTO_INCREMENT,
    group_name      VARCHAR(64) NOT NULL,
    pattern         VARCHAR(255) NOT NULL,
    match_type      VARCHAR(16) NOT NULL DEFAULT 'contains',
    gold_route      VARCHAR(32) NOT NULL,
    source          VARCHAR(32) NOT NULL DEFAULT 'user_correct',
    enabled         TINYINT(1) NOT NULL DEFAULT 1,
    priority        INT NOT NULL DEFAULT 0,
    created_at      DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at      DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
    PRIMARY KEY (id),
    UNIQUE KEY uq_route_trigger_group_pattern (group_name, pattern),
    KEY idx_route_trigger_group (group_name, enabled, priority, id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS mybot_agent (
    id              BIGINT NOT NULL AUTO_INCREMENT,
    kind            VARCHAR(32) NOT NULL,
    display_name    VARCHAR(64) NOT NULL,
    icon_url        VARCHAR(512) NULL,
    open_url        VARCHAR(512) NOT NULL,
    enabled         TINYINT(1) NOT NULL DEFAULT 1,
    owner_user_id   BIGINT NULL,
    ref_bot_id      BIGINT NULL,
    created_at      DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at      DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
    PRIMARY KEY (id),
    UNIQUE KEY uq_mybot_agent_kind (kind)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS mybot_message_delivery (
    id              BIGINT NOT NULL AUTO_INCREMENT,
    message_id      BIGINT NOT NULL,
    direction       VARCHAR(8) NOT NULL,
    agent_id        BIGINT NOT NULL,
    expert_call_id  VARCHAR(64) NOT NULL,
    status          VARCHAR(32) NOT NULL DEFAULT 'sent',
    created_at      DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (id),
    UNIQUE KEY uq_mybot_delivery_call_dir (expert_call_id, direction),
    KEY idx_mybot_delivery_message (message_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS mybot_history_summary (
    user_id BIGINT NOT NULL,
    bot_id BIGINT NOT NULL,
    summary_text TEXT NOT NULL,
    covered_run_id BIGINT NOT NULL DEFAULT 0,
    summary_chars INT NOT NULL DEFAULT 0,
    updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
    PRIMARY KEY (user_id, bot_id),
    KEY idx_mybot_history_summary_bot (bot_id, covered_run_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS mybot_history_focus (
    user_id BIGINT NOT NULL,
    bot_id BIGINT NOT NULL,
    symbols_json TEXT NOT NULL,
    last_run_id BIGINT NOT NULL DEFAULT 0,
    updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
    PRIMARY KEY (user_id, bot_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS mybot_session (
    id BIGINT NOT NULL AUTO_INCREMENT,
    user_id BIGINT NOT NULL,
    bot_id BIGINT NOT NULL,
    compact_summary MEDIUMTEXT NOT NULL,
    first_kept_entry_id BIGINT NOT NULL DEFAULT 0,
    compact_pending TINYINT NOT NULL DEFAULT 0,
    created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
    PRIMARY KEY (id),
    UNIQUE KEY uq_mybot_session_owner (user_id, bot_id),
    KEY idx_mybot_session_bot (bot_id, id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS mybot_session_entry (
    id BIGINT NOT NULL AUTO_INCREMENT,
    session_id BIGINT NOT NULL,
    run_id BIGINT NULL,
    role VARCHAR(16) NOT NULL,
    content MEDIUMTEXT NOT NULL,
    created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (id),
    UNIQUE KEY uq_mybot_session_entry_run_role (run_id, role),
    KEY idx_mybot_session_entry_tail (session_id, id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS mybot_push_subscription (
    id BIGINT NOT NULL AUTO_INCREMENT,
    user_id BIGINT NOT NULL,
    endpoint TEXT NOT NULL,
    endpoint_hash CHAR(64) NOT NULL,
    p256dh VARCHAR(255) NOT NULL,
    auth VARCHAR(255) NOT NULL,
    created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
    PRIMARY KEY (id),
    UNIQUE KEY uq_mybot_push_endpoint (endpoint_hash),
    KEY idx_mybot_push_sub_user (user_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS mybot_push_pref (
    user_id BIGINT NOT NULL,
    all_finishes TINYINT(1) NOT NULL DEFAULT 0,
    updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
    PRIMARY KEY (user_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
"""
MYSQL_TABLES[0:0] = [
    "mybot_page_share",
    "mybot_session_entry",
    "mybot_session",
    "mybot_push_subscription",
    "mybot_push_pref",
    "mybot_task_approval",
    "library_item",
    "mybot_history_focus",
    "mybot_history_summary",
    "mybot_message_delivery",
    "mybot_agent",
    "route_trigger",
    "route_keyword",
    "route_model_release",
    "route_question_bank",
    "route_example",
    "mybot_route_decision",
    "expert_call",
    "mybot_run",
    "mybot",
    "mybot_model_pref",
]

from .connector_schema import CONNECTOR_TABLES, MYSQL_CONNECTOR_DDL

MYSQL_SCHEMA += MYSQL_CONNECTOR_DDL
MYSQL_TABLES[0:0] = list(CONNECTOR_TABLES)

from .skill_schema import skill_schema as _skill_schema
MYSQL_SCHEMA += _skill_schema(mysql=True)
MYSQL_TABLES[:0] = ['skill_audit', 'skill_version', 'skill_package', 'skill_bot_policy']

from .mybot_research_schema import research_schema as _research_schema
MYSQL_SCHEMA += _research_schema(mysql=True)
MYSQL_TABLES[:0] = ['mybot_research_revision']

from .mybot_turn_schema import turn_schema as _turn_schema, turn_tables as _turn_tables
MYSQL_SCHEMA += _turn_schema(mysql=True)
MYSQL_TABLES[:0] = list(_turn_tables())

from .mybot_transcript_schema import MYSQL_DDL as _mybot_transcript_ddl
MYSQL_SCHEMA += _mybot_transcript_ddl + ";\n"
MYSQL_TABLES[:0] = ["mybot_transcript_compaction"]

from .micro_research_schema import schema as _micro_schema, TABLES as _micro_tables
MYSQL_SCHEMA += _micro_schema(mysql=True)
MYSQL_TABLES[:0] = list(_micro_tables)

from .data_platform_sso_schema import schema as _data_platform_sso_schema
MYSQL_SCHEMA += _data_platform_sso_schema(mysql=True)
MYSQL_TABLES[:0] = ["data_platform_authorization_code"]

from .user_llm_schema import schema as _user_llm_schema, TABLES as _user_llm_tables
MYSQL_SCHEMA += _user_llm_schema(mysql=True)
MYSQL_TABLES[:0] = list(_user_llm_tables)

from .routine_webhook_schema import schema as _routine_webhook_schema, TABLES as _routine_webhook_tables
MYSQL_SCHEMA += _routine_webhook_schema(mysql=True)
MYSQL_TABLES[:0] = list(_routine_webhook_tables)

from .invstbot_device_push_schema import schema as _invstbot_device_push_schema, TABLES as _invstbot_device_push_tables
MYSQL_SCHEMA += _invstbot_device_push_schema(mysql=True)
MYSQL_TABLES[:0] = list(_invstbot_device_push_tables)

from .invstbot_approval_schema import schema as _invstbot_approval_schema, TABLES as _invstbot_approval_tables
MYSQL_SCHEMA += _invstbot_approval_schema(mysql=True)
MYSQL_TABLES[:0] = list(_invstbot_approval_tables)
