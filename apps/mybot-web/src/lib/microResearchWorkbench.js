/** Client-side rules for the micro-research workbench. Images go out on the existing message attachment field. */

export const MAX_REFERENCE_IMAGES = 4;
export const MAX_REFERENCE_IMAGE_BYTES = 5 * 1024 * 1024;

const IMAGE_TYPES = new Set(['image/png', 'image/jpeg', 'image/webp', 'image/gif']);

/** Failed runs with these codes, and a run the owner stopped, ask whether to continue. */
const EARLY_STOP_ERRORS = new Set([
  'generation_no_progress',
  // A seal that has used its repair allowance is folded into this code.
  // Continue still submits the current prompt and does not send restart.
  'self_test_failed',
  'generation_timeout',
  'token_budget_exceeded',
  'generation_budget_exceeded',
  'tool_budget_exceeded',
  'context_budget_exceeded',
  'context_limit_exceeded',
  'coding_session_capacity_exceeded',
  'generation_stopped',
]);

export function microEarlyStopCode(run) {
  if (run?.status === 'stopped') return 'generation_stopped';
  const code = String(run?.error || '');
  return run?.status === 'failed' && EARLY_STOP_ERRORS.has(code) ? code : '';
}

export function acceptReferenceImages(files, existingCount = 0) {
  const accepted = [];
  let rejected = '';
  const list = Array.from(files || []);
  for (const file of list) {
    if (existingCount + accepted.length >= MAX_REFERENCE_IMAGES) {
      rejected = rejected || 'limit';
      break;
    }
    const type = String(file?.type || '').toLowerCase();
    if (!IMAGE_TYPES.has(type)) {
      rejected = rejected || 'type';
      continue;
    }
    const size = Number(file?.size || 0);
    if (!Number.isFinite(size) || size <= 0 || size > MAX_REFERENCE_IMAGE_BYTES) {
      rejected = rejected || 'size';
      continue;
    }
    accepted.push(file);
  }
  return { accepted, rejected };
}
