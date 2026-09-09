import { describe, it } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { dictionaries } from './i18n.js';
import {
  SHARE_SUMMARY_MAX,
  buildShareUrl,
  collectMessageIds,
  copyTextToClipboard,
  groupMessagesIntoTurns,
  isShareActive,
  normalizeShareList,
  shareUrlFromCreateResult,
  summarizeTurn,
} from './shareLogic.js';

const chatStream = readFileSync(new URL('../components/ChatStream.jsx', import.meta.url), 'utf8');
const shareDialog = readFileSync(new URL('../components/ShareDialog.jsx', import.meta.url), 'utf8');
const settings = readFileSync(new URL('../pages/Settings.jsx', import.meta.url), 'utf8');
const client = readFileSync(new URL('../api/client.js', import.meta.url), 'utf8');
const styles = readFileSync(new URL('../styles/components.css', import.meta.url), 'utf8');

describe('groupMessagesIntoTurns', () => {
  it('returns an empty list for empty or invalid input', () => {
    assert.deepEqual(groupMessagesIntoTurns(), []);
    assert.deepEqual(groupMessagesIntoTurns(null), []);
    assert.deepEqual(groupMessagesIntoTurns([]), []);
    assert.deepEqual(groupMessagesIntoTurns('nope'), []);
  });

  it('treats one user message plus following assistants as a single turn', () => {
    const turns = groupMessagesIntoTurns([
      { id: 'u1', role: 'user', content: '分析 600519', created_at: '2026-09-09 10:00:00' },
      { id: 'a1', role: 'assistant', content: '第一段' },
      { id: 'a2', role: 'assistant', content: '第二段' },
    ]);
    assert.equal(turns.length, 1);
    assert.equal(turns[0].index, 1);
    assert.equal(turns[0].summary, '分析 600519');
    assert.equal(turns[0].messageCount, 3);
    assert.deepEqual(turns[0].messageIds, ['u1', 'a1', 'a2']);
    assert.equal(turns[0].createdAt, '2026-09-09 10:00:00');
  });

  it('starts a new turn on each user message', () => {
    const turns = groupMessagesIntoTurns([
      { id: 1, role: 'user', content: '第一问' },
      { id: 2, role: 'assistant', content: '答一' },
      { id: 3, role: 'user', content: '第二问' },
      { id: 4, role: 'assistant', content: '答二' },
      { id: 5, role: 'assistant', content: '补充' },
    ]);
    assert.equal(turns.length, 2);
    assert.equal(turns[0].summary, '第一问');
    assert.deepEqual(turns[0].messageIds, ['1', '2']);
    assert.equal(turns[1].index, 2);
    assert.equal(turns[1].summary, '第二问');
    assert.equal(turns[1].messageCount, 3);
    assert.deepEqual(turns[1].messageIds, ['3', '4', '5']);
  });

  it('keeps a leading assistant block as its own turn', () => {
    const turns = groupMessagesIntoTurns([
      { id: 'a0', role: 'assistant', content: '历史开场' },
      { id: 'u1', role: 'user', content: '继续' },
      { id: 'a1', role: 'assistant', content: '好的' },
    ]);
    assert.equal(turns.length, 2);
    assert.equal(turns[0].summary, '');
    assert.deepEqual(turns[0].messageIds, ['a0']);
    assert.equal(turns[1].summary, '继续');
  });
});

describe('summarizeTurn / collectMessageIds', () => {
  it('clips the user question to the first 60 characters', () => {
    const long = '测'.repeat(80);
    assert.equal(summarizeTurn(long).length, SHARE_SUMMARY_MAX);
    assert.equal(summarizeTurn('  茅台估值  '), '茅台估值');
    assert.equal(summarizeTurn(''), '');
    assert.equal(summarizeTurn(null), '');
  });

  it('collects unique message ids from selected turns only', () => {
    const turns = groupMessagesIntoTurns([
      { id: 'u1', role: 'user', content: 'A' },
      { id: 'a1', role: 'assistant', content: 'a' },
      { id: 'u2', role: 'user', content: 'B' },
      { id: 'a2', role: 'assistant', content: 'b' },
    ]);
    assert.deepEqual(collectMessageIds(turns, [2]), ['u2', 'a2']);
    assert.deepEqual(collectMessageIds(turns, [1, 2]), ['u1', 'a1', 'u2', 'a2']);
    assert.deepEqual(collectMessageIds(turns, []), []);
    assert.deepEqual(collectMessageIds(null, [1]), []);
  });
});

