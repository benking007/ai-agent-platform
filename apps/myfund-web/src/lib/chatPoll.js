const TERMINAL_JOB = new Set(['done', 'failed', 'stopped']);

/** 后端仍 running 时不因本地 tick 上限假超时。 */
export function shouldFailPollTimeout(ticks, maxTicks, status) {
  if (status === 'running') return false;
  if (TERMINAL_JOB.has(status)) return false;
  return ticks >= maxTicks;
}

export function shouldContinuePolling({ ticks, maxTicks, status }) {
  if (TERMINAL_JOB.has(status)) return false;
  if (status === 'running') return true;
  return ticks < maxTicks;
}
