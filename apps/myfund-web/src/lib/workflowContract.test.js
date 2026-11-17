import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { WORKFLOW_NODE_CONTRACT as CONTRACT } from './workflowContract.js';
import { normalizeNewlines, renderContractModule } from '../../scripts/sync-workflow-contract.mjs';
import {
  NODE_TYPES, NOTIFY_CHANNELS, OUTPUT_FORMATS, PALETTE_NODE_TYPES, PORT_TYPES, SINGLETON_NODE_TYPES,
  edgeAllowed, nodePorts,
} from './workflowGraph.js';
import {
  DEFAULT_WATCH_ACTION, DEFAULT_WATCH_COOLDOWN_SEC, DEFAULT_WATCH_INTERVAL_SEC, FIELD_ROLES, FIELD_ROLE_GROUP_ORDER,
  GATE_ON_MISS, GATE_OPS, GATE_OPS_BY_TYPE, MAX_WATCH_DAILY_LIMIT, MIN_WATCH_INTERVAL_SEC, SENTINEL_NODE_TYPES,
  WATCH_ACTIONS,
} from './workflowScheduler.js';

const CONTRACT_JSON = new URL('../../../../services/invstbot/contracts/workflow-node-contract.json', import.meta.url);
const CONTRACT_MODULE = new URL('./workflowContract.js', import.meta.url);

test('the generated module is byte-identical to what the sync script renders from the JSON contract', () => {
  const jsonText = readFileSync(CONTRACT_JSON, 'utf8');
  assert.equal(
    normalizeNewlines(readFileSync(CONTRACT_MODULE, 'utf8')),
    normalizeNewlines(renderContractModule(jsonText)),
  );
  assert.deepEqual(CONTRACT, JSON.parse(jsonText));
});

test('the contract copy is deeply frozen', () => {
  assert.throws(() => { CONTRACT.node_types.prompt.accepts_from.push('output'); }, TypeError);
  assert.throws(() => { CONTRACT.sentinel.ops.push('regex'); }, TypeError);
});

test('graph constants derive from the contract in contract order', () => {
  assert.deepEqual([...NODE_TYPES], Object.keys(CONTRACT.node_types));
  assert.deepEqual([...PALETTE_NODE_TYPES], NODE_TYPES.filter((type) => CONTRACT.node_types[type].palette));
  assert.deepEqual([...SINGLETON_NODE_TYPES], NODE_TYPES.filter((type) => CONTRACT.node_types[type].singleton));
  assert.deepEqual([...PORT_TYPES], CONTRACT.port_types);
  assert.deepEqual([...NOTIFY_CHANNELS], CONTRACT.notify_channels);
  assert.deepEqual([...OUTPUT_FORMATS], CONTRACT.output_formats);
  for (const type of NODE_TYPES) {
    assert.deepEqual(nodePorts(type), { inputs: CONTRACT.node_types[type].ports.inputs, outputs: CONTRACT.node_types[type].ports.outputs }, type);
    for (const source of NODE_TYPES) {
      assert.equal(edgeAllowed(source, type), CONTRACT.node_types[type].accepts_from.includes(source), `${source} -> ${type}`);
    }
  }
  assert.equal(edgeAllowed('prompt', 'unknown'), false);
});

test('sentinel constants derive from the contract', () => {
  const sentinel = CONTRACT.sentinel;
  assert.deepEqual([...SENTINEL_NODE_TYPES], sentinel.types);
  assert.deepEqual([...GATE_OPS], sentinel.ops);
  assert.deepEqual([...WATCH_ACTIONS], sentinel.watch_actions);
  assert.deepEqual([...FIELD_ROLES], sentinel.field_roles);
  assert.deepEqual(FIELD_ROLE_GROUP_ORDER, Object.fromEntries(sentinel.field_roles.map((role, index) => [role, index])));
  assert.deepEqual(GATE_OPS_BY_TYPE, sentinel.ops_by_value_type);
  assert.equal(GATE_ON_MISS, sentinel.gate_on_miss);
  assert.equal(MIN_WATCH_INTERVAL_SEC, sentinel.watch.min_interval_sec);
  assert.equal(DEFAULT_WATCH_INTERVAL_SEC, sentinel.watch.default_interval_sec);
  assert.equal(DEFAULT_WATCH_COOLDOWN_SEC, sentinel.watch.default_cooldown_sec);
  assert.equal(MAX_WATCH_DAILY_LIMIT, sentinel.watch.daily_limit_max);
  assert.equal(DEFAULT_WATCH_ACTION, sentinel.watch.default_action);
});
