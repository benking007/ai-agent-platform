-- Apply with DBA-controlled migration tooling only.
-- This repository change was validated only against myfund_test_local.
ALTER TABLE chat_job ADD COLUMN heartbeat_at DATETIME NULL;
