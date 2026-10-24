import assert from 'node:assert/strict';
import test from 'node:test';

import { threadItems } from './thread.js';

test('a running turn is only the user line and 正在处理', () => {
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
    { role: 'status', text: '正在处理' },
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
    { role: 'bot', text: '盘前没有新公告。' },
  ]);
});
