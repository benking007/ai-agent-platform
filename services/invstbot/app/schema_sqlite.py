"""myfund SQLite DDL and SQL fragments."""

SCHEMA = """
CREATE TABLE IF NOT EXISTS security_master (
    symbol VARCHAR(32),
    ts_code VARCHAR(32) PRIMARY KEY,
    name VARCHAR(64),
    name_en VARCHAR(128) NULL,
    market VARCHAR(32) NULL,
    asset_type VARCHAR(16),
    source VARCHAR(32),
    updated_at DOUBLE,
    instrument_type VARCHAR(16) NULL,
    governance_flag VARCHAR(16) NULL
);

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

CREATE TABLE IF NOT EXISTS user_investment_profile (
    user_id INTEGER PRIMARY KEY REFERENCES user(id) ON DELETE CASCADE,
    investment_goal TEXT NOT NULL DEFAULT '',
    risk_preference TEXT NOT NULL DEFAULT '',
    focus_areas TEXT NOT NULL DEFAULT '',
    analysis_habits TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS holdings (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id       INTEGER NOT NULL REFERENCES user(id) ON DELETE CASCADE,
    asset_type    TEXT NOT NULL CHECK (asset_type IN ('stock','hk','us','fund','gold')),
    gold_sub_type TEXT CHECK (gold_sub_type IN ('accumulated','physical')),
    symbol        TEXT NOT NULL,
    name          TEXT NOT NULL DEFAULT '',
    market        TEXT NOT NULL DEFAULT 'CN',
    currency      TEXT NOT NULL DEFAULT 'CNY',
    quantity      TEXT,
    cost_price    TEXT,
    cost_amount   TEXT,
    bank_code     TEXT,
    buy_date      TEXT,
    account       TEXT,
    note          TEXT,
    status        TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active','archived')),
    created_at    TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at    TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_holdings_user ON holdings(user_id, asset_type);

CREATE TABLE IF NOT EXISTS holding_transactions (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    holding_id INTEGER NOT NULL REFERENCES holdings(id) ON DELETE CASCADE,
    trade_date TEXT NOT NULL,
    type       TEXT NOT NULL CHECK (type IN ('buy','sell','dividend','split','fee')),
    quantity   TEXT,
    price      TEXT,
    fee        TEXT NOT NULL DEFAULT '0',
    note       TEXT,
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_txn_holding ON holding_transactions(holding_id);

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
    instrument_type TEXT NULL,
    governance_flag TEXT NULL,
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
    as_of      TEXT,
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

-- 模型目录。列名 price_per_1k_* 为历史名称，不改列。
-- 扣点除数是 2000（app.points.TOKENS_PER_PRICE_UNIT），有效单位为点 / 2000 token。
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
    price_per_1k_input    REAL NOT NULL DEFAULT 0.57,
    price_per_1k_output   REAL NOT NULL DEFAULT 2.30,
    thinking_level        TEXT NOT NULL DEFAULT 'high',
    step_reflect          INTEGER NOT NULL DEFAULT 1 CHECK (step_reflect IN (0, 1)),
    enabled               INTEGER NOT NULL DEFAULT 1 CHECK (enabled IN (0, 1)),
    sort_order            INTEGER NOT NULL DEFAULT 0,
    is_default            INTEGER NOT NULL DEFAULT 0 CHECK (is_default IN (0, 1)),
    catalog               TEXT NOT NULL DEFAULT 'myfund',
    created_at            TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at            TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_model_enabled_sort ON model(enabled, sort_order, id);
CREATE INDEX IF NOT EXISTS idx_model_catalog ON model(catalog, enabled, is_default);

-- MyBot 当前选用的模型 key。与 model.is_default（MyFund）无关。
CREATE TABLE IF NOT EXISTS mybot_model_pref (
    id            INTEGER PRIMARY KEY CHECK (id = 1),
    selected_key  TEXT NOT NULL,
    updated_at    TEXT NOT NULL DEFAULT (datetime('now'))
);

-- 用户点数账户与流水：所有扣减/充值都保留可审计记录。
CREATE TABLE IF NOT EXISTS user_point_account (
    user_id       INTEGER PRIMARY KEY REFERENCES user(id) ON DELETE CASCADE,
    balance       INTEGER NOT NULL DEFAULT 0,
    total_granted INTEGER NOT NULL DEFAULT 0,
    reserved      INTEGER NOT NULL DEFAULT 0,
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

CREATE TABLE IF NOT EXISTS pending_point_charge (
    ref_id     TEXT PRIMARY KEY,
    user_id    INTEGER NOT NULL,
    kind       TEXT NOT NULL,
    run_id     INTEGER,
    payload    TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_pending_point_charge_user
    ON pending_point_charge(user_id);

CREATE TABLE IF NOT EXISTS payment_order (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    ordernum    VARCHAR(191) NOT NULL COLLATE NOCASE UNIQUE,
    user_id     BIGINT NULL,
    money_raw   VARCHAR(64) NOT NULL,
    money_yuan  DECIMAL(12,2) NULL,
    title       VARCHAR(191) NULL,
    points      BIGINT NULL,
    status      VARCHAR(32) NOT NULL,
    raw_payload TEXT NULL,
    created_at  TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at  TEXT NOT NULL DEFAULT (datetime('now'))
);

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
    schedule_requeue_pending INTEGER NOT NULL DEFAULT 0,
    definition    TEXT NOT NULL DEFAULT '{}',
    source        TEXT NOT NULL DEFAULT 'custom',
    template_id   TEXT,
    plugin        TEXT,
    strategy_id   INTEGER,
    strategy_revision_id INTEGER,
    portfolio_id  INTEGER,
    definition_version INTEGER NOT NULL DEFAULT 0,
    bot_id        INTEGER,
    created_at    TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_automation_task_user ON automation_task(user_id);
CREATE INDEX IF NOT EXISTS idx_automation_task_user_bot
    ON automation_task(user_id, bot_id);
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
                     'waiting_proposal', 'confirmed', 'silent', 'no_hit',
                     'insufficient_points'
                 )),
    trigger      TEXT NOT NULL DEFAULT 'schedule',
    started_at   TEXT,
    finished_at  TEXT,
    output_path  TEXT,
    output_name  TEXT,
    error        TEXT,
    warning      TEXT,
    sentinel_results TEXT,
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
    schedule_requeue INTEGER NOT NULL DEFAULT 0,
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

CREATE TABLE IF NOT EXISTS screen_badcase (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at        TEXT NOT NULL DEFAULT (strftime('%Y-%m-%d %H:%M:%f', 'now')),
    tool              TEXT NULL,
    user_id           INTEGER,
    surface           TEXT NOT NULL CHECK (surface IN ('chat', 'automation')),
    trace_id          TEXT,
    task_id           INTEGER,
    raw_query         TEXT NOT NULL,
    stage             TEXT NOT NULL CHECK (stage IN (
                          'intent_parse', 'executor_route', 'upstream_reject', 'empty_result',
                          'tool_call', 'upstream_io'
                      )),
    fail_code         TEXT NOT NULL CHECK (fail_code IN (
                          'intent_unknown', 'field_unsupported', 'value_out_of_range',
                          'composite_untranslatable', 'upstream_reject', 'empty_result',
                          'policy_blocked', 'tool_exception', 'upstream_unreachable',
                          'upstream_timeout', 'upstream_http_error',
                          'validation', 'translation', 'semantic_mismatch'
                      )),
    reason            TEXT NOT NULL,
    parsed_contract   TEXT,
    upstream_response TEXT,
    reviewed          INTEGER NOT NULL DEFAULT 0 CHECK (reviewed IN (0, 1)),
    review_note       TEXT,
    fail_category     TEXT NOT NULL DEFAULT 'upstream' CHECK (fail_category IN (
                          'validation', 'translation', 'upstream', 'semantic_mismatch'
                      )),
    call_id           TEXT,
    owner             TEXT,
    fix_version       TEXT,
    regression_sample TEXT,
    verified          INTEGER NOT NULL DEFAULT 0 CHECK (verified IN (0, 1)),
    record_source     TEXT NOT NULL DEFAULT 'prod'
);
CREATE INDEX IF NOT EXISTS idx_screen_badcase_fail_code
    ON screen_badcase(fail_code);
CREATE INDEX IF NOT EXISTS idx_screen_badcase_reviewed_created
    ON screen_badcase(reviewed, created_at);
CREATE INDEX IF NOT EXISTS idx_screen_badcase_tool_created
    ON screen_badcase(tool, created_at);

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
                   'wechat', 'feishu', 'dingtalk', 'email', 'qq', 'telegram'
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
                      'pending', 'sent', 'failed', 'expired', 'delivering',
                      'outcome_unknown'
                  )),
    attempt_count INTEGER NOT NULL DEFAULT 0,
    next_attempt_at TEXT,
    max_attempts INTEGER NOT NULL DEFAULT 3,
    backoff_seconds REAL NOT NULL DEFAULT 3,
    idempotency_key TEXT NOT NULL UNIQUE,
    automation_run_id INTEGER,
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

CREATE TABLE IF NOT EXISTS artifact_share (
    token       TEXT PRIMARY KEY,
    user_id     INTEGER NOT NULL,
    task_id     INTEGER NOT NULL,
    run_id      INTEGER NOT NULL,
    rel_path    TEXT NOT NULL,
    created_at  TEXT NOT NULL DEFAULT (strftime('%Y-%m-%d %H:%M:%f', 'now')),
    revoked_at  TEXT,
    UNIQUE (user_id, task_id, run_id, rel_path)
);

CREATE TABLE IF NOT EXISTS chat_share (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    token       TEXT NOT NULL UNIQUE,
    user_id     INTEGER NOT NULL,
    session_id  TEXT NOT NULL,
    title       TEXT,
    message_ids TEXT NOT NULL,
    status      TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'closed')),
    created_at  TEXT NOT NULL DEFAULT (strftime('%Y-%m-%d %H:%M:%f', 'now')),
    closed_at   TEXT
);
CREATE INDEX IF NOT EXISTS idx_chat_share_user_created
    ON chat_share(user_id, created_at);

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

CREATE TABLE IF NOT EXISTS knowledge_doc (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id      INTEGER NOT NULL,
    rel_path     TEXT NOT NULL,
    kind         TEXT NOT NULL DEFAULT 'automation',
    title        TEXT,
    task_id      INTEGER,
    run_id       INTEGER,
    doc_date     TEXT,
    sha256       TEXT NOT NULL,
    status       TEXT NOT NULL DEFAULT 'pending',
    error        TEXT,
    entity_count INTEGER NOT NULL DEFAULT 0,
    relation_pending INTEGER NOT NULL DEFAULT 0,
    created_at   TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at   TEXT,
    UNIQUE (user_id, rel_path)
);
CREATE INDEX IF NOT EXISTS idx_knowledge_doc_user_task
    ON knowledge_doc(user_id, task_id);
CREATE INDEX IF NOT EXISTS idx_knowledge_doc_status ON knowledge_doc(status);

CREATE TABLE IF NOT EXISTS knowledge_entity (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id       INTEGER NOT NULL,
    entity_type   TEXT NOT NULL,
    code          TEXT,
    name          TEXT NOT NULL,
    meta          TEXT,
    doc_count     INTEGER NOT NULL DEFAULT 0,
    mention_total INTEGER NOT NULL DEFAULT 0,
    first_seen    TEXT,
    last_seen     TEXT,
    created_at    TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at    TEXT,
    UNIQUE (user_id, entity_type, code, name)
);
CREATE INDEX IF NOT EXISTS idx_knowledge_entity_user_type
    ON knowledge_entity(user_id, entity_type);
CREATE INDEX IF NOT EXISTS idx_knowledge_entity_user_doc_count
    ON knowledge_entity(user_id, doc_count);

CREATE TABLE IF NOT EXISTS knowledge_edge (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id     INTEGER NOT NULL,
    source_id   INTEGER NOT NULL,
    target_id   INTEGER NOT NULL,
    source_kind TEXT NOT NULL,
    target_kind TEXT NOT NULL,
    rel_type    TEXT NOT NULL,
    weight      INTEGER NOT NULL DEFAULT 1,
    doc_ids     TEXT,
    relation_note TEXT,
    relation_type VARCHAR(32),
    relation_checked INTEGER NOT NULL DEFAULT 0,
    created_at  TEXT NOT NULL DEFAULT (datetime('now')),
    UNIQUE (user_id, source_kind, source_id, target_kind, target_id, rel_type)
);
CREATE INDEX IF NOT EXISTS idx_knowledge_edge_user_rel
    ON knowledge_edge(user_id, rel_type);
CREATE INDEX IF NOT EXISTS idx_knowledge_edge_user_source
    ON knowledge_edge(user_id, source_kind, source_id);
"""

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
    "'waiting_proposal', 'confirmed', 'silent', 'no_hit', "
    "'insufficient_points'))"
)

