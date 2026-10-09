export const DEFAULT_CHAT_GATE_CONFIG = Object.freeze({
  max_concurrent_jobs: 10,
  main_wall_timeout_sec: 600,
  finalization_timeout_sec: 300,
  tool_timeout_sec: 120,
  max_rounds: 100,
  llm_error_400_max_attempts: 5,
  tool_failure_streak_limit: 5,
  orchestration_input_budget_tokens: 512000,
  orchestration_output_budget_tokens: 48000,
  orchestration_planner_input_reserve_tokens: 8000,
  orchestration_planner_output_reserve_tokens: 2048,
  orchestration_final_input_reserve_tokens: 240000,
  orchestration_final_output_reserve_tokens: 24000,
  orchestration_planner_timeout_sec: 30,
  orchestration_child_timeout_soft_sec: 120,
  orchestration_child_timeout_hard_sec: 150,
  orchestration_child_max_rounds: 10,
  orchestration_required_coverage_threshold: 1,
  orchestration_guide_accountability_threshold: 1,
  orchestration_request_coverage_threshold: 1,
  humanizer_enabled: 1,
  humanizer_timeout_sec: 180,
  humanizer_max_output_tokens: 12000,
});

export const CHAT_GATE_FIELDS = Object.freeze([
  { key: 'max_concurrent_jobs', min: 1, max: 50, labelKey: 'admin.chatGateConcurrent', hintKey: 'admin.chatGateConcurrentHint' },
  { key: 'main_wall_timeout_sec', min: 60, max: 3600, labelKey: 'admin.chatGateMainWall', hintKey: 'admin.chatGateMainWallHint' },
  { key: 'finalization_timeout_sec', min: 0, max: 900, labelKey: 'admin.chatGateFinalization', hintKey: 'admin.chatGateFinalizationHint' },
  { key: 'tool_timeout_sec', min: 10, max: 600, labelKey: 'admin.chatGateToolTimeout', hintKey: 'admin.chatGateToolTimeoutHint' },
  { key: 'max_rounds', min: 10, max: 500, labelKey: 'admin.chatGateRounds', hintKey: 'admin.chatGateRoundsHint' },
  { key: 'llm_error_400_max_attempts', min: 0, max: 10, labelKey: 'admin.chatGateRetry400', hintKey: 'admin.chatGateRetry400Hint' },
  { key: 'tool_failure_streak_limit', min: 1, max: 20, labelKey: 'admin.chatGateToolFailures', hintKey: 'admin.chatGateToolFailuresHint' },
  { key: 'orchestration_input_budget_tokens', min: 50000, max: 2000000, labelKey: 'admin.chatOrchestrationInputBudget', hintKey: 'admin.chatOrchestrationInputBudgetHint' },
  { key: 'orchestration_output_budget_tokens', min: 8000, max: 200000, labelKey: 'admin.chatOrchestrationOutputBudget', hintKey: 'admin.chatOrchestrationOutputBudgetHint' },
  { key: 'orchestration_planner_input_reserve_tokens', min: 0, max: 500000, labelKey: 'admin.chatPlannerInputReserve', hintKey: 'admin.chatPlannerInputReserveHint' },
  { key: 'orchestration_planner_output_reserve_tokens', min: 0, max: 100000, labelKey: 'admin.chatPlannerOutputReserve', hintKey: 'admin.chatPlannerOutputReserveHint' },
  { key: 'orchestration_final_input_reserve_tokens', min: 0, max: 1000000, labelKey: 'admin.chatFinalInputReserve', hintKey: 'admin.chatFinalInputReserveHint' },
  { key: 'orchestration_final_output_reserve_tokens', min: 0, max: 100000, labelKey: 'admin.chatFinalOutputReserve', hintKey: 'admin.chatFinalOutputReserveHint' },
  { key: 'orchestration_planner_timeout_sec', min: 1, max: 300, labelKey: 'admin.chatPlannerTimeout', hintKey: 'admin.chatPlannerTimeoutHint' },
  { key: 'orchestration_child_timeout_soft_sec', min: 10, max: 600, labelKey: 'admin.chatChildSoftTimeout', hintKey: 'admin.chatChildSoftTimeoutHint' },
  { key: 'orchestration_child_timeout_hard_sec', min: 10, max: 900, labelKey: 'admin.chatChildHardTimeout', hintKey: 'admin.chatChildHardTimeoutHint' },
  { key: 'orchestration_child_max_rounds', min: 1, max: 50, labelKey: 'admin.chatChildMaxRounds', hintKey: 'admin.chatChildMaxRoundsHint' },
  { key: 'orchestration_required_coverage_threshold', min: 0, max: 1, integer: false, step: 0.01, labelKey: 'admin.chatRequiredCoverage', hintKey: 'admin.chatRequiredCoverageHint' },
  { key: 'orchestration_guide_accountability_threshold', min: 0, max: 1, integer: false, step: 0.01, labelKey: 'admin.chatGuideAccountability', hintKey: 'admin.chatGuideAccountabilityHint' },
  { key: 'orchestration_request_coverage_threshold', min: 0, max: 1, integer: false, step: 0.01, labelKey: 'admin.chatRequestCoverage', hintKey: 'admin.chatRequestCoverageHint' },
  { key: 'humanizer_enabled', min: 0, max: 1, labelKey: 'admin.chatHumanizerEnabled', hintKey: 'admin.chatHumanizerEnabledHint' },
  { key: 'humanizer_timeout_sec', min: 10, max: 900, labelKey: 'admin.chatHumanizerTimeout', hintKey: 'admin.chatHumanizerTimeoutHint' },
  { key: 'humanizer_max_output_tokens', min: 1024, max: 64000, labelKey: 'admin.chatHumanizerMaxOutput', hintKey: 'admin.chatHumanizerMaxOutputHint' },
]);

