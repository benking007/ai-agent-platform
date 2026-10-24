import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';

const chat = readFileSync(new URL('../pages/Chat.jsx', import.meta.url), 'utf8');
const thread = readFileSync(new URL('./thread.js', import.meta.url), 'utf8');

test('the chat thread renders status text, not tool or step detail', () => {
  assert.match(chat, /threadItems/);
  assert.match(thread, /正在处理/);
  assert.equal(chat.includes('tool_calls'), false);
  assert.equal(chat.includes('events'), false);
  assert.equal(chat.includes('步骤'), false);
  assert.match(chat, /item\.role === 'status'/);
});
