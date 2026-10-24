export const INTERRUPTED_BY_RESTART = 'interrupted_by_restart';

export function isInterruptedByRestart(value) {
  return String(value || '').trim() === INTERRUPTED_BY_RESTART;
}
