import { clipChars, normalizeChildDataStatus } from '../traceEvents.js';

export { normalizeChildDataStatus as normalizeDataStatus };

export const CHILD_PREVIEW_MAX_CHARS = 48;

/** Tailwind teal-500 / teal-600 — success/complete (not running, not timeout). */
export const CHILD_SUCCESS_TEAL = '#14b8a6';
export const CHILD_SUCCESS_TEAL_STRONG = '#0d9488';
export const CHILD_PARTIAL_HINT_KEY = 'chat.childPartialHint';

export const CHILD_STATUS_KEYS = {
  running: 'chat.childStatusRunning',
  success: 'chat.childStatusSuccess',
  partial: 'chat.childStatusPartial',
  timeout: 'chat.childStatusTimeout',
};

export const CHILD_RUNNING_CLASS = 'is-running is-researching';
export const CHILD_SPINNER_CLASS = 'child-result-spinner';

export const CHILD_CONFIDENCE_KEYS = {
  high: 'chat.childConfidenceHigh',
  medium: 'chat.childConfidenceMedium',
  low: 'chat.childConfidenceLow',
};

export function isChildResultRunning(status) {
  return status === 'running';
}

/** Timeout stays a warning (research timed out). Partial is not a preview warning. */
export function isChildResultWarning(status) {
  return status === 'timeout';
}

export function isChildResultPartial(status) {
  return status === 'partial';
}

export function shouldShowChildPreviewStatus(status) {
  return !isChildResultRunning(status) && !isChildResultPartial(status);
}

export function toChildPreviewLine(value) {
  return String(value || '')
    .replace(/^#{1,6}\s+/gm, '')
    .replace(/\*\*|__/g, '')
    .replace(/^[-*•]\s+/gm, '')
    .replace(/\s+/g, ' ')
    .trim();
}

export function childResultPreviewText(card, maxChars = CHILD_PREVIEW_MAX_CHARS) {
  const summary = toChildPreviewLine(card?.objective_summary);
  const firstFinding = toChildPreviewLine(
    Array.isArray(card?.key_findings) ? card.key_findings[0] : '',
  );
  const source = summary || firstFinding;
  if (!source) return '';
  return clipChars(source, maxChars);
}

export function childResultCardClassName(status) {
  if (isChildResultRunning(status)) {
    return `child-result-card ${CHILD_RUNNING_CLASS}`;
  }
  const safe = ['success', 'partial', 'timeout'].includes(status) ? status : 'partial';
  if (safe === 'partial') {
    return 'child-result-card is-preview is-partial is-success';
  }
  const warning = isChildResultWarning(safe) ? ' is-warning' : '';
  return `child-result-card is-preview is-${safe}${warning}`;
}

export function childResultDataStatusText(card) {
  if (card?.status !== 'partial' && card?.status !== 'timeout') return '';
  const dataStatus = card?.data_status;
  if (!dataStatus) return '';
  if (dataStatus.message) return dataStatus.message;
  if (dataStatus.reason_codes?.length) return dataStatus.reason_codes.join(' · ');
  return '';
}

export function childResultTokenTotal(card) {
  return Number(card?.token_usage?.input_tokens || 0)
    + Number(card?.token_usage?.output_tokens || 0);
}

export function createChildResultModalState(open = false) {
  return { open: Boolean(open) };
}

export function reduceChildResultModal(state, action) {
  const current = state && typeof state === 'object' ? state : createChildResultModalState();
  switch (action?.type) {
    case 'open':
    case 'preview-click':
      return { open: true };
    case 'close':
    case 'escape':
    case 'overlay':
    case 'close-button':
      return { open: false };
    default:
      return current;
  }
}

export function childResultCardView(card, modalState = createChildResultModalState()) {
  const running = isChildResultRunning(card?.status);
  const status = running
    ? 'running'
    : (['success', 'partial', 'timeout'].includes(card?.status) ? card.status : 'partial');
  const open = !running && Boolean(modalState?.open);
  const previewText = childResultPreviewText(card);
  return {
    status,
    running,
    warning: isChildResultWarning(status),
    showPartialHint: isChildResultPartial(status) && open,
    showPreviewStatus: shouldShowChildPreviewStatus(status),
    partialHintKey: isChildResultPartial(status) ? CHILD_PARTIAL_HINT_KEY : '',
    className: childResultCardClassName(status),
    spinnerClassName: running ? CHILD_SPINNER_CLASS : '',
    clickable: !running,
    label: card?.child_label || '',
    previewText,
    collapsed: !open,
    showFindings: false,
    showEvidence: false,
    showTokenDetails: false,
    showModal: open,
    dataStatusText: childResultDataStatusText(card),
    findings: Array.isArray(card?.key_findings) ? card.key_findings : [],
  };
}

export function shouldRenderChildResultCards(cards) {
  return Array.isArray(cards) && cards.length > 0;
}
