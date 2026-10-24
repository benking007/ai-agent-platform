import assert from 'node:assert/strict';
import test from 'node:test';

import { applyPendingChoice, threadItems } from './thread.js';

test('a running turn is only the user line and 正在思考', () => {
  const items = threadItems([
    {
      id: 7,
      status: 'running',
      user_message: '今天有公告吗',
      answer: '',
      events: [{ kind: 'tool', name: 'quote' }],
      tool_calls: ['quote'],
      steps: ['拉行情', '读公告'],
    },
  ]);
  assert.deepEqual(items, [
    { role: 'user', text: '今天有公告吗' },
    { role: 'status', text: '正在思考' },
  ]);
  const packed = JSON.stringify(items);
  assert.equal(packed.includes('tool'), false);
  assert.equal(packed.includes('quote'), false);
  assert.equal(packed.includes('步骤'), false);
  assert.equal(packed.includes('拉行情'), false);
});

test('a finished turn is a normal bot bubble', () => {
  const items = threadItems([
    {
      status: 'succeeded',
      user_message: '今天有公告吗',
      answer: '盘前没有新公告。',
      events: [{ kind: 'tool' }],
    },
  ]);
  assert.deepEqual(items, [
    { role: 'user', text: '今天有公告吗' },
    { role: 'bot', text: '盘前没有新公告。', ask: null },
  ]);
});

test('ask_user json leaves the bubble and stays on the unanswered turn', () => {
  const answer = [
    '**结论**：先确认方向。',
    '',
    '- 标的：600570',
    '',
    '{"ask_user":{"question":"往哪个方向提醒？","choices":["跌破","涨到 20 元"],"allow_custom":true}}',
  ].join('\n');
  const pending = threadItems([
    { status: 'succeeded', user_message: '到了 20 块提醒我', answer },
  ]);
  assert.equal(pending[1].text.includes('ask_user'), false);
  assert.equal(pending[1].text.includes('**结论**'), true);
  assert.equal(pending[1].askAnswered, false);
  assert.deepEqual(pending[1].ask, {
    question: '往哪个方向提醒？',
    choices: ['跌破', '涨到 20 元'],
  });

  const answered = threadItems([
    { status: 'succeeded', user_message: '到了 20 块提醒我', answer },
    { status: 'running', user_message: '涨到 20 元', answer: '' },
  ]);
  assert.equal(answered[1].askAnswered, true);
  assert.equal(answered[1].askChoice, '涨到 20 元');
  assert.equal(answered[2].role, 'user');
  assert.equal(answered[3].role, 'status');
});

test('applyPendingChoice marks the open ask with the chosen reply', () => {
  const pending = threadItems([
    {
      status: 'succeeded',
      user_message: '到了 20 块提醒我',
      answer: '{"ask_user":{"question":"往哪个方向提醒？","choices":["跌破","涨到 20 元"]}}',
    },
  ]);
  assert.equal(pending[1].askAnswered, false);
  const next = applyPendingChoice(pending, '跌破');
  assert.equal(next[1].askAnswered, true);
  assert.equal(next[1].askChoice, '跌破');
  assert.equal(pending[1].askAnswered, false);
});
