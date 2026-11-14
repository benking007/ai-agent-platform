import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';
import {
  approvalText,
  normalizePolicy,
  normalizeToolApproval,
  policyPayload,
  setToolRule,
  toolApprovalOpen,
  toolApprovalsFromRun,
  toolRule,
  withToolApproval,
} from './approvals.js';
import { itemsForRun } from './thread.js';

const card = {
  type: 'tool_approval',
  approval_id: 5,
  run_id: 9,
  tool: 'send_email',
  title: '发送邮件',
  category: 'account_write',
  origin: 'webhook',
  external_trigger: true,
  status: 'pending',
  fields: [{ label: 'to', value: 'a@example.com' }, { value: 'no label' }],
};

test('tool approval cards are normalized and deduped', () => {
  const cards = toolApprovalsFromRun({ tool_approvals: [card, { ...card }, { type: 'other' }, { ...card, approval_id: 'x' }] });
  assert.equal(cards.length, 1);
  assert.equal(cards[0].external_trigger, true);
  assert.deepEqual(cards[0].fields, [{ label: 'to', value: 'a@example.com' }]);
  assert.ok(toolApprovalOpen(cards[0]));
  assert.equal(normalizeToolApproval({ ...card, status: 'weird' }).status, 'pending');
  assert.equal(toolApprovalOpen(normalizeToolApproval({ ...card, status: 'executed' })), false);
});

test('decision replaces one card on the run', () => {
  const run = { id: 9, tool_approvals: [card, { ...card, approval_id: 6 }] };
  const next = withToolApproval(run, { ...card, status: 'rejected' });
  assert.deepEqual(next.tool_approvals.map((item) => item.status), ['rejected', 'pending']);
  assert.equal(run.tool_approvals[0].status, 'pending');
});

test('policy rules: block wins and payload is clean', () => {
  const policy = normalizePolicy({ mode: 'bad', allow: ['a', 'b', 'b'], block: ['b'], external_strict: null });
  assert.deepEqual(policy, { mode: 'auto', allow: ['a'], block: ['b'], external_strict: true });
  assert.equal(toolRule(policy, 'a'), 'allow');
  assert.equal(toolRule(policy, 'b'), 'block');
  assert.equal(toolRule(policy, 'c'), 'default');
  const moved = setToolRule(policy, 'a', 'block');
  assert.deepEqual(policyPayload(moved), { mode: 'auto', allow: [], block: ['b', 'a'], external_strict: true });
  assert.deepEqual(setToolRule(moved, 'a', 'default').block, ['b']);
});

test('chat rows carry tool approval cards for waiting and resumed runs', () => {
  const waiting = itemsForRun({ id: 9, status: 'waiting_user', user_message: '发周报', answer: '等你审批', tool_approvals: [card] });
  assert.equal(waiting.find((item) => item.toolApprovals)?.toolApprovals[0].approval_id, 5);
  const running = itemsForRun({ id: 9, status: 'running', user_message: '发周报', tool_approvals: [{ ...card, status: 'executed' }] });
  assert.equal(running.find((item) => item.toolApprovals)?.toolApprovals[0].status, 'executed');
});

test('strings exist in both languages and Chat renders the card', () => {
  assert.equal(approvalText('en', 'approve'), 'Approve');
  assert.equal(approvalText('zh', 'approve'), '批准执行');
  const chat = readFileSync(new URL('../pages/Chat.jsx', import.meta.url), 'utf8');
  assert.match(chat, /<ToolApprovalCard/);
  assert.match(chat, /approveToolApproval/);
  assert.match(chat, /rejectToolApproval/);
});
