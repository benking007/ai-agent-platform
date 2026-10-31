import assert from 'node:assert/strict';
import test from 'node:test';
import { currentExecutionTurn, executionHistoryTurns, executionRegion, isExecutionPending } from './executionView.js';
import { isExecutionRunning } from './turnPlan.js';

const turn = (id, phase, extra = {}) => ({ run: { id, status: 'running', ...extra }, plan: { run_id: id, phase, outcome: '' } });

test('execution region follows the right content column without using app-wide centering', () => {
  assert.deepEqual(executionRegion({ left: 260, top: 48, width: 1140, height: 752 }, { width: 1400, height: 800 }), { left: 260, top: 48, width: 1140, height: 752 });
});

test('execution region clamps oversize, negative, offscreen and fractional rectangles to the viewport', () => {
  assert.deepEqual(executionRegion({ left: -20, top: -10, width: 1600, height: 950 }, { width: 1400, height: 800 }), { left: 0, top: 0, width: 1400, height: 800 });
  assert.deepEqual(executionRegion({ left: 1500, top: 810, width: 100, height: 100 }, { width: 1400, height: 800 }), { left: 1400, top: 800, width: 0, height: 0 });
  assert.deepEqual(executionRegion({ left: -200, top: -200, width: 100, height: 100 }, { width: 390, height: 640 }), { left: 0, top: 0, width: 0, height: 0 });
  assert.deepEqual(executionRegion({ left: 24.5, top: 20.25, width: 800, height: 900 }, { width: 390, height: 640 }), { left: 24.5, top: 20.25, width: 365.5, height: 619.75 });
});

test('invalid or absent regions use the full viewport; outputs remain finite and nonnegative', () => {
  const viewport = { width: 390, height: 640 };
  for (const rect of [null, {}, { left: NaN, top: 0, width: 100, height: 100 }, { left: 0, top: 0, width: Infinity, height: 100 }, { left: 0, top: 0, width: 0, height: 100 }, { left: 0, top: 0, width: 100, height: -1 }]) {
    assert.deepEqual(executionRegion(rect, viewport), { left: 0, top: 0, ...viewport });
  }
  assert.deepEqual(executionRegion(null, { width: Infinity, height: -10 }), { left: 0, top: 0, width: 0, height: 0 });
  assert.deepEqual(executionRegion(), { left: 0, top: 0, width: 0, height: 0 });
});

test('pending launcher hides at idle/history and stays available for first request and all live V2 states', () => {
  assert.equal(isExecutionPending(null), false);
  assert.equal(isExecutionPending(null, [], true), true);
  for (const phase of ['planning', 'running', 'finalizing', 'paused', 'waiting_user', 'queued']) {
    assert.equal(isExecutionPending({ phase }), true, phase);
    assert.equal(isExecutionPending(null, [turn(1, phase)]), true, phase);
  }
  for (const phase of ['completed', 'partial', 'failed', 'cancelled', 'expired']) {
    assert.equal(isExecutionPending({ phase }), false, phase);
    assert.equal(isExecutionPending(null, [turn(1, phase)]), false, phase);
  }
  assert.equal(isExecutionPending({ phase: 'running', outcome: 'completed' }), false);
  assert.equal(isExecutionPending({ phase: 'unknown' }), false);
});

test('legacy pending is supported but a terminal plan overrides stale legacy running and queue never sways', () => {
  for (const status of ['running', 'queued', 'waiting_user']) assert.equal(isExecutionPending(null, [{ id: 1, status }]), true);
  for (const status of ['succeeded', 'failed', 'cancelled', 'expired']) assert.equal(isExecutionPending(null, [{ id: 1, status }]), false);
  assert.equal(isExecutionPending(null, [{ id: 1, status: 'running', turn_plan: { phase: 'completed' } }]), false);
  assert.equal(isExecutionPending({ phase: 'completed' }, [{ id: 2, status: 'running' }]), true);
  assert.equal(isExecutionRunning({ phase: 'queued' }), false);
  assert.equal(isExecutionRunning(null, [{ status: 'queued' }]), false);
});

test('history contains terminal work only, deduplicates and sorts newest-first without mutating input', () => {
  const turns = [turn(1, 'completed', { created_at: '2026-10-31T10:00:00Z' }), turn(4, 'running'), turn(2, 'failed', { created_at: '2026-10-31T11:00:00Z' }), turn(5, 'queued'), { run: { id: 3, status: 'succeeded', created_at: '2026-10-31T12:00:00Z' }, plan: null }, turn(2, 'failed', { created_at: '2026-10-31T11:00:00Z' }), { run: { id: 6, status: 'waiting_user' } }, turn(7, 'paused')];
  const original = [...turns];
  assert.deepEqual(executionHistoryTurns(turns).map((item) => item.run.id), [3, 2, 1]);
  assert.deepEqual(turns, original);
  assert.deepEqual(executionHistoryTurns([{ run: { id: 3, status: 'succeeded' } }, { run: { id: 10, status: 'failed' } }]).map((item) => item.run.id), [10, 3]);
  assert.deepEqual(executionHistoryTurns([null, {}, { run: { id: 1 } }]), []);
});

test('a newer authoritative duplicate plan determines whether a turn is historical', () => {
  const old = turn(1, 'completed'); old.plan.seq = 1;
  const active = turn(1, 'running'); active.plan.seq = 2;
  assert.deepEqual(executionHistoryTurns([active, old]), []);
  assert.deepEqual(executionHistoryTurns([active, { run: { id: 1, status: 'failed' } }]), []);
});

test('explicit initial, current then live IDs win and missing IDs fall through', () => {
  const turns = [turn(10, 'completed'), turn(11, 'running'), turn(12, 'queued')];
  assert.equal(currentExecutionTurn(turns, { initialRunId: '10', currentRunId: 11, liveRunId: 12 }), turns[0]);
  assert.equal(currentExecutionTurn(turns, { initialRunId: 999, currentRunId: 11, liveRunId: 12 }), turns[1]);
  assert.equal(currentExecutionTurn(turns, { currentRunId: 999, liveRunId: 12 }), turns[2]);
});

test('default selection prefers active work, then queued work, then latest history regardless of array order', () => {
  const history = turn(30, 'completed'); const queued = turn(20, 'queued'); const running = turn(10, 'running');
  assert.equal(currentExecutionTurn([history, queued, running]), running);
  assert.equal(currentExecutionTurn([queued, history]), queued);
  const paused = turn(11, 'paused');
  assert.equal(currentExecutionTurn([queued, paused, history]), paused);
  assert.equal(currentExecutionTurn([history, turn(40, 'failed')]).run.id, 40);
  assert.equal(currentExecutionTurn([{ run: { id: 1, status: 'succeeded' } }, { run: { id: 2, status: 'running' } }]).run.id, 2);
  assert.equal(currentExecutionTurn([], {}), null);
});

test('mixed-version rollout keeps executing legacy ahead of newer queued or paused V2 controls', () => {
  const legacy = { run: { id: 10, status: 'running' }, plan: null };
  const queued = turn(11, 'queued');
  const paused = turn(12, 'paused');
  const foreground = currentExecutionTurn([queued, paused, legacy]);
  assert.equal(foreground, legacy);
  assert.equal(foreground.plan, null);
  assert.equal(currentExecutionTurn([queued, paused, legacy], { currentRunId: foreground.run.id }), legacy);
  assert.equal(currentExecutionTurn([queued, { run: { id: 10, status: 'cancelled' } }]), queued);
});
