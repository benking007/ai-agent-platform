export const MICRO_RESEARCH_FIELDS = Object.freeze([
  { key: 'max_calls', labelKey: 'admin.microResearchCalls', hintKey: 'admin.microResearchCallsHint' },
  { key: 'max_repairs', labelKey: 'admin.microResearchRepairs', hintKey: 'admin.microResearchRepairsHint' },
  { key: 'max_seconds', labelKey: 'admin.microResearchMinutes', hintKey: 'admin.microResearchMinutesHint', divisor: 60 },
  { key: 'max_total_tokens', labelKey: 'admin.microResearchTotalTokens', hintKey: 'admin.microResearchTotalTokensHint' },
  { key: 'max_output_tokens', labelKey: 'admin.microResearchOutputTokens', hintKey: 'admin.microResearchOutputTokensHint' },
  { key: 'max_context_chars', labelKey: 'admin.microResearchContextChars', hintKey: 'admin.microResearchContextCharsHint' },
  { key: 'max_reply_tokens', labelKey: 'admin.microResearchReplyTokens', hintKey: 'admin.microResearchReplyTokensHint' },
  { key: 'max_tool_calls', labelKey: 'admin.microResearchToolCalls', hintKey: 'admin.microResearchToolCallsHint' },
]);

export const MICRO_VISION_MODES = Object.freeze(['off', 'advisory', 'required']);

export function normalizeMicroResearchQualityDocument(document) {
  if (!MICRO_VISION_MODES.includes(document?.config?.vision_mode)
    || !MICRO_VISION_MODES.includes(document?.defaults?.vision_mode)) {
    throw new TypeError('invalid micro research quality payload');
  }
  return document;
}

// Defaults and bounds belong to the runtime; an incomplete response must not
// silently turn into a different budget in the admin form.
export function normalizeMicroResearchDocument(document) {
  for (const { key } of MICRO_RESEARCH_FIELDS) {
    const bound = document?.bounds?.[key];
    if (
      bound?.type !== 'integer'
      || !Number.isSafeInteger(bound.min)
      || !Number.isSafeInteger(bound.max)
      || bound.min > bound.max
      || ![document?.config?.[key], document?.defaults?.[key]].every(
        (value) => Number.isSafeInteger(value) && value >= bound.min && value <= bound.max,
      )
    ) {
      throw new TypeError('invalid micro research config payload');
    }
  }
  return document;
}

export function microResearchFormValues(config) {
  return Object.fromEntries(MICRO_RESEARCH_FIELDS.map(({ key, divisor = 1 }) => [
    key, config[key] / divisor,
  ]));
}

export function validateMicroResearchForm(form, bounds, t) {
  const errors = {};
  const values = {};
  for (const { key, divisor = 1 } of MICRO_RESEARCH_FIELDS) {
    const raw = form?.[key];
    const value = Number(raw) * divisor;
    const integer = Math.round(value);
    const { min, max } = bounds[key];
    if (
      (typeof raw !== 'number' && typeof raw !== 'string')
      || String(raw).trim() === ''
      || !Number.isFinite(value)
      || Math.abs(value - integer) > 1e-7
      || !Number.isSafeInteger(integer)
      || integer < min
      || integer > max
    ) {
      errors[key] = t(divisor === 60 ? 'admin.microResearchMinutesError' : 'admin.chatGateRangeError', {
        min: min / divisor,
        max: max / divisor,
      });
    } else {
      values[key] = integer;
    }
  }
  if (values.max_output_tokens > values.max_total_tokens) {
    errors.max_output_tokens = t('admin.microResearchOutputOrderError');
  }
  if (values.max_reply_tokens > values.max_output_tokens) {
    errors.max_reply_tokens = t('admin.microResearchReplyOrderError');
  }
  return { errors, values };
}

export function microResearchConfigPayload(values, original, { restoreDefaults = false } = {}) {
  return Object.fromEntries(MICRO_RESEARCH_FIELDS
    .filter(({ key }) => restoreDefaults || values[key] !== original[key])
    .map(({ key }) => [key, values[key]]));
}
