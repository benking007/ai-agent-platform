export const DEFAULT_CHAT_GATE_CONFIG = Object.freeze({
  max_concurrent_jobs: 10,
  main_wall_timeout_sec: 600,
  finalization_timeout_sec: 300,
  tool_timeout_sec: 120,
  max_rounds: 100,
  llm_error_400_max_attempts: 5,
  tool_failure_streak_limit: 5,
});

export const CHAT_GATE_FIELDS = Object.freeze([
  { key: 'max_concurrent_jobs', min: 1, max: 50, labelKey: 'admin.chatGateConcurrent', hintKey: 'admin.chatGateConcurrentHint' },
  { key: 'main_wall_timeout_sec', min: 60, max: 3600, labelKey: 'admin.chatGateMainWall', hintKey: 'admin.chatGateMainWallHint' },
  { key: 'finalization_timeout_sec', min: 0, max: 900, labelKey: 'admin.chatGateFinalization', hintKey: 'admin.chatGateFinalizationHint' },
  { key: 'tool_timeout_sec', min: 10, max: 600, labelKey: 'admin.chatGateToolTimeout', hintKey: 'admin.chatGateToolTimeoutHint' },
  { key: 'max_rounds', min: 10, max: 500, labelKey: 'admin.chatGateRounds', hintKey: 'admin.chatGateRoundsHint' },
  { key: 'llm_error_400_max_attempts', min: 0, max: 10, labelKey: 'admin.chatGateRetry400', hintKey: 'admin.chatGateRetry400Hint' },
  { key: 'tool_failure_streak_limit', min: 1, max: 20, labelKey: 'admin.chatGateToolFailures', hintKey: 'admin.chatGateToolFailuresHint' },
]);

export function normalizeChatGateConfig(config) {
  const source = config && typeof config === 'object' ? config : {};
  return Object.fromEntries(CHAT_GATE_FIELDS.map(({ key }) => [
    key,
    source[key] == null ? DEFAULT_CHAT_GATE_CONFIG[key] : Number(source[key]),
  ]));
}

export function validateChatGateForm(form, rangeMessage) {
  const errors = {};
  const values = {};
  CHAT_GATE_FIELDS.forEach(({ key, min, max }) => {
    const raw = form?.[key];
    const value = Number(raw);
    if (String(raw ?? '').trim() === '' || !Number.isFinite(value) || !Number.isInteger(value) || value < min || value > max) {
      errors[key] = typeof rangeMessage === 'function'
        ? rangeMessage(min, max)
        : `Enter an integer from ${min} to ${max}`;
      return;
    }
    values[key] = value;
  });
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
