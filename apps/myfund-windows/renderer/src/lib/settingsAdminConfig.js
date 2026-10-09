export const DEFAULT_VALIDATION_CONTRACT = Object.freeze({
  schema_version: 1,
  child_result_limits: {
    facts: 128,
    calculations: 64,
    gaps: 64,
    errors: 32,
    target_gap_ids: 16,
    required_dimensions: 32,
    summary_chars: 1000,
  },
  numeric_tolerances: {
    evidence: { absolute: 0.0001, relative: 0.0001 },
    conflict: { absolute: 0, relative: 0 },
    by_metric_unit: {},
  },
  report_quality: {
    dimension_limit: 32,
    keyword_coverage_threshold: 0.5,
  },
  artifact_validation: {
    report_min_chars_without_heading: 200,
    analysis_min_chars: 12,
  },
});

export const DEFAULT_NOTIFICATION_CONFIG = Object.freeze({
  max_attempts: 3,
  backoff_seconds: 30,
  cross_channel_fallback: false,
  retry_poll_interval_sec: 15,
});

export const VALIDATION_CONTRACT_FIELDS = Object.freeze([
  { path: 'child_result_limits.facts', section: 'limits', labelKey: 'admin.settingsFacts', hintKey: 'admin.settingsFactsHint', min: 1, max: 100000, step: 1, integer: true },
  { path: 'child_result_limits.calculations', section: 'limits', labelKey: 'admin.settingsCalculations', hintKey: 'admin.settingsCalculationsHint', min: 1, max: 100000, step: 1, integer: true },
  { path: 'child_result_limits.gaps', section: 'limits', labelKey: 'admin.settingsGaps', hintKey: 'admin.settingsGapsHint', min: 1, max: 100000, step: 1, integer: true },
  { path: 'child_result_limits.errors', section: 'limits', labelKey: 'admin.settingsErrors', hintKey: 'admin.settingsErrorsHint', min: 1, max: 100000, step: 1, integer: true },
  { path: 'child_result_limits.target_gap_ids', section: 'limits', labelKey: 'admin.settingsTargetGapIds', hintKey: 'admin.settingsTargetGapIdsHint', min: 1, max: 100000, step: 1, integer: true },
  { path: 'child_result_limits.required_dimensions', section: 'limits', labelKey: 'admin.settingsRequiredDimensions', hintKey: 'admin.settingsRequiredDimensionsHint', min: 1, max: 100000, step: 1, integer: true },
  { path: 'child_result_limits.summary_chars', section: 'limits', labelKey: 'admin.settingsSummaryChars', hintKey: 'admin.settingsSummaryCharsHint', min: 1, max: 100000, step: 1, integer: true },
  { path: 'numeric_tolerances.evidence.absolute', section: 'tolerances', labelKey: 'admin.settingsEvidenceAbsolute', hintKey: 'admin.settingsEvidenceAbsoluteHint', min: 0, max: 1000000000, step: 0.0001, integer: false },
  { path: 'numeric_tolerances.evidence.relative', section: 'tolerances', labelKey: 'admin.settingsEvidenceRelative', hintKey: 'admin.settingsEvidenceRelativeHint', min: 0, max: 1000000000, step: 0.0001, integer: false },
  { path: 'numeric_tolerances.conflict.absolute', section: 'tolerances', labelKey: 'admin.settingsConflictAbsolute', hintKey: 'admin.settingsConflictAbsoluteHint', min: 0, max: 1000000000, step: 0.0001, integer: false },
  { path: 'numeric_tolerances.conflict.relative', section: 'tolerances', labelKey: 'admin.settingsConflictRelative', hintKey: 'admin.settingsConflictRelativeHint', min: 0, max: 1000000000, step: 0.0001, integer: false },
  { path: 'report_quality.dimension_limit', section: 'quality', labelKey: 'admin.settingsDimensionLimit', hintKey: 'admin.settingsDimensionLimitHint', min: 1, max: 4096, step: 1, integer: true },
  { path: 'report_quality.keyword_coverage_threshold', section: 'quality', labelKey: 'admin.settingsKeywordCoverage', hintKey: 'admin.settingsKeywordCoverageHint', min: 0, max: 1, step: 0.01, integer: false },
  { path: 'artifact_validation.report_min_chars_without_heading', section: 'artifact', labelKey: 'admin.settingsReportMinChars', hintKey: 'admin.settingsReportMinCharsHint', min: 1, max: 100000, step: 1, integer: true },
  { path: 'artifact_validation.analysis_min_chars', section: 'artifact', labelKey: 'admin.settingsAnalysisMinChars', hintKey: 'admin.settingsAnalysisMinCharsHint', min: 1, max: 100000, step: 1, integer: true },
]);

