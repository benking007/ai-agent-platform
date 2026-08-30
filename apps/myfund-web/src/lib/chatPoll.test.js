import { describe, it } from 'node:test';
import assert from 'node:assert/strict';
import { shouldContinuePolling, shouldFailPollTimeout } from './chatPoll.js';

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
