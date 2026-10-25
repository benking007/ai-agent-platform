import assert from 'node:assert/strict';
import test from 'node:test';

import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';

import {
  EXPERT_CALL_ID_PARAM,
  EXPERT_DELIVERY_WORKBENCH,
  SESSION_ID_PARAM,
  buildExpertDeliveryUrl,
  parseExpertDeliveryParams,
  preserveExpertDeliveryParams,
} from './expertDeliveryLink.js';
import { normalizeSessionId } from './chatSession.js';

test('deep-link stays on the real workbench home, not a fake call-detail page', () => {
  const url = buildExpertDeliveryUrl({
    expertCallId: 'exp_abc',
    sessionId: 'mybot:12:34',
  });
  const parsed = new URL(url);
  assert.equal(`${parsed.origin}/`, EXPERT_DELIVERY_WORKBENCH);
  assert.equal(parsed.pathname, '/');
  assert.equal(parsed.searchParams.get(EXPERT_CALL_ID_PARAM), 'exp_abc');
  assert.equal(parsed.searchParams.get(SESSION_ID_PARAM), 'mybot:12:34');
  assert.equal(parsed.searchParams.get('session'), null);
});

test('mybot session_id is not a myfund chat session UUID', () => {
  assert.equal(normalizeSessionId('mybot:12:34'), null);
  assert.deepEqual(parseExpertDeliveryParams('?session_id=mybot:12:34&expert_call_id=exp_1'), {
    expertCallId: 'exp_1',
    sessionId: 'mybot:12:34',
  });
});

test('NewTask / Chat URL rewrites keep expert delivery query params', () => {
  const current = 'expert_call_id=exp_keep&session_id=mybot:1:2&q=hello';
  const next = new URLSearchParams(current);
  next.set('session', '550e8400-e29b-41d4-a716-446655440000');
  const kept = preserveExpertDeliveryParams(current, next);
  assert.equal(kept.get('expert_call_id'), 'exp_keep');
  assert.equal(kept.get('session_id'), 'mybot:1:2');
  assert.equal(kept.get('session'), '550e8400-e29b-41d4-a716-446655440000');
});

test('NewTask and Chat copy existing searchParams so the convention survives', () => {
  const newTask = readFileSync(fileURLToPath(new URL('../pages/NewTask.jsx', import.meta.url)), 'utf8');
  const chat = readFileSync(fileURLToPath(new URL('../pages/Chat.jsx', import.meta.url)), 'utf8');
  assert.match(newTask, /new URLSearchParams\(searchParams\)/);
  assert.match(chat, /new URLSearchParams\(searchParams\)/);
  assert.equal(newTask.includes('/expert-call/'), false);
  assert.equal(chat.includes('/expert-call/'), false);
});
