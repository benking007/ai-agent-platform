-- InvstBot BYOK: per-model vision flag. Image turns go only to models marked vision-capable;
-- others fall back to the platform model with a visible notice.
-- Startup also attempts this when the service account can ALTER.
ALTER TABLE user_llm_model ADD COLUMN supports_vision TINYINT NOT NULL DEFAULT 0;
