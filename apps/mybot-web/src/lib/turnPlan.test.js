import assert from 'node:assert/strict';
import test from 'node:test';
import { threadItems } from './thread.js';
import { emptyLive, reduceStreamEvent } from './liveStream.js';
import { activeTurnPlan, addTurnPlanItems, confirmedTurnControlPlan, emptyTurnPlans, isExecutionRunning, isTurnPlanTerminal, mergeTurnPlan, normalizeTurnPlan, reduceTurnPlans, turnControlOutcomeUnknown, turnControlRequest, turnPlanProgress } from './turnPlan.js';

function plan(extra = {}) {
  return { run_id: 7, bot_id: 2, turn_id: 'run:7', plan_version: 1, goal_revision: 1, task_state_version: 1, seq: 3, phase: 'running', outcome: '', tasks: [{ task_id: 'evidence', title: '核对原文', status: 'in_progress', acceptance: ['来源及期间一致'] }, { task_id: 'counter', title: '核对反证', status: 'blocked', blocker: '缺少公告原文' }], ...extra };
}

test('execution avatar moves only during actual running phases, not queued/waiting/terminal work', () => {
  for (const phase of ['planning', 'running', 'finalizing']) assert.equal(isExecutionRunning(plan({ phase })), true);
  for (const phase of ['queued', 'paused', 'waiting_user', 'completed', 'partial', 'failed', 'cancelled', 'expired']) {
    assert.equal(isExecutionRunning(plan({ phase }), [{ status: 'running' }]), false, phase);
  }
  assert.equal(isExecutionRunning(plan({ phase: 'running', outcome: 'partial' })), false);
  assert.equal(isExecutionRunning(null, [{ status: 'queued' }]), false);
  assert.equal(isExecutionRunning(null, [{ status: 'running' }]), true);
  assert.equal(isExecutionRunning(null, [{ status: 'running', turn_plan: plan({ phase: 'completed', outcome: 'completed' }) }]), false);
});

test('plan normalization binds the run and bot rather than trusting a foreign snapshot', () => {
  assert.equal(normalizeTurnPlan(plan(), { botId: 3 }), null);
  assert.equal(normalizeTurnPlan(plan(), { botId: 2, runId: 8 }), null);
  assert.equal(normalizeTurnPlan({ ...plan(), plan_version: 0 }, { botId: 2 }), null);
  assert.equal(normalizeTurnPlan({ ...plan(), tasks: [{ task_id: 'x' }, { task_id: 'x' }] }), null);
  assert.equal(normalizeTurnPlan(plan(), { botId: 2 }).tasks[1].status, 'blocked');
});

test('unknown states cannot be presented as completed', () => {
  const snapshot = normalizeTurnPlan(plan({ tasks: [{ task_id: 'x', status: 'definitely_done' }] }));
  assert.equal(snapshot.tasks[0].status, 'unknown');
  assert.equal(turnPlanProgress(snapshot).completed, 0);
});

test('state changes within one immutable plan version update the keyed snapshot', () => {
  let state = emptyTurnPlans(2);
  state = reduceTurnPlans(state, { botId: 2, plan: plan() });
  const next = reduceTurnPlans(state, { botId: 2, plan: plan({ task_state_version: 2, seq: 4, tasks: [{ task_id: 'evidence', status: 'completed' }] }) });
  assert.equal(Object.keys(next.byRun).length, 1);
  assert.equal(next.byRun[7].tasks[0].status, 'completed');
  assert.equal(next.byRun[7].plan_version, 1);
});

test('duplicate and out-of-order snapshots do not regress state or append cards', () => {
  const current = normalizeTurnPlan(plan({ plan_version: 3, task_state_version: 8, seq: 30 }));
  assert.equal(mergeTurnPlan(current, plan({ plan_version: 2, task_state_version: 100, seq: 99 })), current);
  assert.equal(mergeTurnPlan(current, plan({ plan_version: 3, task_state_version: 7, seq: 99 })), current);
  assert.equal(mergeTurnPlan(current, current), current);
});