export function normalizeChatGateConfig(config) {
  const source = config && typeof config === 'object' ? config : {};
  return Object.fromEntries(CHAT_GATE_FIELDS.map(({ key }) => [
    key,
    source[key] == null ? DEFAULT_CHAT_GATE_CONFIG[key] : Number(source[key]),
  ]));
}

export function validateChatGateForm(form, rangeMessage, crossMessages = {}) {
  const errors = {};
  const values = {};
  CHAT_GATE_FIELDS.forEach(({ key, min, max, integer = true }) => {
    const raw = form?.[key];
    const value = Number(raw);
    if (String(raw ?? '').trim() === '' || !Number.isFinite(value) || (integer && !Number.isInteger(value)) || value < min || value > max) {
      errors[key] = typeof rangeMessage === 'function'
        ? rangeMessage(min, max)
        : `Enter an integer from ${min} to ${max}`;
      return;
    }
    values[key] = value;
  });
  if (
    values.orchestration_planner_input_reserve_tokens
      + values.orchestration_final_input_reserve_tokens
    >= values.orchestration_input_budget_tokens
  ) {
    errors.orchestration_input_budget_tokens = crossMessages.inputBudget
      || 'Planner and final reserves must stay below the input budget';
  }
  if (
    values.orchestration_planner_output_reserve_tokens
      + values.orchestration_final_output_reserve_tokens
    >= values.orchestration_output_budget_tokens
  ) {
    errors.orchestration_output_budget_tokens = crossMessages.outputBudget
      || 'Planner and final reserves must stay below the output budget';
  }
  if (
    values.orchestration_child_timeout_soft_sec
    > values.orchestration_child_timeout_hard_sec
  ) {
    errors.orchestration_child_timeout_hard_sec = crossMessages.childTimeout
      || 'Hard timeout must be at least the soft timeout';
  }
  return { errors, values };
}

export function changedChatGatePayload(values, original) {
  const previous = normalizeChatGateConfig(original);
  return Object.fromEntries(
    CHAT_GATE_FIELDS
      .filter(({ key }) => Number(values?.[key]) !== Number(previous[key]))
      .map(({ key }) => [key, Number(values[key])]),
  );
}