describe('share url and list helpers', () => {
  it('builds the public share url from token or backend path', () => {
    assert.equal(buildShareUrl('abc', 'https://myfund.example'), 'https://myfund.example/share/abc');
    assert.equal(shareUrlFromCreateResult({ token: 't1' }, 'https://app.local'), 'https://app.local/share/t1');
    assert.equal(
      shareUrlFromCreateResult({ token: 't1', url_path: '/share/t1' }, 'https://app.local'),
      'https://app.local/share/t1',
    );
    assert.equal(
      shareUrlFromCreateResult({ url_path: 'https://cdn.example/share/x' }, 'https://app.local'),
      'https://cdn.example/share/x',
    );
  });

  it('normalizes list payloads and active status', () => {
    assert.deepEqual(normalizeShareList(null), []);
    assert.equal(normalizeShareList([{ token: 'a', title: 'T', status: 'active', message_count: 2 }])[0].token, 'a');
    assert.equal(normalizeShareList({ items: [{ token: 'b', status: 'closed' }] })[0].status, 'closed');
    assert.equal(isShareActive('active'), true);
    assert.equal(isShareActive('closed'), false);
  });

  it('copies via clipboard API and falls back to execCommand', async () => {
    assert.equal(await copyTextToClipboard('hi', { clipboard: { writeText: async () => {} } }), true);
    let copied = '';
    const fakeDoc = {
      body: { appendChild() {}, },
      createElement() {
        return {
          value: '',
          setAttribute() {},
          style: {},
          select() { copied = this.value; },
          remove() {},
        };
      },
      execCommand(cmd) { return cmd === 'copy' && copied === 'fallback'; },
    };
    assert.equal(await copyTextToClipboard('fallback', { clipboard: null, document: fakeDoc }), true);
  });
});

describe('share UI wiring', () => {
  it('places compact copy/share actions between markdown and artifact cards', () => {
    assert.match(chatStream, /className="msg-share-actions"/);
    assert.match(chatStream, /<ShareDialog/);
    const renderAt = chatStream.indexOf('key={`assistant-${i}`}');
    const markdownAt = chatStream.indexOf('stripStructuredJson(m.content)', renderAt);
    const actionsAt = chatStream.indexOf('<MessageShareActions', renderAt);
    const artifactAt = chatStream.indexOf('<AnalysisArtifactCard', renderAt);
    assert.ok(renderAt > 0 && markdownAt > renderAt && actionsAt > markdownAt && artifactAt > actionsAt);
  });

  it('manages select / confirm / done in one dialog and settings close flow', () => {
    assert.match(shareDialog, /step === 'select'/);
    assert.match(shareDialog, /step === 'confirm'/);
    assert.match(shareDialog, /step === 'done'/);
    assert.match(shareDialog, /sharesApi\.create/);
    assert.match(settings, /settings.shares/);
    assert.match(settings, /<ConfirmDialog/);
    assert.match(settings, /sharesApi\.close/);
    assert.match(client, /export const sharesApi/);
    assert.match(client, /api\.post\('\/shares'/);
    assert.match(client, /\/shares\?status=/);
    assert.match(styles, /\.msg-share-actions\s*\{/);
    assert.match(styles, /\.share-dialog\s*\{/);
  });

  it('keeps chat.share.* and settings.shares.* paired in Chinese and English', () => {
    const keys = Object.keys(dictionaries.zh).filter((key) => (
      key.startsWith('chat.share.') || key.startsWith('settings.shares')
    ));
    assert.ok(keys.length >= 20);
    keys.forEach((key) => assert.equal(typeof dictionaries.en[key], 'string', key));
    assert.equal(dictionaries.zh['chat.share.confirmTitle'], '创建分享链接');
    assert.match(dictionaries.zh['chat.share.privacyHint'], /任何获得链接的人都可以查看/);
  });
});
