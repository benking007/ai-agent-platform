-- Core hard-coded parameterization uses the existing JSON singleton documents.
-- No ALTER TABLE or new table is required. This optional, idempotent backfill
-- makes defaults explicit for installations that already have row 1.
-- Existing payload values take precedence; only missing keys are backfilled.

UPDATE chat_gate_config
SET payload = JSON_MERGE_PATCH(
    JSON_OBJECT(
        'orchestration_input_budget_tokens', 512000,
        'orchestration_output_budget_tokens', 48000,
        'orchestration_planner_input_reserve_tokens', 8000,
        'orchestration_planner_output_reserve_tokens', 2048,
        'orchestration_final_input_reserve_tokens', 240000,
        'orchestration_final_output_reserve_tokens', 24000,
        'orchestration_planner_timeout_sec', 30,
        'orchestration_child_timeout_soft_sec', 120,
        'orchestration_child_timeout_hard_sec', 150,
        'orchestration_child_max_rounds', 10
    ),
    payload
)
WHERE id = 1;

UPDATE automation_config
SET payload = JSON_MERGE_PATCH(
    JSON_OBJECT(
        'child_max_rounds', 14,
        'token_budget_input', 450000,
        'token_budget_output', 24000,
        'orchestrator_rounds', 1,
        'child_count', 2,
        'stall_similarity', 0.9,
        'feasibility_history_percentile', 0.75,
        'feasibility_single_tokens_per_unit', 7500,
        'feasibility_single_duration_ms_per_unit', 9000,
        'feasibility_delegated_tokens_per_unit', 9000,
        'feasibility_delegated_duration_ms_per_unit', 10000,
        'feasibility_delegated_base_tokens', 12000,
        'feasibility_delegated_base_duration_ms', 18000,
        'feasibility_max_single_units', 8,
        'quality_warn_below', 55,
        'quality_observe_below', 65,
        'quality_to_outcome', CAST('true' AS JSON),
        'child_cap', 2,
        'concurrency_cap', 2,
        'wave_profile', JSON_OBJECT(
            'focused', JSON_OBJECT(
                'initial_child_count', 1,
                'max_waves', 2,
                'max_followup_children', 1
            ),
            'comprehensive', JSON_OBJECT(
                'initial_child_count', 2,
                'max_waves', 3,
                'max_followup_children', 1
            )
        ),
        'news_request_stale_days', 0
    ),
    payload
)
WHERE id = 1;

-- Rollback (execute only when intentionally removing this configuration surface):
-- UPDATE chat_gate_config
-- SET payload = JSON_REMOVE(
--     payload,
--     '$.orchestration_input_budget_tokens',
--     '$.orchestration_output_budget_tokens',
--     '$.orchestration_planner_input_reserve_tokens',
--     '$.orchestration_planner_output_reserve_tokens',
--     '$.orchestration_final_input_reserve_tokens',
--     '$.orchestration_final_output_reserve_tokens',
--     '$.orchestration_planner_timeout_sec',
--     '$.orchestration_child_timeout_soft_sec',
--     '$.orchestration_child_timeout_hard_sec',
--     '$.orchestration_child_max_rounds'
-- )
-- WHERE id = 1;
-- UPDATE automation_config
-- SET payload = JSON_REMOVE(
--     payload,
--     '$.stall_similarity',
--     '$.feasibility_history_percentile',
--     '$.feasibility_single_tokens_per_unit',
--     '$.feasibility_single_duration_ms_per_unit',
--     '$.feasibility_delegated_tokens_per_unit',
--     '$.feasibility_delegated_duration_ms_per_unit',
--     '$.feasibility_delegated_base_tokens',
--     '$.feasibility_delegated_base_duration_ms',
--     '$.feasibility_max_single_units',
--     '$.quality_warn_below',
--     '$.quality_observe_below',
--     '$.quality_to_outcome',
--     '$.child_cap',
--     '$.concurrency_cap',
--     '$.wave_profile',
--     '$.news_request_stale_days'
-- )
-- WHERE id = 1;