_NOTIFICATION_DDL = """
CREATE TABLE IF NOT EXISTS notification_channel (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id    INTEGER NOT NULL REFERENCES user(id) ON DELETE CASCADE,
    platform   TEXT NOT NULL CHECK (platform IN (
                   'wechat', 'feishu', 'dingtalk', 'email', 'qq', 'telegram'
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
                      'pending', 'sent', 'failed', 'expired', 'delivering',
                      'outcome_unknown'
                  )),
    attempt_count INTEGER NOT NULL DEFAULT 0,
    next_attempt_at TEXT,
    max_attempts INTEGER NOT NULL DEFAULT 3,
    backoff_seconds REAL NOT NULL DEFAULT 3,
    idempotency_key TEXT NOT NULL UNIQUE,
    automation_run_id INTEGER,
    last_error    TEXT,
    created_at    TEXT NOT NULL DEFAULT (datetime('now')),
    sent_at       TEXT
);
CREATE INDEX IF NOT EXISTS idx_notification_outbox_user ON notification_outbox(user_id);
CREATE INDEX IF NOT EXISTS idx_notification_outbox_status ON notification_outbox(status);
"""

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

SCHEMA += """
CREATE TABLE IF NOT EXISTS mybot (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id         INTEGER NOT NULL,
    name            TEXT NOT NULL,
    persona         TEXT NOT NULL DEFAULT '',
    work_agreement_json TEXT,
    enabled         INTEGER NOT NULL DEFAULT 1,
    expert_mounted  INTEGER NOT NULL DEFAULT 1,
    delivery_peer_bot_id INTEGER,
    icon            TEXT,
    created_at      TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at      TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_mybot_user ON mybot(user_id, id);

CREATE TABLE IF NOT EXISTS mybot_run (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id      INTEGER NOT NULL,
    bot_id       INTEGER NOT NULL,
    status       TEXT NOT NULL,
    user_message TEXT NOT NULL,
    answer       TEXT,
    error        TEXT,
    proposal_id  INTEGER,
    progress_json TEXT,
    stream_json  TEXT,
    origin       TEXT NOT NULL DEFAULT 'message',
    schedule_task_id INTEGER,
    peer_call_id TEXT,
    peer_bot_id  INTEGER,
    client_request_id TEXT,
    request_fingerprint TEXT,
    execution_owner TEXT,
    execution_lease_until TEXT,
    created_at   TEXT NOT NULL DEFAULT (datetime('now')),
    finished_at  TEXT
);
CREATE INDEX IF NOT EXISTS idx_mybot_run_bot ON mybot_run(bot_id, id);
CREATE INDEX IF NOT EXISTS idx_mybot_run_user ON mybot_run(user_id, id);
CREATE INDEX IF NOT EXISTS idx_mybot_run_schedule ON mybot_run(schedule_task_id, id);
CREATE INDEX IF NOT EXISTS idx_mybot_run_peer ON mybot_run(peer_call_id);

-- 用户确认后才允许写入 bot 的定时 / 到价任务。不是 automation_task 本身。
CREATE TABLE IF NOT EXISTS mybot_task_approval (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id       INTEGER NOT NULL,
    bot_id        INTEGER NOT NULL,
    kind          TEXT NOT NULL,
    fingerprint   TEXT NOT NULL,
    payload_json  TEXT NOT NULL,
    card_text     TEXT NOT NULL,
    status        TEXT NOT NULL,
    reuse_task_id INTEGER,
    actor         TEXT NOT NULL,
    run_id        INTEGER,
    task_id       INTEGER,
    created_at    TEXT NOT NULL DEFAULT (datetime('now')),
    approved_at   TEXT,
    consumed_at   TEXT
);
CREATE INDEX IF NOT EXISTS idx_mybot_task_approval_open
    ON mybot_task_approval(user_id, bot_id, kind, fingerprint, status);

CREATE TABLE IF NOT EXISTS library_item (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id      INTEGER NOT NULL,
    bot_id       INTEGER NOT NULL,
    kind         TEXT NOT NULL,
    title        TEXT NOT NULL,
    summary      TEXT,
    url          TEXT,
    storage_key  TEXT,
    mime         TEXT,
    size_bytes   INTEGER,
    source       TEXT NOT NULL,
    source_ref   TEXT NOT NULL,
    created_at   TEXT NOT NULL DEFAULT (datetime('now')),
    UNIQUE (user_id, bot_id, source, source_ref)
);
CREATE INDEX IF NOT EXISTS idx_library_item_bot ON library_item(user_id, bot_id, id);

CREATE TABLE IF NOT EXISTS mybot_page_share (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    bot_id INTEGER NOT NULL,
    library_item_id INTEGER NOT NULL,
    title TEXT NOT NULL,
    markdown TEXT NOT NULL,
    token TEXT NOT NULL UNIQUE,
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    revoked_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_mybot_page_share_owner ON mybot_page_share(user_id, bot_id, id);

CREATE TABLE IF NOT EXISTS expert_call (
    id               TEXT PRIMARY KEY,
    user_id          INTEGER NOT NULL,
    bot_id           INTEGER NOT NULL,
    session_id       TEXT,
    idempotency_key  TEXT NOT NULL,
    request_hash     TEXT NOT NULL,
    status           TEXT NOT NULL,
    answer_json      TEXT,
    error_json       TEXT,
    billing_json     TEXT,
    tool_trace_json  TEXT,
    request_json     TEXT,
    created_at       TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at       TEXT NOT NULL DEFAULT (datetime('now')),
    UNIQUE (user_id, idempotency_key)
);
CREATE INDEX IF NOT EXISTS idx_expert_call_bot ON expert_call(bot_id, id);

CREATE TABLE IF NOT EXISTS mybot_route_decision (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id              INTEGER NOT NULL,
    bank_version        TEXT NOT NULL,
    answers_json        TEXT NOT NULL,
    confidence          REAL NOT NULL,
    shadow_destination  TEXT NOT NULL,
    live_destination    TEXT NOT NULL,
    fallback            INTEGER NOT NULL DEFAULT 0,
    corrected           INTEGER NOT NULL DEFAULT 0,
    created_at          TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_mybot_route_decision_run
    ON mybot_route_decision(run_id);

CREATE TABLE IF NOT EXISTS route_example (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    text            TEXT NOT NULL,
    gold_route      TEXT NOT NULL,
    source          TEXT NOT NULL,
    status          TEXT NOT NULL DEFAULT 'pending_review',
    bot_id          INTEGER,
    user_id         INTEGER,
    decision_id     INTEGER,
    created_at      TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_route_example_gold
    ON route_example(gold_route, status);
CREATE INDEX IF NOT EXISTS idx_route_example_dedupe
    ON route_example(gold_route, text);

CREATE TABLE IF NOT EXISTS route_question_bank (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    version         TEXT NOT NULL UNIQUE,
    status          TEXT NOT NULL,
    questions_json  TEXT NOT NULL,
    source          TEXT NOT NULL DEFAULT 'builtin',
    created_by      INTEGER,
    created_at      TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_route_question_bank_status
    ON route_question_bank(status, id);

CREATE TABLE IF NOT EXISTS route_model_release (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    bank_version    TEXT NOT NULL,
    backend         TEXT NOT NULL,
    checkpoint      TEXT,
    metrics_json    TEXT NOT NULL,
    active          INTEGER NOT NULL DEFAULT 0,
    created_at      TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_route_model_release_active
    ON route_model_release(active, id);

CREATE TABLE IF NOT EXISTS route_keyword (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    group_name      TEXT NOT NULL,
    pattern         TEXT NOT NULL,
    match_type      TEXT NOT NULL DEFAULT 'contains',
    destination     TEXT NOT NULL,
    intent          TEXT NOT NULL,
    reason          TEXT NOT NULL,
    enabled         INTEGER NOT NULL DEFAULT 1,
    priority        INTEGER NOT NULL DEFAULT 0,
    source          TEXT NOT NULL DEFAULT 'seed',
    created_at      TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at      TEXT NOT NULL DEFAULT (datetime('now')),
    UNIQUE (group_name, pattern)
);
CREATE INDEX IF NOT EXISTS idx_route_keyword_group
    ON route_keyword(group_name, enabled, priority, id);

CREATE TABLE IF NOT EXISTS route_trigger (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    group_name      TEXT NOT NULL,
    pattern         TEXT NOT NULL,
    match_type      TEXT NOT NULL DEFAULT 'contains',
    gold_route      TEXT NOT NULL,
    source          TEXT NOT NULL DEFAULT 'user_correct',
    enabled         INTEGER NOT NULL DEFAULT 1,
    priority        INTEGER NOT NULL DEFAULT 0,
    created_at      TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at      TEXT NOT NULL DEFAULT (datetime('now')),
    UNIQUE (group_name, pattern)
);
CREATE INDEX IF NOT EXISTS idx_route_trigger_group
    ON route_trigger(group_name, enabled, priority, id);

CREATE TABLE IF NOT EXISTS mybot_agent (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    kind            TEXT NOT NULL UNIQUE,
    display_name    TEXT NOT NULL,
    icon_url        TEXT,
    open_url        TEXT NOT NULL,
    enabled         INTEGER NOT NULL DEFAULT 1,
    owner_user_id   INTEGER,
    ref_bot_id      INTEGER,
    created_at      TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at      TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS mybot_message_delivery (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    message_id      INTEGER NOT NULL,
    direction       TEXT NOT NULL,
    agent_id        INTEGER NOT NULL,
    expert_call_id  TEXT NOT NULL,
    status          TEXT NOT NULL DEFAULT 'sent',
    created_at      TEXT NOT NULL DEFAULT (datetime('now')),
    UNIQUE (expert_call_id, direction)
);
CREATE INDEX IF NOT EXISTS idx_mybot_delivery_message
    ON mybot_message_delivery(message_id);

-- H1 HistoryPack：user×bot 一行滚动摘要，覆盖近窗之外的更早轮次。
CREATE TABLE IF NOT EXISTS mybot_history_summary (
    user_id INTEGER NOT NULL,
    bot_id INTEGER NOT NULL,
    summary_text TEXT NOT NULL DEFAULT '',
    covered_run_id INTEGER NOT NULL DEFAULT 0,
    summary_chars INTEGER NOT NULL DEFAULT 0,
    updated_at TEXT NOT NULL DEFAULT (datetime('now')),
    PRIMARY KEY (user_id, bot_id)
);
CREATE INDEX IF NOT EXISTS idx_mybot_history_summary_bot
    ON mybot_history_summary(bot_id, covered_run_id);

-- 主会话 transcript：user×bot 一条。给模型续聊，不替代 mybot_run 时间线。
CREATE TABLE IF NOT EXISTS mybot_session (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    bot_id INTEGER NOT NULL,
    compact_summary TEXT NOT NULL DEFAULT '',
    first_kept_entry_id INTEGER NOT NULL DEFAULT 0,
    compact_pending INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at TEXT NOT NULL DEFAULT (datetime('now')),
    UNIQUE (user_id, bot_id)
);
CREATE INDEX IF NOT EXISTS idx_mybot_session_bot
    ON mybot_session(bot_id, id);

CREATE TABLE IF NOT EXISTS mybot_session_entry (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id INTEGER NOT NULL,
    run_id INTEGER,
    role TEXT NOT NULL,
    content TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    UNIQUE (run_id, role)
);
CREATE INDEX IF NOT EXISTS idx_mybot_session_entry_tail
    ON mybot_session_entry(session_id, id);

-- H2 HistoryPack：user×bot 一行结构化焦点（代码 + 可选简称），不含价格。
CREATE TABLE IF NOT EXISTS mybot_history_focus (
    user_id INTEGER NOT NULL,
    bot_id INTEGER NOT NULL,
    symbols_json TEXT NOT NULL DEFAULT '[]',
    last_run_id INTEGER NOT NULL DEFAULT 0,
    updated_at TEXT NOT NULL DEFAULT (datetime('now')),
    PRIMARY KEY (user_id, bot_id)
);

-- 关页 Web Push：一台设备一行。endpoint_hash 是 sha256，避免长 URL 做唯一键。
CREATE TABLE IF NOT EXISTS mybot_push_subscription (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    endpoint TEXT NOT NULL,
    endpoint_hash TEXT NOT NULL,
    p256dh TEXT NOT NULL,
    auth TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at TEXT NOT NULL DEFAULT (datetime('now')),
    UNIQUE (endpoint_hash)
);
CREATE INDEX IF NOT EXISTS idx_mybot_push_sub_user
    ON mybot_push_subscription(user_id);

CREATE TABLE IF NOT EXISTS mybot_push_pref (
    user_id INTEGER PRIMARY KEY,
    all_finishes INTEGER NOT NULL DEFAULT 0,
    updated_at TEXT NOT NULL DEFAULT (datetime('now'))
);
"""

