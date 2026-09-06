export const DEFAULT_AUTOMATION_FORM_VALUES = Object.freeze({
  wall_timeout_sec: 800,
  token_budget_input: 400000,
  token_budget_output: 24000,
  orchestrator_rounds: 3,
  child_count: 2,
  child_timeout_soft: 150,
  child_timeout_hard: 180,
  final_reserve_sec: 90,
  stall_similarity: 0.9,
  feasibility_history_percentile: 0.75,
  feasibility_single_tokens_per_unit: 7500,
  feasibility_single_duration_ms_per_unit: 9000,
  feasibility_delegated_tokens_per_unit: 9000,
  feasibility_delegated_duration_ms_per_unit: 10000,
  feasibility_delegated_base_tokens: 12000,
  feasibility_delegated_base_duration_ms: 18000,
  feasibility_max_single_units: 8,
  quality_warn_below: 55,
  quality_observe_below: 65,
  quality_to_outcome: true,
  child_cap: 3,
  concurrency_cap: 2,
  wave_profile: {
    focused: { initial_child_count: 1, max_waves: 2, max_followup_children: 1 },
    comprehensive: { initial_child_count: 2, max_waves: 3, max_followup_children: 1 },
  },
  news_request_stale_days: 0,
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
  { key: 'stall_similarity', labelKey: 'settings.stallSimilarity', hintKey: 'settings.stallSimilarityHint', min: 0, max: 1, integer: false, step: 0.01 },
  { key: 'feasibility_history_percentile', labelKey: 'settings.feasibilityPercentile', hintKey: 'settings.feasibilityPercentileHint', min: 0, max: 1, integer: false, step: 0.01 },
  { key: 'feasibility_single_tokens_per_unit', labelKey: 'settings.feasibilitySingleTokens', min: 1, max: 1000000 },
  { key: 'feasibility_single_duration_ms_per_unit', labelKey: 'settings.feasibilitySingleDuration', min: 1, max: 3600000 },
  { key: 'feasibility_delegated_tokens_per_unit', labelKey: 'settings.feasibilityDelegatedTokens', min: 1, max: 1000000 },
  { key: 'feasibility_delegated_duration_ms_per_unit', labelKey: 'settings.feasibilityDelegatedDuration', min: 1, max: 3600000 },
  { key: 'feasibility_delegated_base_tokens', labelKey: 'settings.feasibilityDelegatedBaseTokens', min: 0, max: 1000000 },
  { key: 'feasibility_delegated_base_duration_ms', labelKey: 'settings.feasibilityDelegatedBaseDuration', min: 0, max: 3600000 },
  { key: 'feasibility_max_single_units', labelKey: 'settings.feasibilityMaxSingleUnits', min: 1, max: 100 },
  { key: 'quality_warn_below', labelKey: 'settings.qualityWarnBelow', min: 0, max: 100 },
  { key: 'quality_observe_below', labelKey: 'settings.qualityObserveBelow', min: 0, max: 100 },
  { key: 'child_cap', labelKey: 'settings.orchestrationChildCap', min: 1, max: 8 },
  { key: 'concurrency_cap', labelKey: 'settings.orchestrationConcurrencyCap', min: 1, max: 8 },
  { key: 'news_request_stale_days', labelKey: 'settings.newsRequestStaleDays', hintKey: 'settings.newsRequestStaleDaysHint', min: 0, max: 30 },
]);

export const AUTOMATION_WAVE_PROFILE_FIELDS = Object.freeze([
  { depth: 'focused', key: 'initial_child_count', labelKey: 'settings.waveFocusedChildren', min: 1, max: 8 },
  { depth: 'focused', key: 'max_waves', labelKey: 'settings.waveFocusedWaves', min: 1, max: 10 },
  { depth: 'focused', key: 'max_followup_children', labelKey: 'settings.waveFocusedFollowups', min: 0, max: 8 },
  { depth: 'comprehensive', key: 'initial_child_count', labelKey: 'settings.waveComprehensiveChildren', min: 1, max: 8 },
  { depth: 'comprehensive', key: 'max_waves', labelKey: 'settings.waveComprehensiveWaves', min: 1, max: 10 },
  { depth: 'comprehensive', key: 'max_followup_children', labelKey: 'settings.waveComprehensiveFollowups', min: 0, max: 8 },
]);

export function withAutomationConfigDefaults(config) {
  const merged = config && typeof config === 'object' ? { ...config } : {};
  Object.entries(DEFAULT_AUTOMATION_FORM_VALUES).forEach(([key, value]) => {
    if (key === 'wave_profile') return;
    if (merged[key] == null || merged[key] === '') merged[key] = value;
  });
  const incomingProfile = merged.wave_profile && typeof merged.wave_profile === 'object'
    ? merged.wave_profile
    : {};
  merged.wave_profile = Object.fromEntries(
    Object.entries(DEFAULT_AUTOMATION_FORM_VALUES.wave_profile).map(([depth, values]) => [
      depth,
      { ...values, ...(incomingProfile[depth] || {}) },
    ]),
  );
  return merged;
}

export function validateAutomationNumberFields(form, t) {
  const errors = {};
  const values = {};
  AUTOMATION_ENGINE_NUMBER_FIELDS.forEach(({ key, min, max, integer = true }) => {
    const rawValue = form?.[key];
    const value = Number(rawValue);
    if (String(rawValue ?? '').trim() === '' || !Number.isFinite(value) || (integer && !Number.isInteger(value)) || value < min || value > max) {
      errors[key] = t(integer ? 'settings.automationIntegerRangeError' : 'settings.automationNumberRangeError', { min, max });
      return;
    }
    values[key] = value;
  });
  AUTOMATION_WAVE_PROFILE_FIELDS.forEach(({ depth, key, min, max }) => {
    const errorKey = `wave_profile.${depth}.${key}`;
    const rawValue = form?.wave_profile?.[depth]?.[key];
    const value = Number(rawValue);
    if (String(rawValue ?? '').trim() === '' || !Number.isInteger(value) || value < min || value > max) {
      errors[errorKey] = t('settings.automationIntegerRangeError', { min, max });
    }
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
  if (values.quality_warn_below > values.quality_observe_below) {
    errors.quality_observe_below = t('settings.qualityThresholdOrderError');
  }
  if (values.concurrency_cap > values.child_cap) {
    errors.concurrency_cap = t('settings.concurrencyCapOrderError');
  }
  AUTOMATION_WAVE_PROFILE_FIELDS
    .filter(({ key }) => key !== 'max_waves')
    .forEach(({ depth, key }) => {
      if (Number(form?.wave_profile?.[depth]?.[key]) > values.child_cap) {
        errors[`wave_profile.${depth}.${key}`] = t('settings.waveChildCapError');
      }
    });

  return errors;
}

export function automationConfigPayload(form) {
  const payload = { ...form };
  AUTOMATION_ENGINE_NUMBER_FIELDS.forEach(({ key }) => {
    payload[key] = Number(form[key]);
  });
  payload.quality_to_outcome = form.quality_to_outcome !== false;
  payload.wave_profile = Object.fromEntries(
    Object.entries(form.wave_profile || {}).map(([depth, values]) => [
      depth,
      Object.fromEntries(Object.entries(values).map(([key, value]) => [key, Number(value)])),
    ]),
  );
  payload.default_model_alias = form.default_model_alias || null;
  return payload;
}

export function enabledModelItems(payload) {
  const rows = Array.isArray(payload) ? payload : payload?.items;
  return Array.isArray(rows) ? rows.filter((item) => item?.enabled !== false) : [];
}
