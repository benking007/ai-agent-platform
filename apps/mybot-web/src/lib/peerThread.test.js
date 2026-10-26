import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';

import { normalizePeerThread, PEER_FAILED_TEXT, peerThreadLabel } from './peerThread.js';

const LONG = '正文不应出现在气泡里。'.repeat(40);
const sheet = readFileSync(new URL('../components/PeerThread.jsx', import.meta.url), 'utf8');

test('normalizePeerThread keeps order and hides the full report behind the reader card', () => {
  const view = normalizePeerThread({
    call_id: 'exp_1',
    status: 'succeeded',
    continuable: true,
    agent: {
      name: '麦复AI专家',
      kind: 'myfund_expert',
      open_url: 'https://myfund.work/?expert_call_id=exp_1',
    },
    messages: [
      { id: 'brief', role: 'bot', kind: 'brief', text: '## 需求背景\n看茅台' },
      { id: 'progress:dispatch', role: 'bot', kind: 'progress', phase: 'dispatch', text: '已发给专家' },
      {
        id: 'reply',
        role: 'agent',
        kind: 'reply',
        text: LONG,
        summary: '导语',
        reader: {
          type: 'reader',
          title: '茅台',
          excerpt: '导语',
          markdown: `# 茅台\n\n${LONG}`,
        },
      },
      { id: 'progress:complete', role: 'bot', kind: 'progress', phase: 'complete', text: '已经完成' },
    ],
  });
  assert.equal(view.continuable, false);
  assert.equal(view.readonly, true);
  assert.deepEqual(view.messages.map((item) => item.kind), ['brief', 'progress', 'reply', 'progress']);
  assert.equal(view.messages[2].text, '');
  assert.equal(view.messages[2].reader.title, '茅台');
  assert.equal(view.messages[2].reader.markdown.includes(LONG), true);
  assert.equal(peerThreadLabel(view.messages[0]), '派发简报');
  assert.equal(peerThreadLabel(view.messages[1]), '进度');
});

test('readout is a bot bubble after the reply and is not another progress line', () => {
  const view = normalizePeerThread({
    call_id: 'exp_read',
    status: 'succeeded',
    agent: { name: '麦复AI专家', kind: 'myfund_expert' },
    messages: [
      { id: 'brief', role: 'bot', kind: 'brief', text: '简报' },
      { id: 'reply', role: 'agent', kind: 'reply', text: '估值中性，分红率维持。' },
      { id: 'readout', role: 'bot', kind: 'readout', text: '我的看法是先看分红能不能撑住这个价。' },
    ],
  });
  assert.deepEqual(view.messages.map((item) => item.kind), ['brief', 'reply', 'readout']);
  assert.equal(view.messages[2].role, 'bot');
  assert.equal(view.messages[2].text, '我的看法是先看分红能不能撑住这个价。');
  assert.equal(peerThreadLabel(view.messages[2]), '解读');
  assert.equal(view.messages[2].reader, null);
});

test('failed peer thread drops any agent reply and says 投递未完成', () => {
  const view = normalizePeerThread({
    call_id: 'exp_fail',
    status: 'failed',
    agent: { name: '研究助手', kind: 'peer_bot' },
    messages: [
      { id: 'brief', role: 'bot', kind: 'brief', text: '简报' },
      { id: 'reply', role: 'agent', kind: 'reply', text: '伪造的来自' },
      { id: 'failed', role: 'system', kind: 'failed', text: '别的文案' },
    ],
  });
  assert.deepEqual(view.messages.map((item) => item.kind), ['brief', 'failed']);
  assert.equal(view.messages[1].text, PEER_FAILED_TEXT);
  assert.equal(JSON.stringify(view.messages).includes('伪造'), false);
  assert.equal(view.agent.name, '研究助手');
  assert.equal(view.agent.kind, 'peer_bot');
  assert.equal(view.continuable, false);
});

test('failed status without a failed row still surfaces 投递未完成', () => {
  const view = normalizePeerThread({
    call_id: 'exp_bare',
    status: 'failed',
    agent: { name: '麦复AI专家' },
    messages: [{ id: 'brief', role: 'bot', kind: 'brief', text: '简报' }],
  });
  assert.equal(view.messages.at(-1).text, PEER_FAILED_TEXT);
  assert.equal(view.messages.some((item) => item.role === 'agent'), false);
});

test('peer thread fills the chat column and does not render the report body', () => {
  assert.match(sheet, /className="peer-pane"/);
  assert.match(sheet, /aria-label=\{title\}/);
  assert.match(sheet, /关闭聊天/);
  assert.match(sheet, /aria-label="关闭聊天"/);
  assert.match(sheet, /↔/);
  assert.equal(sheet.includes('role="dialog"'), false);
  assert.equal(sheet.includes('aria-modal'), false);
  assert.equal(sheet.includes('peer-shade'), false);
  assert.equal(sheet.includes('peer-sheet'), false);
  assert.match(sheet, /className="page-card"/);
  assert.match(sheet, /className="bubble bot"/);
  assert.match(sheet, /peerThreadLabel/);
  assert.match(sheet, /mybotsApi\.peerThread/);
  assert.equal(sheet.includes('reader.markdown'), false);
  assert.equal(sheet.includes('window.open'), false);
  assert.equal(sheet.includes('myfund.work'), false);
  assert.equal(sheet.includes('<textarea'), false);
  assert.equal(sheet.includes('<a '), false);
  assert.match(sheet, /onOpenReader/);
});
