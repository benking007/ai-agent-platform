import { describe, it } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import {
  HISTORY_RETRY_DELAYS_MS,
  createHistoryRetryPolicy,
  fetchWithHistoryRetry,
  historyRetryDelayMs,
  isHistoryRetryCancelled,
  isRetryableHistoryError,
  shouldShowHistoryEmptyState,
  shouldShowHistoryErrorState,
} from './historyRetry.js';

describe('isRetryableHistoryError', () => {
  it('does not retry auth, missing, or validation errors', () => {
    assert.equal(isRetryableHistoryError({ status: 401 }), false);
    assert.equal(isRetryableHistoryError({ status: 403 }), false);
    assert.equal(isRetryableHistoryError({ status: 404 }), false);
    assert.equal(isRetryableHistoryError({ status: 422 }), false);
  });

  it('retries network errors and 5xx', () => {
    assert.equal(isRetryableHistoryError({ status: 0 }), true);
    assert.equal(isRetryableHistoryError({ status: 500 }), true);
    assert.equal(isRetryableHistoryError({ status: 502 }), true);
    assert.equal(isRetryableHistoryError({ status: 503 }), true);
    assert.equal(isRetryableHistoryError({ name: 'TypeError' }), true);
    assert.equal(isRetryableHistoryError({ name: 'TimeoutError' }), true);
    assert.equal(isRetryableHistoryError({ data: { code: 'request_timeout' } }), true);
    assert.equal(isRetryableHistoryError(new Error('failed to fetch')), true);
  });

  it('does not retry other 4xx', () => {
    assert.equal(isRetryableHistoryError({ status: 400 }), false);
    assert.equal(isRetryableHistoryError({ status: 409 }), false);
  });
});

describe('history retry backoff', () => {
  it('uses 1s/2s/4s backoff and at most three retries', () => {
    assert.deepEqual(HISTORY_RETRY_DELAYS_MS, [1_000, 2_000, 4_000]);
    assert.equal(historyRetryDelayMs(0), 1_000);
    assert.equal(historyRetryDelayMs(1), 2_000);
    assert.equal(historyRetryDelayMs(2), 4_000);
    assert.equal(historyRetryDelayMs(3), null);

    const policy = createHistoryRetryPolicy();
    const transient = { status: 503 };
    assert.equal(policy.failed(transient), 1_000);
    assert.equal(policy.failed(transient), 2_000);
    assert.equal(policy.failed(transient), 4_000);
    assert.equal(policy.failed(transient), null);
  });

  it('resets backoff after a successful load', () => {
    const policy = createHistoryRetryPolicy();
    assert.equal(policy.failed({ status: 0 }), 1_000);
    policy.succeeded();
    assert.equal(policy.failed({ status: 500 }), 1_000);
  });
});