test('terminal plans cannot be resurrected by delayed running polling', () => {
  const ended = normalizeTurnPlan(plan({ phase: 'completed', outcome: 'partial' }));
  assert.ok(isTurnPlanTerminal(ended));
  assert.equal(mergeTurnPlan(ended, plan({ task_state_version: 20, seq: 99 })), ended);
  assert.equal(turnPlanProgress(ended).blocked, 1);
  assert.equal(turnPlanProgress(ended).completed, 0);
});

test('switching bots resets plan ownership and rejects late prior-bot responses', () => {
  let state = reduceTurnPlans(emptyTurnPlans(2), { botId: 2, plan: plan() });
  state = reduceTurnPlans(state, { type: 'reset', botId: 3 });
  const ignored = reduceTurnPlans(state, { botId: 2, plan: plan() });
  assert.equal(ignored, state);
  assert.deepEqual(ignored.byRun, {});
});

test('two identical user questions still receive distinct correctly positioned plan cards', () => {
  const first = plan({ phase: 'completed', outcome: 'completed' });
  const second = plan({ run_id: 8, turn_id: 'run:8' });
  const runs = [{ id: 7, user_message: '继续研究', status: 'succeeded', answer: '第一轮', turn_plan: first }, { id: 8, user_message: '继续研究', status: 'running', turn_plan: second }];
  const items = addTurnPlanItems(threadItems(runs, { withRunId: true }), runs, emptyTurnPlans(2), 2);
  assert.deepEqual(items.filter((item) => item.role === 'turn_plan').map((item) => item.runId), [7, 8]);
  assert.deepEqual(items.slice(0, 3).map((item) => item.role), ['user', 'turn_plan', 'bot']);
  assert.equal(items.filter((item) => item.role === 'status').length, 0);
  assert.equal(items.find((item) => item.role === 'bot').text, '第一轮');
});

test('historical background turns get one plan without inventing a user message', () => {
  const runs = [{ id: 7, origin: 'schedule', status: 'running', turn_plan: plan() }];
  const items = addTurnPlanItems(threadItems(runs, { withRunId: true }), runs, emptyTurnPlans(2), 2);
  assert.deepEqual(items.map((item) => item.role), ['turn_plan']);
});

test('legacy turns do not acquire fictional plans or task completion', () => {
  const runs = [{ id: 7, user_message: '你好', status: 'running' }];
  const original = threadItems(runs, { withRunId: true });
  assert.deepEqual(addTurnPlanItems(original, runs, emptyTurnPlans(2), 2), original);
});

test('plan snapshots use their own cursor and cannot discard answer deltas', () => {
  let live = reduceStreamEvent(emptyLive(7, 2), { kind: 'answer_delta', seq: 4, text: '已经收到的正文' });
  live = reduceStreamEvent(live, { kind: 'turn_plan', seq: 500, plan: plan({ seq: 300, task_state_version: 3 }) });
  assert.equal(live.lastSeq, 4);
  live = reduceStreamEvent(live, { kind: 'answer_delta', seq: 5, text: '继续' });
  assert.equal(live.answer, '已经收到的正文继续');
  assert.equal(live.turnPlan.task_state_version, 3);
  assert.equal(reduceStreamEvent(live, { kind: 'turn_plan', plan: plan({ task_state_version: 2 }) }), live);
});

test('a real plan suppresses legacy string TODO append events', () => {
  let live = reduceStreamEvent(emptyLive(7, 2), { kind: 'turn_plan', plan: plan() });
  live = reduceStreamEvent(live, { kind: 'step', step: 'plan', seq: 5, items: ['重复规划'] });
  assert.deepEqual(live.steps, []);
});

