import test from 'node:test';
import assert from 'node:assert/strict';
import { buildAutomationFlow, flowStatus, flowText } from './automationFlow.js';

const connects = (graph, source, target) => graph.edges.some((edge) => edge.source === source && edge.target === target);

test('empty and malformed historical envelopes never throw or invent execution nodes', () => {
  for (const detail of [null, undefined, false, [], 'legacy', {}, {
    children: [null, 1, false, []], gates: {}, artifacts: [null, false],
    orchestrator: { input: { plan: { tasks: {}, planning_notes: [] } } },
    report: { path: 'final/report.md', exists: false },
  }]) {
    assert.deepEqual(buildAutomationFlow(detail), { nodes: [], edges: [] });
  }
});

test('a workspace-less run shows its real status without fake plan, scripts or report', () => {
  const graph = buildAutomationFlow({ run: { run_id: 7, status: 'failed' }, workspace: { exists: false }, report: { path: 'final/report.md', exists: false } });
  assert.equal(graph.nodes.length, 1);
  assert.equal(graph.nodes[0].data.status, 'failed');
  assert.equal(graph.edges.length, 0);
});

test('parallel children converge at one gate per round and rounds sort numerically', () => {
  const gate = { round: 2, pass: true, path: 'round_02_gate.json' };
  const graph = buildAutomationFlow({
    run: { status: 'success' },
    orchestrator: { input: { plan: { tasks: [{ objective: 'Research', required_dimensions: ['price'] }] } } },
    children: [{ round: 10, child_id: 'repeat' }, { round: 2, child_id: 'repeat', gate }, { round: '2', child_id: 'peer', gate }],
    gates: [gate, { round: 10, pass: false }], report: { exists: true, excerpt: 'Report' },
  });
  assert.equal(graph.nodes.filter((node) => node.data.kind === 'Gate').length, 2);
  assert.ok(connects(graph, 'plan', 'child-1'));
  assert.ok(connects(graph, 'plan', 'child-2'));
  assert.ok(connects(graph, 'child-1', 'gate-0'));
  assert.ok(connects(graph, 'child-2', 'gate-0'));
  assert.ok(connects(graph, 'gate-0', 'child-0'));
  assert.ok(connects(graph, 'gate-1', 'report'));
  assert.equal(graph.nodes.find((node) => node.id === 'child-1').position.x, graph.nodes.find((node) => node.id === 'child-2').position.x);
  assert.equal(new Set(graph.nodes.map((node) => node.id)).size, graph.nodes.length);
});

test('legacy child gates are deduplicated and preserve explicit false', () => {
  const graph = buildAutomationFlow({ children: [
    { round: 1, gate: { pass: false, usable: true } },
    { round: 1, gate: { pass: false, usable: true } },
  ] });
  const gates = graph.nodes.filter((node) => node.data.kind === 'Gate');
  assert.equal(gates.length, 1);
  assert.equal(gates[0].data.status, 'failed');
  assert.equal(gates[0].data.round, 1);
});

test('unknown rounds stay separate without inventing chronology', () => {
  const graph = buildAutomationFlow({ run: { status: 'running' }, children: [
    { round: 1 }, { round: 'broken' }, { round: {} },
  ] });
  assert.ok(connects(graph, 'run', 'child-1'));
  assert.ok(!connects(graph, 'child-0', 'child-1'));
  assert.equal(graph.nodes.find((node) => node.id === 'child-2').data.round, null);
});

test('file associations respect input, plan, child, gate and final paths without duplicate report', () => {
  const graph = buildAutomationFlow({
    run: { status: 'success' },
    orchestrator: { input: { plan_path: 'plan.json', plan: {} } },
    children: [{ round: 1, paths: { result: 'children/result.json' } }],
    gates: [{ round: 1, path: 'gate.json' }],
    report: { path: 'final/report.md', exists: true },
    artifacts: ['bad', null, ...['inputs/quote.json', 'plan.json', 'children/result.json', 'gate.json', 'final/chart.svg', 'final/report.md', 'plan.json'].map((path) => ({ path }))],
  });
  const files = graph.nodes.filter((node) => node.data.kind === 'Artifact');
  assert.equal(files.length, 5);
  for (const [path, source] of [['inputs/quote.json', 'run'], ['plan.json', 'plan'], ['children/result.json', 'child-0'], ['gate.json', 'gate-0'], ['final/chart.svg', 'report']]) {
    const file = files.find((node) => node.data.name === path);
    assert.ok(connects(graph, source, file.id));
    assert.equal(file.data.status, 'recorded');
  }
});

test('file registration never implies report existence or successful execution', () => {
  const graph = buildAutomationFlow({ report: { path: 'final/report.md', exists: false }, artifacts: [{ path: 'final/report.md' }] });
  assert.equal(graph.nodes[0].data.kind, 'Artifact');
  assert.equal(graph.nodes[0].data.status, 'recorded');
});

test('unknown statuses and structured legacy values remain readable', () => {
  assert.equal(flowStatus({ broken: true }), 'unknown');
  assert.equal(flowStatus('timeout'), 'failed');
  assert.equal(flowStatus('partial'), 'warning');
  assert.equal(flowStatus('running'), 'running');
  assert.equal(flowStatus('pending'), 'pending');
  assert.match(flowText({ summary: 'Legacy result' }), /Legacy result/);
  const cyclic = {}; cyclic.self = cyclic;
  assert.equal(flowText(cyclic), '');
});

test('layout stays finite and acyclic for many rounds, duplicate ids and files', () => {
  const graph = buildAutomationFlow({
    run: { status: 'partial' },
    children: Array.from({ length: 40 }, (_, i) => ({ child_id: 'duplicate', round: Math.floor(i / 4) + 1 })),
    artifacts: Array.from({ length: 80 }, (_, i) => ({ path: `derived/file-${i}.json` })),
  });
  for (const node of graph.nodes) {
    assert.ok(Number.isFinite(node.position.x) && Number.isFinite(node.position.y));
    assert.equal(node.deletable, false);
    assert.equal(node.connectable, false);
  }
  for (const edge of graph.edges) {
    const source = graph.nodes.find((node) => node.id === edge.source);
    const target = graph.nodes.find((node) => node.id === edge.target);
    assert.ok(source.position.x < target.position.x);
    assert.equal(edge.reconnectable, false);
  }
});
