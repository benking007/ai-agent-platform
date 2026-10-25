-- H2 HistoryPack structured focus: one row per user×bot.
-- MySQL 8.0-safe: additive CREATE TABLE IF NOT EXISTS, no CHECK.
-- Startup ensure_history_focus_schema also attempts this when CREATE is allowed.
-- Does not change MYBOT_DECISION_ROUTING / CUTOVER / progress_ack.
-- Hindsight / vector memory stay out. This PR does not deploy.

CREATE TABLE IF NOT EXISTS mybot_history_focus (
    user_id BIGINT NOT NULL,
    bot_id BIGINT NOT NULL,
    symbols_json TEXT NOT NULL,
    last_run_id BIGINT NOT NULL DEFAULT 0,
    updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
    PRIMARY KEY (user_id, bot_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
