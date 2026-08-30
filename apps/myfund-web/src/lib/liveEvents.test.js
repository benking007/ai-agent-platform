import { describe, it } from 'node:test';
import assert from 'assert/strict';
import { eventsFromStatus, pickEventFields } from './liveEvents.js';
import { eventKind } from '../traceEvents.js';

describe('todo_step event mapping', () => {
  it('keeps index/total on pickEventFields', () => {
    const rec = pickEventFields({ kind: 'todo_step', index: 2, total: 5, text: '2/5' });
    assert.equal(rec.kind, 'todo_step');
    assert.equal(rec.index, 2);
    assert.equal(rec.total, 5);
  });

  it('maps kind via eventKind without treating as reason', () => {
    assert.equal(eventKind({ kind: 'todo_step', index: 1, total: 3 }), 'todo_step');
    assert.equal(eventKind({ kind: 'todo', items: ['a', 'b'] }), 'todo');
  });

  it('eventsFromStatus keeps todo + todo_step even without long text', () => {
    const evs = eventsFromStatus({
      events: [
        { kind: 'todo', items: ['查现价', '写结论'], text: '' },
        { kind: 'todo_step', index: 1, total: 2 },
        { kind: 'tool', text: '行情 00700', label: 'quote' },
      ],
    });
    const kinds = evs.map((e) => e.kind);
    assert.ok(kinds.includes('todo'));
    assert.ok(kinds.includes('todo_step'));
    const step = evs.find((e) => e.kind === 'todo_step');
    assert.equal(step.index, 1);
    assert.equal(step.total, 2);
  });
});
