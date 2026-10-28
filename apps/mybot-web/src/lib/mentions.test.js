import assert from 'node:assert/strict';
import test from 'node:test';

import {
  PREFERRED_MENTIONS,
  activeMentionQuery,
  insertMention,
  mentionSession,
} from './mentions.js';

const BOTS = [
  { id: 1, name: '盘前助手', enabled: true },
  { id: 2, name: '持仓提醒', enabled: true },
  { id: 3, name: '停用助手', enabled: false },
];

test('preferred chips omit tushare and fmp', () => {
  const slugs = PREFERRED_MENTIONS.map((item) => item.slug);
  assert.deepEqual(slugs, ['docling', 'tavily', 'gmail', 'notion', 'github', 'google', 'dingdoc']);
  assert.equal(slugs.includes('tushare'), false);
  assert.equal(slugs.includes('fmp'), false);
  assert.equal(PREFERRED_MENTIONS.some((item) => item.kind !== 'connector'), false);
});

test('active @ query ignores emails and closed mentions', () => {
  assert.equal(activeMentionQuery('a@gmail.com', 10), null);
  assert.equal(activeMentionQuery('@Docling 解析', 9), null);
  assert.deepEqual(activeMentionQuery('@Doc', 4), { start: 0, query: 'Doc' });
  assert.deepEqual(activeMentionQuery('请 @谷歌', 5), { start: 2, query: '谷歌' });
});

test('@ opens connector chips and other bots', () => {
  const session = mentionSession({ draft: '@', cursor: 1, bots: BOTS, currentBotId: 1 });
  const tokens = session.items.map((item) => item.token);
  assert.equal(tokens.includes('Docling'), true);
  assert.equal(tokens.includes('GoogleDrive'), true);
  assert.equal(tokens.includes('钉钉文档'), true);
  assert.equal(tokens.includes('Tushare'), false);
  assert.equal(tokens.includes('其他bot'), true);
  assert.equal(tokens.includes('持仓提醒'), true);
  assert.equal(tokens.includes('盘前助手'), false);
  assert.equal(tokens.includes('停用助手'), false);
});

test('query filters connectors and bots', () => {
  const google = mentionSession({ draft: '@谷歌', cursor: 3, bots: BOTS, currentBotId: 1 });
  assert.deepEqual(google.items.map((item) => item.token), ['GoogleDrive']);
  const bot = mentionSession({ draft: '@持仓', cursor: 3, bots: BOTS, currentBotId: 1 });
  assert.deepEqual(bot.items.map((item) => item.token), ['持仓提醒']);
  const none = mentionSession({ draft: '@不存在', cursor: 4, bots: BOTS, currentBotId: 1 });
  assert.equal(none, null);
});

test('insert keeps the visible @ name', () => {
  const next = insertMention('@谷', 3, 'GoogleDrive');
  assert.equal(next.text, '@GoogleDrive ');
  assert.equal(next.cursor, next.text.length);
  const kept = insertMention('请 @Do解析', 5, 'Docling');
  assert.equal(kept.text, '请 @Docling 解析');
});
