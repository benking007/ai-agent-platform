"""Additive WorkTurn schema; execution identity remains the owned mybot_run."""

TURN_TABLES = (
    "mybot_turn_state", "mybot_turn_plan_revision", "mybot_turn_task",
    "mybot_turn_item", "mybot_turn_action", "mybot_turn_checkpoint",
)


def turn_tables():
    return list(TURN_TABLES)


def turn_schema(mysql=False):
    text = "MEDIUMTEXT" if mysql else "TEXT"
    tail = " ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci" if mysql else ""
    queue_key = ", KEY idx_mybot_turn_queue(user_id,bot_id,phase,created_at,run_id), KEY idx_mybot_turn_lease(phase,lease_until)" if mysql else ""
    task_key = ", KEY idx_mybot_turn_action_task(run_id,task_id,plan_version)" if mysql else ""
    sql = f"""
CREATE TABLE IF NOT EXISTS mybot_turn_state (
 run_id BIGINT PRIMARY KEY, user_id BIGINT NOT NULL, bot_id BIGINT NOT NULL,
 phase VARCHAR(24) NOT NULL, outcome VARCHAR(24) NULL,
 goal_revision INTEGER NOT NULL, active_plan_version INTEGER NOT NULL,
 execution_attempt INTEGER NOT NULL, fencing_token BIGINT NOT NULL,
 execution_owner VARCHAR(64) NULL, lease_until VARCHAR(40) NULL,
 event_seq BIGINT NOT NULL, input_json {text} NOT NULL, budget_json {text} NOT NULL,
 executor_version VARCHAR(32) NOT NULL, expires_at VARCHAR(40) NOT NULL,
 checkpoint_id VARCHAR(64) NULL, created_at VARCHAR(40) NOT NULL, updated_at VARCHAR(40) NOT NULL{queue_key}
){tail};
CREATE TABLE IF NOT EXISTS mybot_turn_plan_revision (
 run_id BIGINT NOT NULL, user_id BIGINT NOT NULL, bot_id BIGINT NOT NULL,
 plan_version INTEGER NOT NULL, goal_revision INTEGER NOT NULL,
 definition_json {text} NOT NULL, content_hash VARCHAR(64) NOT NULL,
 reason VARCHAR(1000) NOT NULL, created_at VARCHAR(40) NOT NULL,
 PRIMARY KEY (run_id,plan_version)
){tail};
CREATE TABLE IF NOT EXISTS mybot_turn_task (
 run_id BIGINT NOT NULL, user_id BIGINT NOT NULL, bot_id BIGINT NOT NULL,
 task_id VARCHAR(96) NOT NULL, task_revision INTEGER NOT NULL,
 task_state_version BIGINT NOT NULL, status VARCHAR(24) NOT NULL,
 attempts INTEGER NOT NULL, state_json {text} NOT NULL, updated_at VARCHAR(40) NOT NULL,
 PRIMARY KEY (run_id,task_id,task_revision)
){tail};
CREATE TABLE IF NOT EXISTS mybot_turn_item (
 run_id BIGINT NOT NULL, user_id BIGINT NOT NULL, bot_id BIGINT NOT NULL,
 seq BIGINT NOT NULL, event_id VARCHAR(64) NOT NULL, kind VARCHAR(64) NOT NULL,
 plan_version INTEGER NOT NULL, task_id VARCHAR(96) NULL,
 payload_json {text} NOT NULL, created_at VARCHAR(40) NOT NULL,
 PRIMARY KEY (run_id,seq), UNIQUE (event_id)
){tail};
CREATE TABLE IF NOT EXISTS mybot_turn_action (
 run_id BIGINT NOT NULL, user_id BIGINT NOT NULL, bot_id BIGINT NOT NULL,
 action_id VARCHAR(128) NOT NULL, kind VARCHAR(32) NOT NULL,
 task_id VARCHAR(96) NULL, plan_version INTEGER NOT NULL, fencing_token BIGINT NOT NULL,
 status VARCHAR(24) NOT NULL, payload_json {text} NOT NULL,
 created_at VARCHAR(40) NOT NULL, updated_at VARCHAR(40) NOT NULL,
 PRIMARY KEY (run_id,action_id){task_key}
){tail};
CREATE TABLE IF NOT EXISTS mybot_turn_checkpoint (
 run_id BIGINT NOT NULL, user_id BIGINT NOT NULL, bot_id BIGINT NOT NULL,
 checkpoint_id VARCHAR(64) NOT NULL, plan_version INTEGER NOT NULL,
 fencing_token BIGINT NOT NULL, payload_json {text} NOT NULL,
 content_hash VARCHAR(64) NOT NULL, created_at VARCHAR(40) NOT NULL,
 PRIMARY KEY (run_id,checkpoint_id)
){tail};
"""
    if not mysql:
        sql += """
CREATE INDEX IF NOT EXISTS idx_mybot_turn_queue ON mybot_turn_state(user_id,bot_id,phase,created_at,run_id);
CREATE INDEX IF NOT EXISTS idx_mybot_turn_lease ON mybot_turn_state(phase,lease_until);
CREATE INDEX IF NOT EXISTS idx_mybot_turn_action_task ON mybot_turn_action(run_id,task_id,plan_version);
"""
    return sql
