/** Composer research-mode toggle — local UI state only, never persisted. */

export const RESEARCH_MODE_ORCHESTRATED = 'orchestrated';
export const DEFAULT_RESEARCH_MODE_ENABLED = false;
export const RESEARCH_MODE_TOGGLE_CLASS = 'research-mode-toggle';
export const RESEARCH_MODE_ON_CLASS = 'is-on';

export function toggleResearchMode(enabled) {
  return !enabled;
}

/**
 * extras passed to CommandBar onSubmit / useChatFlow handleSend.
 * Off → omit research_mode so the API stays on auto routing.
 */
export function researchModeSubmitExtras(enabled, extras = {}) {
  const next = extras && typeof extras === 'object' ? { ...extras } : {};
  if (enabled) next.research_mode = RESEARCH_MODE_ORCHESTRATED;
  else delete next.research_mode;
  return next;
}

export function researchModeToggleClassName(enabled) {
  return enabled
    ? `${RESEARCH_MODE_TOGGLE_CLASS} ${RESEARCH_MODE_ON_CLASS}`
    : RESEARCH_MODE_TOGGLE_CLASS;
}

export function researchModeHintVisible(enabled) {
  return Boolean(enabled);
}
