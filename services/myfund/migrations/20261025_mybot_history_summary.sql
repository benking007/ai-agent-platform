-- H1 HistoryPack rolling summary: one row per user×bot.
-- MySQL 8.0-safe: additive CREATE TABLE IF NOT EXISTS, no CHECK.
-- Startup ensure_history_summary_schema also attempts this when CREATE is allowed.
-- Does not change MYBOT_DECISION_ROUTING / CUTOVER. Hindsight stays out.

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
