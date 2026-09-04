import { describe, it } from 'node:test';
import assert from 'assert/strict';
import { eventsFromStatus, mergeLiveEvents, pickEventFields } from './liveEvents.js';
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

describe('child_complete event mapping', () => {
  it('preserves every result-card field through polling normalization', () => {
    const raw = {
      kind: 'child_complete',
      schema_version: 1,
      card_type: 'research_child_result',
      child_label: '资金变化',
      objective_summary: '核验近一月资金流',
      key_findings: ['净流入 12 亿元', '统计截至 2026-09-03'],
      confidence: 'high',
      status: 'success',
      duration_ms: 1234,
      tool_calls: ['moneyflow'],
      token_usage: { input_tokens: 20, output_tokens: 8, cached_input_tokens: 4 },
      evidence_note: '已使用 1 个工具',
      data_status: { state: 'available', message: '已取得可核验数据', reason_codes: [] },
    };
    const [card] = eventsFromStatus({ events: [raw] });
    assert.equal(card.kind, 'child_complete');
    assert.equal(card.card_type, raw.card_type);
    assert.equal(card.child_label, raw.child_label);
    assert.deepEqual(card.key_findings, raw.key_findings);
    assert.deepEqual(card.tool_calls, raw.tool_calls);
    assert.deepEqual(card.token_usage, raw.token_usage);
    assert.equal(card.duration_ms, raw.duration_ms);
    assert.equal(card.evidence_note, raw.evidence_note);
    assert.deepEqual(card.data_status, raw.data_status);
  });
});

describe('mergeLiveEvents', () => {
  const todo = {
    seq: 1,
    kind: 'todo',
    text: '计划',
    items: ['查现价', '写结论'],
  };

  it('keeps old events and sticky todo when a later snapshot omits them', () => {
    const longText = '数'.repeat(9_000);
    const previous = [todo, { seq: 2, kind: 'tool', text: longText }];
    const merged = mergeLiveEvents(previous, [{ seq: 3, kind: 'tool', text: '新事件' }]);
    assert.equal(merged.length, 3);
    assert.deepEqual(merged[0].items, todo.items);
    assert.equal(merged[2].seq, 3);
  });

  it('deduplicates by seq and restores a missing plan from terminal full events', () => {
    const previous = [{ seq: 3, kind: 'tool', text: '结果' }];
    const terminal = [
      todo,
      { seq: 2, kind: 'todo_step', index: 1, total: 2 },
      { seq: 3, kind: 'tool', text: '结果' },
    ];
    const merged = mergeLiveEvents(previous, terminal);
    assert.deepEqual(merged.map((ev) => ev.seq), [1, 2, 3]);
    assert.equal(merged.filter((ev) => ev.seq === 3).length, 1);
    assert.deepEqual(merged.find((ev) => ev.kind === 'todo').items, todo.items);
  });

  it('replaces sticky plan on a new todo and removes it on todo_clear', () => {
    const progress = [todo, { seq: 2, kind: 'todo_step', index: 1, total: 2 }];
    const next = mergeLiveEvents(progress, [
      { seq: 3, kind: 'todo', text: '新计划', items: ['重新分析'] },
    ]);
    assert.deepEqual(next.filter((ev) => ev.kind === 'todo')[0].items, ['重新分析']);
    assert.equal(next.some((ev) => ev.kind === 'todo_step'), false);

    const cleared = mergeLiveEvents(next, [{ seq: 4, kind: 'todo_clear' }]);
    assert.equal(cleared.some((ev) => ev.kind === 'todo'), false);
    assert.equal(cleared.some((ev) => ev.kind === 'todo_step'), false);
  });
});
