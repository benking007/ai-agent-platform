import assert from 'node:assert/strict';
import test from 'node:test';
import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { createServer } from 'vite';
import { fileURLToPath } from 'node:url';

test('actual WorkTurn card preserves unresolved history, escaped evidence, accessible disclosure and true task counts', async () => {
  const server = await createServer({ root: fileURLToPath(new URL('../..', import.meta.url)), server: { middlewareMode: true }, appType: 'custom' });
  try {
    const { default: TurnPlanCard } = await server.ssrLoadModule('/src/components/TurnPlanCard.jsx');
    const plan = { run_id: 7, bot_id: 2, plan_version: 3, goal_revision: 2, phase: 'running', outcome: '', goal: '<script>not instruction</script>', tasks: [
      { task_id: 'facts', title: '核验原文', status: 'completed', acceptance: ['来源和期间一致'], evidence_refs: [{ receipt_id: 'receipt:fixture' }] },
      { task_id: 'drivers', title: '核对假设', status: 'blocked', blocker: { reason: '缺少可比披露，不补造数值' }, acceptance: ['同口径可重算'], depends_on: ['facts'] },
    ], revisions: [{ plan_version: 3, goal_revision: 2, reason: '补充目标，保留原始问题' }] };
    const render = (extra = {}) => renderToStaticMarkup(React.createElement(TurnPlanCard, { plan: { ...plan, ...extra }, onControl: () => {}, onSteer: () => {} }));
    const active = render();
    assert.match(active, /1\/2/);
    assert.match(active, /aria-expanded="true"/);
    assert.match(active, /aria-controls=/);
    assert.match(active, /缺少可比披露，不补造数值/);
    assert.match(active, /receipt:fixture/);
    assert.match(active, /补充目标，保留原始问题/);
    assert.match(active, /&lt;script&gt;/);
    assert.doesNotMatch(active, /<script>/);
    assert.match(active, />暂停</);
    assert.match(active, />停止</);
    const terminal = render({ phase: 'partial', outcome: 'partial' });
    assert.match(terminal, /aria-expanded="false"/);
    assert.match(terminal, /turn-plan-body" hidden=""/);
    assert.match(terminal, /缺少可比披露，不补造数值/);
    assert.doesNotMatch(terminal, /turn-plan-controls/);
    assert.doesNotMatch(terminal, /2\/2/);
    assert.match(terminal, /phase-partial">已结束/);
    assert.doesNotMatch(terminal, /阶段性结果|未完成|未解决项保留在计划中，不代表已完成/);
    const failed = render({ phase: 'failed', outcome: 'failed', tasks: [{ task_id: 'retry', title: '核对假设', status: 'failed', acceptance: ['同口径可重算'] }] });
    assert.match(failed, /phase-failed">可重试/);
    assert.match(failed, /turn-plan-task-state">待重试/);
    assert.match(failed, /0\/1/);
    assert.doesNotMatch(failed, />已完成<|未完成/);
    assert.match(render({ phase: 'paused' }), />继续</);
    const queued = render({ phase: 'queued' });
    assert.doesNotMatch(queued, />暂停<|>继续</);
    assert.match(queued, />停止</);
  } finally { await server.close(); }
});
