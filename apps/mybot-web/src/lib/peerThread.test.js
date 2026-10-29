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

test('library page reply keeps the lead and the item id without embedded markdown', () => {
  const view = normalizePeerThread({
    call_id: 'exp_lib',
    status: 'succeeded',
    agent: { name: '麦复AI专家', kind: 'myfund_expert' },
    messages: [
      {
        id: 'reply',
        role: 'agent',
        kind: 'reply',
        text: '估值与资金面共振。',
        summary: '估值与资金面共振。',
        reader: {
          type: 'reader',
          kind: 'library',
          title: '贵州茅台深度分析',
          excerpt: '估值与资金面共振。',
          toc: ['结论', '估值'],
          library_item_id: 15,
          markdown: '',
        },
      },
    ],
  });
  assert.equal(view.messages[0].text, '估值与资金面共振。');
  assert.equal(view.messages[0].reader.libraryItemId, 15);
  assert.equal(view.messages[0].reader.markdown, '');
  assert.deepEqual(view.messages[0].reader.toc, ['结论', '估值']);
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

test('peer preview drops the readonly label, shrinks type, and floats the chrome', () => {
  const css = readFileSync(new URL('../styles.css', import.meta.url), 'utf8');
  assert.equal(sheet.includes('只读'), false);
  assert.equal(sheet.includes('peer-readonly'), false);
  assert.equal(css.includes('.peer-readonly'), false);
  assert.match(css, /\.peer-pane\s*\{[^}]*font-size:\s*13px/s);
  assert.match(css, /\.peer-pane\s*\{[^}]*--thread-body:\s*13px/s);
  assert.match(css, /--thread-body:\s*15px/);
  assert.match(css, /\.peer-title\s*\{[^}]*font-size:\s*14px/s);
  assert.match(css, /\.peer-close\s*\{[^}]*font-size:\s*14px/s);
  assert.match(css, /\.peer-meta\s*\{[^}]*font-size:\s*11px/s);
  assert.match(css, /\.peer-status\s*\{[^}]*font-size:\s*11px/s);
  assert.match(css, /\.peer-failed\s*\{[^}]*font-size:\s*11px/s);
  assert.match(css, /\.peer-pane \.page-card-toc li\s*\{[^}]*font-size:\s*12px/s);
  assert.match(css, /\.peer-stream\s*\{[^}]*position:\s*absolute/s);
  assert.match(css, /\.peer-stream\s*\{[^}]*inset:\s*0/s);
  assert.match(css, /\.peer-top\s*\{[^}]*position:\s*absolute/s);
  assert.match(css, /\.peer-foot\s*\{[^}]*position:\s*absolute/s);
  assert.match(css, /\.peer-foot\s*\{[^}]*pointer-events:\s*none/s);
  assert.match(css, /\.peer-close\s*\{[^}]*pointer-events:\s*auto/s);
  assert.match(css, /\.bubble\.bot \.markdown-body table\s*\{[^}]*font-size:\s*12px/s);
});

test('peer thread fills the chat column and does not render the report body', () => {
  assert.match(sheet, /className="peer-pane"/);
  assert.match(sheet, /aria-label=\{title\}/);
  assert.match(sheet, /chat\.closeThread/);
  assert.match(sheet, /aria-label=\{t\('chat\.closeThread'\)\}/);
  assert.match(sheet, /↔/);
  assert.equal(sheet.includes('role="dialog"'), false);
  assert.equal(sheet.includes('aria-modal'), false);
  assert.equal(sheet.includes('peer-shade'), false);
  assert.equal(sheet.includes('peer-sheet'), false);
  assert.match(sheet, /className="page-card"/);
  assert.match(sheet, /className="bubble bot"/);
  assert.equal(sheet.includes('peer-meta'), false);
  assert.match(sheet, /aria-label=\{peerThreadLabel\(message\)/);
  assert.match(sheet, /mybotsApi\.peerThread/);
  assert.equal(sheet.includes('reader.markdown'), false);
  assert.equal(sheet.includes('window.open'), false);
  assert.equal(sheet.includes('myfund.work'), false);
  assert.equal(sheet.includes('<textarea'), false);
  assert.equal(sheet.includes('<a '), false);
  assert.match(sheet, /onOpenReader/);
});