describe('fetchWithHistoryRetry', () => {
  it('returns on first success', async () => {
    const sleeps = [];
    const result = await fetchWithHistoryRetry(async () => ({ messages: [] }), {
      sleep: async (ms) => { sleeps.push(ms); },
    });
    assert.deepEqual(result, { messages: [] });
    assert.deepEqual(sleeps, []);
  });

  it('retries then succeeds', async () => {
    const sleeps = [];
    let attempts = 0;
    const result = await fetchWithHistoryRetry(async () => {
      attempts += 1;
      if (attempts < 3) {
        const error = new Error('bad gateway');
        error.status = 502;
        throw error;
      }
      return { messages: [{ role: 'user', content: 'hi' }] };
    }, {
      sleep: async (ms) => { sleeps.push(ms); },
    });
    assert.equal(attempts, 3);
    assert.deepEqual(sleeps, [1_000, 2_000]);
    assert.equal(result.messages[0].content, 'hi');
  });

  it('fails immediately on 401', async () => {
    let attempts = 0;
    const error = Object.assign(new Error('unauthorized'), { status: 401 });
    await assert.rejects(
      () => fetchWithHistoryRetry(async () => {
        attempts += 1;
        throw error;
      }, { sleep: async () => { throw new Error('should not sleep'); } }),
      (err) => err.status === 401,
    );
    assert.equal(attempts, 1);
  });

  it('fails immediately on 404', async () => {
    let attempts = 0;
    const error = Object.assign(new Error('missing'), { status: 404 });
    await assert.rejects(
      () => fetchWithHistoryRetry(async () => {
        attempts += 1;
        throw error;
      }, { sleep: async () => { throw new Error('should not sleep'); } }),
      (err) => err.status === 404,
    );
    assert.equal(attempts, 1);
  });

  it('exhausts three retries then throws', async () => {
    const sleeps = [];
    let attempts = 0;
    const error = Object.assign(new Error('gateway timeout'), { status: 504 });
    await assert.rejects(
      () => fetchWithHistoryRetry(async () => {
        attempts += 1;
        throw error;
      }, {
        sleep: async (ms) => { sleeps.push(ms); },
      }),
      (err) => err.status === 504,
    );
    assert.equal(attempts, 4);
    assert.deepEqual(sleeps, [1_000, 2_000, 4_000]);
  });

  it('stops when cancelled', async () => {
    let attempts = 0;
    let cancelled = false;
    const error = Object.assign(new Error('offline'), { status: 0 });
    await assert.rejects(
      () => fetchWithHistoryRetry(async () => {
        attempts += 1;
        cancelled = true;
        throw error;
      }, {
        isCancelled: () => cancelled && attempts > 0,
        sleep: async () => { throw new Error('should not sleep after cancel'); },
      }),
      (err) => isHistoryRetryCancelled(err),
    );
    assert.equal(attempts, 1);
  });
});

describe('history failure visibility', () => {
  it('hides empty history while loading or after a load failure', () => {
    assert.equal(shouldShowHistoryEmptyState({ messageCount: 0 }), true);
    assert.equal(shouldShowHistoryEmptyState({
      messageCount: 0,
      historyLoading: true,
    }), false);
    assert.equal(shouldShowHistoryEmptyState({
      messageCount: 0,
      historyError: '网络错误',
    }), false);
    assert.equal(shouldShowHistoryErrorState({ historyError: '网络错误' }), true);
    assert.equal(shouldShowHistoryErrorState({
      historyError: '网络错误',
      diagnosing: true,
    }), false);
    assert.equal(shouldShowHistoryErrorState({ historyError: '' }), false);
  });
});

describe('history retry wiring', () => {
  const chatPage = readFileSync(new URL('../pages/Chat.jsx', import.meta.url), 'utf8');
  const chatFlow = readFileSync(new URL('../hooks/useChatFlow.js', import.meta.url), 'utf8');
  const chatStream = readFileSync(new URL('../components/ChatStream.jsx', import.meta.url), 'utf8');

  it('Chat.jsx wires history error and retry into ChatStream', () => {
    assert.match(chatPage, /historyError/);
    assert.match(chatPage, /retryHistory|onRetryHistory/);
    assert.match(chatPage, /historyError=\{historyError\}/);
    assert.match(chatPage, /onRetryHistory=\{retryHistory\}/);
  });

  it('useChatFlow loads session history through fetchWithHistoryRetry', () => {
    assert.match(chatFlow, /fetchWithHistoryRetry/);
    assert.match(chatFlow, /chatApi\s*\n\s*\.session|chatApi\.session/);
    assert.match(chatFlow, /setHistoryError/);
    assert.match(chatFlow, /common\.retry|retryHistory/);
  });

  it('ChatStream shows load-failed copy and common.retry instead of empty history', () => {
    assert.match(chatStream, /shouldShowHistoryErrorState/);
    assert.match(chatStream, /shouldShowHistoryEmptyState/);
    assert.match(chatStream, /artifacts\.loadFailed/);
    assert.match(chatStream, /common\.retry/);
    assert.match(chatStream, /btn-secondary/);
    assert.match(chatStream, /data-testid="chat-history-error"/);
    assert.match(chatStream, /empty-state/);
  });
});
