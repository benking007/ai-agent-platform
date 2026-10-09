import { describe, it } from 'node:test';
import assert from 'node:assert/strict';
import {
  DEFAULT_CHAT_GATE_CONFIG,
  changedChatGatePayload,
  normalizeChatGateConfig,
  validateChatGateForm,
} from './chatGateConfig.js';

describe('chat gate config form helpers', () => {
  it('fills the simplified production defaults', () => {
    assert.deepEqual(normalizeChatGateConfig({}), DEFAULT_CHAT_GATE_CONFIG);
  });

  it('accepts every inclusive boundary', () => {
    const form = {
      ...DEFAULT_CHAT_GATE_CONFIG,
      max_concurrent_jobs: 50,
      main_wall_timeout_sec: 60,
      finalization_timeout_sec: 0,
      tool_timeout_sec: 600,
      max_rounds: 500,
      llm_error_400_max_attempts: 0,
      tool_failure_streak_limit: 20,
      orchestration_input_budget_tokens: 50000,
      orchestration_output_budget_tokens: 8000,
      orchestration_planner_input_reserve_tokens: 0,
      orchestration_planner_output_reserve_tokens: 0,
      orchestration_final_input_reserve_tokens: 0,
      orchestration_final_output_reserve_tokens: 0,
      orchestration_planner_timeout_sec: 1,
      orchestration_child_timeout_soft_sec: 10,
      orchestration_child_timeout_hard_sec: 10,
      orchestration_child_max_rounds: 1,
      orchestration_required_coverage_threshold: 0.9,
      orchestration_guide_accountability_threshold: 0.8,
      orchestration_request_coverage_threshold: 0.75,
      humanizer_enabled: 0,
      humanizer_timeout_sec: 900,
      humanizer_max_output_tokens: 1024,
    };
    const result = validateChatGateForm(form);
    assert.deepEqual(result.errors, {});
    assert.deepEqual(result.values, form);
  });

  it('rejects out-of-range and fractional values', () => {
    const form = {
      ...DEFAULT_CHAT_GATE_CONFIG,
      max_concurrent_jobs: 0,
      tool_timeout_sec: 9,
      max_rounds: 10.5,
    };
    const { errors } = validateChatGateForm(form);
    assert.deepEqual(Object.keys(errors).sort(), [
      'max_concurrent_jobs',
      'max_rounds',
      'tool_timeout_sec',
    ]);
  });

  it('builds a partial PUT with changed fields only', () => {
    assert.deepEqual(
      changedChatGatePayload({ ...DEFAULT_CHAT_GATE_CONFIG, max_concurrent_jobs: 8 }, DEFAULT_CHAT_GATE_CONFIG),
      { max_concurrent_jobs: 8 },
    );
  });
});
