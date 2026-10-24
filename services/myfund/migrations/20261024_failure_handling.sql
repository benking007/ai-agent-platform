-- Apply with DBA-controlled migration tooling only.
-- Startup also attempts these changes when the service account can ALTER.
-- Rows left in delivering are not retried; the process marks them outcome_unknown.

ALTER TABLE notification_outbox ADD COLUMN automation_run_id BIGINT NULL;
ALTER TABLE automation_run ADD COLUMN schedule_requeue TINYINT NOT NULL DEFAULT 0;
ALTER TABLE automation_task ADD COLUMN schedule_requeue_pending TINYINT NOT NULL DEFAULT 0;

-- Widen the outbox status check. MariaDB names an inline column check `status`.
ALTER TABLE notification_outbox DROP CONSTRAINT IF EXISTS status;
ALTER TABLE notification_outbox
  MODIFY COLUMN status VARCHAR(32) NOT NULL DEFAULT 'pending'
  CHECK (status IN (
    'pending', 'sent', 'failed', 'expired', 'delivering', 'outcome_unknown'
  ));