from .workflow_signal_schema import signal_ddl

SCHEMA += signal_ddl(False)

from .script_field_schema import script_field_ddl

SCHEMA += script_field_ddl(False)

from .connector_schema import SQLITE_CONNECTOR_DDL

SCHEMA += SQLITE_CONNECTOR_DDL

# Versioned skills use the same shape on both database engines.
from .skill_schema import skill_schema as _skill_schema
SCHEMA += _skill_schema()

from .skill_schema import skill_indexes as _skill_indexes
SCHEMA += _skill_indexes()

from .mybot_research_schema import research_schema as _research_schema
SCHEMA += _research_schema()

from .mybot_turn_schema import turn_schema as _turn_schema
SCHEMA += _turn_schema()

from .mybot_transcript_schema import SQLITE_DDL as _mybot_transcript_ddl, SQLITE_INDEX_DDL as _mybot_transcript_indexes
SCHEMA += _mybot_transcript_ddl + ";\n" + ";\n".join(_mybot_transcript_indexes) + ";\n"

from .micro_research_schema import schema as _micro_schema
SCHEMA += _micro_schema()

from .data_platform_sso_schema import schema as _data_platform_sso_schema
SCHEMA += _data_platform_sso_schema()

from .user_llm_schema import schema as _user_llm_schema
SCHEMA += _user_llm_schema()

from .routine_webhook_schema import schema as _routine_webhook_schema
SCHEMA += _routine_webhook_schema()

from .invstbot_device_push_schema import schema as _invstbot_device_push_schema
SCHEMA += _invstbot_device_push_schema()

from .invstbot_approval_schema import schema as _invstbot_approval_schema
SCHEMA += _invstbot_approval_schema()
