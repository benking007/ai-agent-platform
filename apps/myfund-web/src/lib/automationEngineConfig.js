export const DEFAULT_AUTOMATION_FORM_VALUES = Object.freeze({
  wall_timeout_sec: 800,
  token_budget_input: 180000,
  token_budget_output: 24000,
  orchestrator_rounds: 3,
  child_count: 2,
  child_timeout_soft: 75,
  child_timeout_hard: 90,
  final_reserve_sec: 90,
});

export const AUTOMATION_ENGINE_NUMBER_FIELDS = Object.freeze([
  {
    key: 'wall_timeout_sec',
    labelKey: 'settings.automationWallTimeout',
    hintKey: 'settings.automationWallTimeoutHint',
    min: 300,
    max: 1800,
  },
  {
    key: 'token_budget_input',
    labelKey: 'settings.automationRunInputTokenBudget',
    min: 50000,
    max: 500000,
  },
  {
    key: 'token_budget_output',
    labelKey: 'settings.automationRunOutputTokenBudget',
    min: 8000,
    max: 100000,
  },
  {
    key: 'orchestrator_rounds',
    labelKey: 'settings.automationOrchestratorMaxRounds',
    min: 1,
    max: 3,
  },
  {
    key: 'child_count',
    labelKey: 'settings.automationRunChildConcurrency',
    min: 1,
    max: 4,
  },
  {
    key: 'child_timeout_soft',
    labelKey: 'settings.automationChildSoftTimeout',
    min: 30,
    max: 180,
  },
  {
    key: 'child_timeout_hard',
    labelKey: 'settings.automationChildHardTimeout',
    min: 45,
    max: 240,
  },
  {
    key: 'final_reserve_sec',
    labelKey: 'settings.automationFinalizationReserve',
    min: 60,
    max: 120,
  },
  { key: 'child_max_rounds', labelKey: 'settings.automationChildMaxRounds', min: 4, max: 100 },
  { key: 'max_rounds', labelKey: 'settings.automationMaxRounds', min: 1, max: 1000 },
  {
    key: 'llm_timeout_fallback_sec',
    labelKey: 'settings.automationLlmTimeout',
    min: 1,
    max: 3600,
  },
  {
    key: 'cache_discount_percent',
    labelKey: 'settings.automationCacheDiscount',
    min: 0,
    max: 100,
  },
  {
    key: 'context_input_budget_chars',
    labelKey: 'settings.automationInputBudget',
    min: 1,
    max: 20000000,
  },
  {
    key: 'context_output_reserve_chars',
    labelKey: 'settings.automationOutputReserve',
    min: 0,
    max: 20000000,
  },
  {
    key: 'context_hard_limit_chars',
    labelKey: 'settings.automationHardLimit',
    min: 1,
    max: 20000000,
  },
  {
    key: 'compress_threshold_chars',
    labelKey: 'settings.automationCompressThreshold',
    min: 1,
    max: 20000000,
  },
  {
    key: 'tool_result_file_threshold_chars',
    labelKey: 'settings.automationToolResultThreshold',
    min: 1,
    max: 20000000,
  },
  {
    key: 'retry_attempts',
    labelKey: 'settings.automationRetryAttempts',
    min: 1,
    max: 10,
  },
]);

export function withAutomationConfigDefaults(config) {
  const merged = config && typeof config === 'object' ? { ...config } : {};
  Object.entries(DEFAULT_AUTOMATION_FORM_VALUES).forEach(([key, value]) => {
    if (merged[key] == null || merged[key] === '') merged[key] = value;
  });
  return merged;
}

export function validateAutomationNumberFields(form, t) {
  const errors = {};
  const values = {};
  AUTOMATION_ENGINE_NUMBER_FIELDS.forEach(({ key, min, max }) => {
    const rawValue = form?.[key];
    const value = Number(rawValue);
    if (String(rawValue ?? '').trim() === '' || !Number.isInteger(value) || value < min || value > max) {
      errors[key] = t('settings.automationIntegerRangeError', { min, max });
      return;
    }
    values[key] = value;
  });

  if (
    values.child_timeout_soft != null
    && values.child_timeout_hard != null
    && values.child_timeout_soft + 5 > values.child_timeout_hard
  ) {
    errors.child_timeout_hard = t('settings.automationChildTimeoutOrderError');
  }

  const parentTimeout = Number.isInteger(Number(form?.parent_call_timeout_sec))
    ? Number(form.parent_call_timeout_sec)
    : 60;
  if (
    values.wall_timeout_sec != null
    && values.child_timeout_hard != null
    && values.final_reserve_sec != null
    && values.child_timeout_hard + parentTimeout + values.final_reserve_sec
      > values.wall_timeout_sec
  ) {
    errors.wall_timeout_sec = t('settings.automationWallBudgetError', { parent: parentTimeout });
  }

  return errors;
}

export function automationConfigPayload(form) {
  const payload = { ...form };
  AUTOMATION_ENGINE_NUMBER_FIELDS.forEach(({ key }) => {
    payload[key] = Number(form[key]);
  });
  payload.default_model_alias = form.default_model_alias || null;
  return payload;
}

export function enabledModelItems(payload) {
  const rows = Array.isArray(payload) ? payload : payload?.items;
  return Array.isArray(rows) ? rows.filter((item) => item?.enabled !== false) : [];
}
