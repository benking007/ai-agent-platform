import assert from 'node:assert/strict';
import test from 'node:test';

import {
  applyLiveOverlay,
  consumeSseBuffer,
  emptyLive,
  reduceStreamEvent,
} from './liveStream.js';

test('sse buffer splits step and answer deltas', () => {
  const raw = [
    'id: 1',
    'event: step',
    'data: {"seq":1,"kind":"step","step":"plan","items":["查现价","写短答"],"text":"查现价、写短答"}',
    '',
    'event: answer_delta',
    'data: {"seq":2,"kind":"answer_delta","text":"现价 "}',
    '',
    'event: answer_delta',
    'data: {"seq":3,"kind":"answer_delta","text":"1680"}',
    '',
    '',
  ].join('\n');
  const { events, rest } = consumeSseBuffer(raw);
  assert.equal(rest, '');
  assert.equal(events.length, 3);
  assert.equal(events[0].step, 'plan');
  assert.deepEqual(events[0].items, ['查现价', '写短答']);
  assert.equal(events[2].text, '1680');
});

test('reducer grows the answer and keeps plan steps ahead of it', () => {
  let state = emptyLive(7);
  const events = [
    { seq: 1, kind: 'meta', execution: 'local' },
    { seq: 2, kind: 'step', step: 'plan', items: ['查现价', '写短答'], text: '查现价、写短答' },
    { seq: 3, kind: 'step', step: 'think', text: '先', partial: true },
    { seq: 4, kind: 'step', step: 'think', text: '看价', partial: true },
    { seq: 5, kind: 'step', step: 'tool', text: 'quote_a_realtime：600519', status: 'completed' },
    { seq: 6, kind: 'answer_delta', text: '现价 ' },
    { seq: 7, kind: 'answer_delta', text: '1680' },
    { seq: 6, kind: 'answer_delta', text: '重复' },
  ];
  events.forEach((event) => {
    state = reduceStreamEvent(state, event);
  });
  assert.equal(state.execution, 'local');
  assert.deepEqual(state.steps.map((item) => item.text), ['查现价', '写短答', '先看价', 'quote_a_realtime：600519']);
  assert.equal(state.answer, '现价 1680');
  const shown = applyLiveOverlay(
    [{ role: 'user', text: '多少钱' }, { role: 'status', text: '正在思考' }],
    state,
    [{ id: 7, status: 'running', answer: '' }],
  );
  assert.equal(shown.some((item) => item.role === 'status'), false);
  assert.equal(shown.filter((item) => item.role === 'step').length, 4);
  assert.equal(shown.at(-1).text, '现价 1680');
  assert.equal(shown.at(-1).streaming, true);
});

test('expert execution does not replace stage bubbles with a token draft', () => {
  const live = reduceStreamEvent(emptyLive(3), { seq: 1, kind: 'meta', execution: 'expert' });
  const items = [{ role: 'user', text: '写研报' }, { role: 'bot', text: '已经交给专家' }, { role: 'status', text: '正在思考' }];
  assert.equal(applyLiveOverlay(items, live, []), items);
});

test('settled run drops the live overlay so history keeps one answer', () => {
  const live = {
    ...emptyLive(4),
    execution: 'local',
    answer: '现价 1680',
    done: true,
    steps: [{ step: 'tool', text: 'quote_a_realtime', partial: false, status: 'completed' }],
  };
  const items = [{ role: 'user', text: '多少钱' }, { role: 'bot', text: '现价 1680' }];
  assert.deepEqual(
    applyLiveOverlay(items, live, [{ id: 4, status: 'succeeded', answer: '现价 1680' }]),
    items,
  );
});
