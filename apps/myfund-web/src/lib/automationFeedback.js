export const FEEDBACK_COMMENT_MAX_LENGTH = 500;

export function normalizeFeedbackEnvelope(payload) {
  const recent = Array.isArray(payload?.recent) ? payload.recent : [];
  const preferences = Array.isArray(payload?.feedback_preferences)
    ? payload.feedback_preferences.map((item) => String(item || '').trim()).filter(Boolean)
    : [];
  return {
    recent,
    preferences: [...new Set(preferences)],
    aggregate: payload?.aggregate && typeof payload.aggregate === 'object'
      ? payload.aggregate
      : {},
  };
}

export function findRunFeedback(recent, runId) {
  if (runId == null) return null;
  return (Array.isArray(recent) ? recent : []).find(
    (item) => Number(item?.run_id) === Number(runId),
  ) || null;
}

export function buildFeedbackPayload(helpful, comment) {
  const text = String(comment || '').trim().slice(0, FEEDBACK_COMMENT_MAX_LENGTH);
  return {
    helpful: typeof helpful === 'boolean' ? helpful : null,
    comment: text,
  };
}

export function canSubmitFeedback(helpful, comment) {
  return typeof helpful === 'boolean' || Boolean(String(comment || '').trim());
}
