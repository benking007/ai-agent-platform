import { describe, it } from 'node:test';
import assert from 'node:assert/strict';
import {
  buildPollErrorMessage,
  createPollRetryPolicy,
  isRetryablePollError,
  resolvePollFailure,
  shouldContinuePolling,
  shouldFailPollTimeout,
} from './chatPoll.js';

describe('poll retry recovery', () => {
  it('keeps collected events when one transient failure schedules a retry', () => {
    const events = [{ seq: 1, kind: 'reason', text: '正在分析持仓' }];
    const policy = createPollRetryPolicy();
    const failure = resolvePollFailure(policy, { status: 502 }, events);

    assert.equal(failure.retryDelay, 1_000);
    assert.equal(failure.events, events);
    assert.deepEqual(failure.events, [{ seq: 1, kind: 'reason', text: '正在分析持仓' }]);
  });

  it('resets backoff after the retried poll succeeds', () => {
    const policy = createPollRetryPolicy();

    assert.equal(policy.failed({ status: 0 }), 1_000);
    policy.succeeded();
    assert.equal(policy.failed({ status: 503 }), 1_000);
  });

  it('carries collected events into the assistant message after retries are exhausted', () => {
    const policy = createPollRetryPolicy();
    const error = Object.assign(new Error('gateway timeout'), { status: 504 });
    const events = [
      { seq: 1, kind: 'reason', text: '读取财务数据' },
      { seq: 2, kind: 'tool', text: '已获取利润表' },
    ];

    assert.equal(resolvePollFailure(policy, error, events).retryDelay, 1_000);
    assert.equal(resolvePollFailure(policy, error, events).retryDelay, 3_000);
    assert.equal(resolvePollFailure(policy, error, events).retryDelay, 6_000);
    const exhausted = resolvePollFailure(policy, error, events);
    assert.equal(exhausted.retryDelay, null);

    const message = buildPollErrorMessage(exhausted.error, '诊断请求失败', 'session-1');
    assert.deepEqual(message.events, events);
    assert.equal(message.content, '诊断请求失败');
    assert.equal(message.session_id, 'session-1');
  });

  it('only retries transport and temporary gateway errors', () => {
    assert.equal(isRetryablePollError({ status: 0 }), true);
    assert.equal(isRetryablePollError({ status: 502 }), true);
    assert.equal(isRetryablePollError({ status: 503 }), true);
    assert.equal(isRetryablePollError({ status: 504 }), true);
    assert.equal(isRetryablePollError({ name: 'TimeoutError' }), true);
    assert.equal(isRetryablePollError({ status: 400 }), false);
    assert.equal(isRetryablePollError({ status: 401 }), false);
  });
});

describe('shouldFailPollTimeout', () => {
  it('does not timeout while backend is still running', () => {
    assert.equal(shouldFailPollTimeout(60, 60, 'running'), false);
    assert.equal(shouldFailPollTimeout(120, 60, 'running'), false);
  });

  it('times out when ticks exceed max and job is not running', () => {
    assert.equal(shouldFailPollTimeout(60, 60, undefined), true);
    assert.equal(shouldFailPollTimeout(60, 60, 'queued'), true);
    assert.equal(shouldFailPollTimeout(59, 60, undefined), false);
  });

  it('does not treat terminal states as poll timeout', () => {
    assert.equal(shouldFailPollTimeout(99, 60, 'done'), false);
    assert.equal(shouldFailPollTimeout(99, 60, 'failed'), false);
    assert.equal(shouldFailPollTimeout(99, 60, 'stopped'), false);
  });
});

describe('shouldContinuePolling', () => {
  it('keeps polling a running job past the tick cap', () => {
    assert.equal(shouldContinuePolling({ ticks: 80, maxTicks: 60, status: 'running' }), true);
  });

  it('stops on terminal status', () => {
    assert.equal(shouldContinuePolling({ ticks: 1, maxTicks: 60, status: 'done' }), false);
    assert.equal(shouldContinuePolling({ ticks: 1, maxTicks: 60, status: 'stopped' }), false);
  });
});
