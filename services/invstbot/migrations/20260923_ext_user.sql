ALTER TABLE `user`
  ADD COLUMN account_kind VARCHAR(16) NOT NULL DEFAULT 'local',
  ADD COLUMN external_id_hash CHAR(64) NULL,
  ADD COLUMN external_id_masked VARCHAR(24) NULL,
  ADD COLUMN last_seen_at VARCHAR(32) NULL,
  ADD UNIQUE KEY uk_user_ext_hash (external_id_hash);

ALTER TABLE ext_channel_usage
  ADD COLUMN user_id BIGINT NULL;
