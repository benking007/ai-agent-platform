import assert from 'node:assert/strict';
import test from 'node:test';
import { confirmedLegacyCancellation, isLegacyCancelUnknown, legacyCancelTarget } from './legacyCancel.js';

test('idle or historical turns never supply a cancellation target', () => {
  assert.equal(legacyCancelTarget(), null);
  assert.equal(legacyCancelTarget(null, null), null);
  for (const status of ['succeeded', 'failed', 'cancelled', 'partial', 'expired', 'completed', 'unknown']) {
    assert.equal(legacyCancelTarget([{ id: 1, status }]), null, status);
    assert.equal(legacyCancelTarget([{ id: 1, status }], { runId: 1, done: false }), null, status);
  }
});

test('the current live run is targeted exactly and preserves its visible partial answer', () => {
  const runs = [{ id: 3, status: 'running', answer: 'old' }, { id: 4, status: 'queued' }];
  assert.deepEqual(legacyCancelTarget(runs, { runId: '3', status: '', done: false, answer: 'partial' }), { id: 3, answer: 'partial' });
  assert.deepEqual(legacyCancelTarget(runs, { runId: 4, status: 'queued', done: false }), { id: 4, answer: '' });
  assert.deepEqual(legacyCancelTarget([], { runId: 8, status: '', done: false, answer: 'new stream' }), { id: 8, answer: 'new stream' });
  assert.deepEqual(legacyCancelTarget([{ id: 9, status: 'waiting_user', answer: 'confirm' }], { runId: 9, status: 'waiting_user', done: false }), { id: 9, answer: 'confirm' });
});

test('fallback targets one running run before any queue and uses recency within the same status', () => {
  const runs = [{ id: 1, status: 'running', answer: 'first' }, { id: 3, status: 'running', answer: 'latest' }, { id: 20, status: 'queued' }, { id: 21, status: 'queued' }];
  const original = [...runs];
  assert.deepEqual(legacyCancelTarget(runs), { id: 3, answer: 'latest' });
  assert.deepEqual(runs, original);
  assert.deepEqual(legacyCancelTarget(runs.slice(2)), { id: 21, answer: '' });
  assert.deepEqual(legacyCancelTarget([{ id: 1, status: 'running', created_at: '2026-10-31T12:00:00Z' }, { id: 3, status: 'running', created_at: '2026-10-31T11:00:00Z' }]), { id: 1, answer: '' });
  assert.equal(legacyCancelTarget([{ id: 6, status: 'waiting_user' }]), null);
});

test('invalid, done and unknown live references cannot become historical cancellation targets', () => {
  for (const runId of [0, -1, '', NaN, Infinity, 1.5, true, {}, 'not-id']) assert.equal(legacyCancelTarget([], { runId, done: false }), null);
  assert.equal(legacyCancelTarget([], { runId: 1, done: true }), null);
  assert.equal(legacyCancelTarget([], { runId: 1, done: false, status: 'unknown' }), null);
  assert.equal(legacyCancelTarget([], { runId: 1, done: false, status: 'failed' }), null);
  assert.equal(legacyCancelTarget([{ id: 1, status: 'running' }], { runId: 1, status: 'succeeded', done: true }), null);
  assert.equal(legacyCancelTarget([{ id: 1, status: 'succeeded' }, { id: 1, status: 'running' }], { runId: 1, done: false }), null);
});

test('V2 runs are excluded whether their plan comes from history or the live stream', () => {
  assert.equal(legacyCancelTarget([{ id: 1, status: 'running', turn_plan: { run_id: 1 } }], { runId: 1, done: false }), null);
  assert.equal(legacyCancelTarget([], { runId: 1, done: false, turnPlan: { run_id: 1 } }), null);
  assert.equal(legacyCancelTarget([{ id: 1, status: 'running' }], { runId: 1, done: false, turnPlan: { run_id: 1 } }), null);
  assert.equal(legacyCancelTarget([], { runId: 1, done: false, turn_plan: { run_id: 1 } }), null);
  assert.equal(legacyCancelTarget([{ id: 1, status: 'running' }, { id: 1, status: 'running', turn_plan: {} }]), null);
  assert.deepEqual(legacyCancelTarget([{ id: 1, status: 'running', turn_plan: {} }, { id: 2, status: 'queued' }]), { id: 2, answer: '' });
});

test('acknowledgement requires the precise bot/run and a known settled status', () => {
  for (const status of ['cancelled', 'succeeded', 'failed', 'partial', 'expired']) {
    const run = { id: '7', bot_id: '2', status, answer: 'kept' };
    assert.equal(confirmedLegacyCancellation({ run }, { botId: 2, runId: 7 }), run);
  }
  const expectUnknown = (response, expected = { botId: 2, runId: 7 }) => assert.throws(() => confirmedLegacyCancellation(response, expected), (error) => error instanceof Error && error.outcomeUnknown === true);
  for (const response of [null, {}, { applied: true }, { run: {} }, { run: { id: 7, status: 'cancelled' } }, { run: { id: 8, bot_id: 2, status: 'cancelled' } }, { run: { id: 7, bot_id: 3, status: 'cancelled' } }]) expectUnknown(response);
  for (const status of ['running', 'queued', 'waiting_user', 'paused', 'completed', 'unknown', '']) expectUnknown({ run: { id: 7, bot_id: 2, status } });
  expectUnknown({ run: { id: 7, bot_id: 2, status: 'cancelled' } }, { botId: null, runId: 7 });
  expectUnknown({ run: { id: 7, bot_id: 2, status: 'cancelled' } }, { botId: 2, runId: 7.5 });
});

test('server, network, timeout and abort errors retain unknown outcome instead of success', () => {
  for (const error of [{ outcomeUnknown: true }, { controlUnconfirmed: true }, { recoverableNetwork: true }, { status: 408 }, { status: 500 }, { status: 502 }, { status: '503' }, { name: 'AbortError' }, { name: 'TimeoutError' }, { name: 'NetworkError' }, { code: 'ETIMEDOUT' }, { code: 'ECONNRESET' }, new TypeError('Failed to fetch'), new TypeError('Load failed'), new Error('request timed out')]) assert.equal(isLegacyCancelUnknown(error), true);
  for (const error of [null, undefined, { status: 400 }, { status: 401 }, { status: 403 }, { status: 404 }, { status: 409 }, new Error('Invalid operation')]) assert.equal(isLegacyCancelUnknown(error), false);
});
