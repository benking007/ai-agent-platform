export const HISTORY_RETRY_DELAYS_MS = [1_000, 2_000, 4_000];
export const HISTORY_RETRY_CANCELLED_NAME = 'HistoryRetryCancelled';

const IMMEDIATE_FAIL_STATUSES = new Set([401, 403, 404, 422]);

export function isRetryableHistoryError(error) {
  const status = Number(error?.status);
  if (IMMEDIATE_FAIL_STATUSES.has(status)) return false;
  if (status >= 400 && status < 500) return false;
  if (status >= 500 && status <= 599) return true;
  if (status === 0) return true;
  if (error?.data?.code === 'request_timeout') return true;
  if (error?.name === 'TimeoutError' || error?.name === 'TypeError') return true;
  return !Number.isFinite(status);
}

export function historyRetryDelayMs(attemptIndex, delays = HISTORY_RETRY_DELAYS_MS) {
  const delay = delays[attemptIndex];
  return Number.isFinite(delay) ? delay : null;
}

export function createHistoryRetryPolicy(delays = HISTORY_RETRY_DELAYS_MS) {
  let consecutiveFailures = 0;
  return {
    failed(error) {
      if (!isRetryableHistoryError(error)) return null;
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

export function isHistoryRetryCancelled(error) {
  return error?.name === HISTORY_RETRY_CANCELLED_NAME;
}

function cancelledError() {
  const error = new Error('history retry cancelled');
  error.name = HISTORY_RETRY_CANCELLED_NAME;
  return error;
}

export async function fetchWithHistoryRetry(load, options = {}) {
  const {
    delays = HISTORY_RETRY_DELAYS_MS,
    sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms)),
    isCancelled = () => false,
  } = options;
  const policy = createHistoryRetryPolicy(delays);

  while (true) {
    if (isCancelled()) throw cancelledError();
    try {
      const result = await load();
      policy.succeeded();
      return result;
    } catch (error) {
      if (isHistoryRetryCancelled(error)) throw error;
      const delay = policy.failed(error);
      if (delay == null) throw error;
      if (isCancelled()) throw cancelledError();
      await sleep(delay);
    }
  }
}

export function shouldShowHistoryEmptyState({
  messageCount = 0,
  diagnosing = false,
  historyError = '',
  historyLoading = false,
} = {}) {
  if (historyError || diagnosing || historyLoading) return false;
  return messageCount === 0;
}

export function shouldShowHistoryErrorState({
  historyError = '',
  diagnosing = false,
} = {}) {
  return Boolean(historyError) && !diagnosing;
}
