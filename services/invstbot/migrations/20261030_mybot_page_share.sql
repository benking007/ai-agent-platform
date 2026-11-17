-- Owner-managed snapshots of Markdown/text library Pages. No private file URL,
-- user profile or conversation-turn data is exposed by the public token API.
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
