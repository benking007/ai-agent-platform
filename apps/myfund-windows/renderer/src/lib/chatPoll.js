const TERMINAL_JOB = new Set(['done', 'failed', 'stopped']);

export const POLL_RETRY_DELAYS_MS = [1_000, 3_000, 6_000];

export function isRetryablePollError(error) {
  const status = Number(error?.status);
  if ([0, 502, 503, 504].includes(status)) return true;
  if (error?.data?.code === 'request_timeout') return true;
  return error?.name === 'TimeoutError' || error?.name === 'TypeError';
}

export function createPollRetryPolicy(delays = POLL_RETRY_DELAYS_MS) {
  let consecutiveFailures = 0;
  return {
    failed(error) {
      if (!isRetryablePollError(error)) return null;
      const delay = delays[consecutiveFailures];
      if (!Number.isFinite(delay)) return null;
      consecutiveFailures += 1;
      return delay;
    },
    succeeded() {
      consecutiveFailures = 0;
    },
  };
}

export function pollErrorWithEvents(error, events = []) {
  const pollEvents = Array.isArray(events) ? [...events] : [];
  if (!pollEvents.length) return error;
  const wrapped = new Error(error?.message || String(error || ''));
  wrapped.name = error?.name || 'Error';
  wrapped.status = error?.status;
  wrapped.data = error?.data;
  wrapped.cause = error;
  wrapped.pollEvents = pollEvents;
  return wrapped;
}

export function resolvePollFailure(policy, error, events = []) {
  const retryDelay = policy.failed(error);
  if (retryDelay !== null) return { retryDelay, events };
  return { retryDelay: null, error: pollErrorWithEvents(error, events), events };
}

export function buildPollErrorMessage(error, content, sessionId) {
  const message = { role: 'assistant', content };
  if (Array.isArray(error?.pollEvents) && error.pollEvents.length) {
    message.events = error.pollEvents;
  }
  if (sessionId) message.session_id = sessionId;
  return message;
}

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