test('pause done is not final: an acknowledged newer resume reopens with the answer cursor intact', () => {
  let live = reduceStreamEvent(emptyLive(7, 2), { kind: 'turn_plan', plan: plan({ phase: 'paused' }) });
  live = reduceStreamEvent(live, { kind: 'answer_delta', seq: 5, text: '已有的研究结果' });
  live = reduceStreamEvent(live, { kind: 'done', status: 'paused', seq: 6 });
  assert.equal(live.done, true);
  const resumed = reduceStreamEvent(live, { kind: 'turn_plan', plan: plan({ phase: 'queued', task_state_version: 2, seq: 4 }) });
  assert.equal(resumed.done, false);
  assert.equal(resumed.lastSeq, 6);
  assert.equal(resumed.answer, '已有的研究结果');
  const answer = reduceStreamEvent(resumed, { kind: 'answer_delta', seq: 7, text: '继续研究' });
  assert.equal(answer.answer, '已有的研究结果继续研究');
  assert.equal(answer.lastSeq, 7);
});

test('waiting-user resume and stale snapshots cannot reset a completed answer', () => {
  const paused = { ...emptyLive(7, 2), turnPlan: normalizeTurnPlan(plan({ phase: 'waiting_user' })), done: true, status: 'waiting_user', lastSeq: 8, answer: '请补充' };
  assert.equal(reduceStreamEvent(paused, { kind: 'turn_plan', plan: plan() }), paused);
  const resumed = reduceStreamEvent(paused, { kind: 'turn_plan', plan: plan({ task_state_version: 2, seq: 9 }) });
  assert.equal(resumed.done, false);
  const finished = { ...paused, status: 'succeeded', turnPlan: normalizeTurnPlan(plan({ phase: 'completed', outcome: 'completed' })) };
  assert.equal(reduceStreamEvent(finished, { kind: 'turn_plan', plan: plan({ task_state_version: 50, seq: 70 }) }), finished);
});

test('server controls carry expected version and a caller-owned idempotency key', () => {
  assert.deepEqual(turnControlRequest('steer', plan(), '  只分析现金流  ', 'request-1'), { action: 'steer', expected_plan_version: 1, goal_revision: 1, client_request_id: 'request-1', text: '只分析现金流' });
  assert.equal(turnControlRequest('pause', plan(), '', 'request-2').action, 'pause');
  assert.throws(() => turnControlRequest('steer', plan(), ' '));
  assert.throws(() => turnControlRequest('approve_trade', plan(), 'yes'));
});

test('only a same-bot/run snapshot acknowledges controls; ambiguous results retain the retry identity', () => {
  assert.equal(confirmedTurnControlPlan({ plan: plan() }, plan()).run_id, 7);
  for (const response of [{}, { plan: plan({ bot_id: 3 }) }, { plan: plan({ run_id: 99 }) }]) {
    assert.throws(() => confirmedTurnControlPlan(response, plan()), (error) => turnControlOutcomeUnknown(error));
  }
  assert.equal(turnControlOutcomeUnknown({ status: 503 }), true);
  assert.equal(turnControlOutcomeUnknown({ recoverableNetwork: true }), true);
  assert.equal(turnControlOutcomeUnknown({ status: 409 }), false);
  assert.equal(turnControlOutcomeUnknown({ status: 403 }), false);
});

test('paused work can be resumed and does not turn into a completed task', () => {
  const paused = plan({ phase: 'paused' });
  assert.equal(isTurnPlanTerminal(paused), false);
  assert.equal(activeTurnPlan([{ id: 7, turn_plan: paused }], emptyTurnPlans(2), 2).phase, 'paused');
  assert.equal(turnPlanProgress(paused).completed, 0);
});

test('active plan selection prefers working over queued follow-up plans', () => {
  const active = plan();
  const queued = plan({ run_id: 8, turn_id: 'run:8', phase: 'queued' });
  assert.equal(activeTurnPlan([{ id: 8, turn_plan: queued }, { id: 7, turn_plan: active }], emptyTurnPlans(2), 2).run_id, 7);
});