export const NOTIFICATION_CONFIG_FIELDS = Object.freeze([
  { path: 'max_attempts', labelKey: 'admin.settingsNotifyMaxAttempts', hintKey: 'admin.settingsNotifyMaxAttemptsHint', min: 1, max: 10, step: 1, integer: true },
  { path: 'backoff_seconds', labelKey: 'admin.settingsNotifyBackoff', hintKey: 'admin.settingsNotifyBackoffHint', min: 0, max: 3600, step: 1, integer: false },
  { path: 'retry_poll_interval_sec', labelKey: 'admin.settingsNotifyPollInterval', hintKey: 'admin.settingsNotifyPollIntervalHint', min: 5, max: 300, step: 1, integer: false },
]);

function mergeNested(defaults, incoming) {
  const source = incoming && typeof incoming === 'object' && !Array.isArray(incoming)
    ? incoming
    : {};
  return {
    ...source,
    ...Object.fromEntries(
      Object.entries(defaults).map(([key, defaultValue]) => {
        if (defaultValue && typeof defaultValue === 'object' && !Array.isArray(defaultValue)) {
          return [key, mergeNested(defaultValue, source[key])];
        }
        return [key, source[key] ?? defaultValue];
      }),
    ),
  };
}

export function normalizeSettingsConfig(config) {
  const source = config && typeof config === 'object' ? config : {};
  return {
    ...source,
    validation_contract: mergeNested(
      DEFAULT_VALIDATION_CONTRACT,
      source.validation_contract,
    ),
    notify: mergeNested(DEFAULT_NOTIFICATION_CONFIG, source.notify),
  };
}

export function valueAtPath(source, path) {
  return String(path).split('.').reduce(
    (value, key) => (value && typeof value === 'object' ? value[key] : undefined),
    source,
  );
}

export function setValueAtPath(source, path, value) {
  const keys = String(path).split('.');
  const root = { ...(source || {}) };
  let cursor = root;
  let original = source || {};
  keys.forEach((key, index) => {
    if (index === keys.length - 1) {
      cursor[key] = value;
      return;
    }
    const nextOriginal = original && typeof original[key] === 'object' ? original[key] : {};
    cursor[key] = { ...nextOriginal };
    cursor = cursor[key];
    original = nextOriginal;
  });
  return root;
}

function validateNumberFields(source, fields, t, prefix = '') {
  const errors = {};
  fields.forEach(({ path, min, max, integer }) => {
    const raw = valueAtPath(source, path);
    const number = Number(raw);
    if (
      String(raw ?? '').trim() === ''
      || !Number.isFinite(number)
      || (integer && !Number.isInteger(number))
      || number < min
      || number > max
    ) {
      errors[`${prefix}${path}`] = t(
        integer ? 'settings.automationIntegerRangeError' : 'settings.automationNumberRangeError',
        { min, max },
      );
    }
  });
  return errors;
}

export function validateSettingsConfig(form, t) {
  const errors = {
    ...validateNumberFields(
      form?.validation_contract,
      VALIDATION_CONTRACT_FIELDS,
      t,
      'validation_contract.',
    ),
    ...validateNumberFields(form?.notify, NOTIFICATION_CONFIG_FIELDS, t, 'notify.'),
  };
  if (typeof form?.notify?.cross_channel_fallback !== 'boolean') {
    errors['notify.cross_channel_fallback'] = t('admin.settingsBooleanError');
  }
  return errors;
}

function coerceNumberFields(source, fields) {
  return fields.reduce(
    (current, field) => setValueAtPath(current, field.path, Number(valueAtPath(source, field.path))),
    source,
  );
}

export function settingsConfigPayload(form) {
  const normalized = normalizeSettingsConfig(form);
  return {
    ...normalized,
    validation_contract: coerceNumberFields(
      normalized.validation_contract,
      VALIDATION_CONTRACT_FIELDS,
    ),
    notify: {
      ...coerceNumberFields(normalized.notify, NOTIFICATION_CONFIG_FIELDS),
      cross_channel_fallback: normalized.notify.cross_channel_fallback === true,
    },
  };
}
