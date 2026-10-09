import test from 'node:test';
import assert from 'node:assert/strict';
import { INDICATOR_FIELDS, METAL_INDICATOR_FIELDS, indicatorOps, displayDataValid } from './workflowSimpleChain.js';
import { createNode, serializeGraph, deserializeGraph } from './workflowGraph.js';

const fields = [...INDICATOR_FIELDS, ...METAL_INDICATOR_FIELDS];
test('Windows catalogs cover the complete 64-indicator macOS baseline', () => {
  assert.equal(fields.length, 64);
  assert.equal(new Set(fields.map(field => field.path)).size, 64);
});
for (const field of fields) {
  for (const op of indicatorOps(field)) {
    const values = field.type === 'number' ? [-1.25, 0, 123.75] : field.options?.map(option => option.value) || [String(field.example || 'sample')];
    for (const value of values) {
      test(`Windows indicator ${field.path} · ${op} · ${value}`, () => {
        const data = { field: field.path, op, value, ...(['between', 'not_between'].includes(op) ? { value2: 200.5 } : {}) };
        assert.equal(displayDataValid('indicator', data), true);
        const node = { ...createNode('indicator'), data };
        assert.deepEqual(deserializeGraph(serializeGraph({ nodes: [node], edges: [] })).nodes[0].data, data);
      });
    }
  }
  test(`Windows indicator ${field.path} rejects invalid values`, () => {
    const invalid = field.type === 'number' ? ['', 'abc', NaN, Infinity, '1,000', true] : [...(field.options ? ['not-an-option'] : []), '', 1];
    for (const value of invalid) assert.equal(displayDataValid('indicator', { field: field.path, op: 'eq', value }), false);
  });
}
