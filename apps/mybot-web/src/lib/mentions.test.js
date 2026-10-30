import assert from 'node:assert/strict';
import test from 'node:test';

import {
  activeMentionQuery,
  botIdFromMentionHref,
  insertMention,
  mentionSession,
  splitBotMentions,
} from './mentions.js';

const BOTS = [
  { id: 1, name: '盘前助手', enabled: true },
  { id: 2, name: '持仓提醒', enabled: true },
  { id: 3, name: '停用助手', enabled: false },
];

test('active @ query ignores emails and closed mentions', () => {
  assert.equal(activeMentionQuery('a@gmail.com', 10), null);
  assert.equal(activeMentionQuery('@Docling 解析', 9), null);
  assert.deepEqual(activeMentionQuery('@Doc', 4), { start: 0, query: 'Doc' });
  assert.deepEqual(activeMentionQuery('请 @谷歌', 5), { start: 2, query: '谷歌' });
});

test('@ lists every account bot, including the current and disabled bots, with no connector or generic entry', () => {
  const session = mentionSession({ draft: '@', cursor: 1, bots: BOTS, currentBotId: 1 });
  const tokens = session.items.map((item) => item.token);
  assert.deepEqual(tokens, BOTS.map((bot) => bot.name));
  assert.equal(session.items.every((item) => item.kind === 'bot' && !item.generic), true);
  assert.equal(session.items[0].label, '当前机器人');
  assert.equal(session.items[2].label, '已停用');
});

test('query only matches bot names', () => {
  const google = mentionSession({ draft: '@谷歌', cursor: 3, bots: BOTS, currentBotId: 1 });
  assert.equal(google, null);
  const bot = mentionSession({ draft: '@持仓', cursor: 3, bots: BOTS, currentBotId: 1 });
  assert.deepEqual(bot.items.map((item) => item.token), ['持仓提醒']);
  const none = mentionSession({ draft: '@不存在', cursor: 4, bots: BOTS, currentBotId: 1 });
  assert.equal(none, null);
});

test('all named bots remain reachable beyond the former 16 item limit', () => {
  const bots = Array.from({ length: 35 }, (_, id) => ({ id: id + 1, name: `助手${id + 1}` }));
  const result = mentionSession({ draft: '@', bots: [...bots, bots[0], null, { id: 99, name: '' }] });
  assert.equal(result.items.length, 35);
  assert.equal(result.items.at(-1).id, 35);
  assert.equal(mentionSession({ draft: '@', bots: [] }), null);
});

test('insert keeps the visible @ name', () => {
  const next = insertMention('@谷', 3, 'GoogleDrive');
  assert.equal(next.text, '@GoogleDrive ');
  assert.equal(next.cursor, next.text.length);
  const kept = insertMention('请 @Do解析', 5, 'Docling');
  assert.equal(kept.text, '请 @Docling 解析');
});

const CHIP_BOTS = [
  { id: 7, name: 'cursor/', icon: { shape: 'diamond', color: '#9CA3AF' } },
  { id: 8, name: '研究助手', icon: { shape: 'hexagon', color: '#111418' } },
  { id: 9, name: '研究', icon: { shape: 'circle', color: '#3B82F6' } },
];

test('mentions keep avatar identity and leave emails alone', () => {
  const parts = splitBotMentions('发给 @cursor/ 看，邮箱 ops@example.com', CHIP_BOTS);
  assert.equal(parts.filter((part) => part.type === 'mention').length, 1);
  assert.equal(parts[1].bot.id, 7);
  assert.equal(parts[1].bot.name, 'cursor/');
  assert.equal(parts[1].value, '@cursor/');
  assert.match(parts.map((part) => part.value).join(''), /ops@example.com/);
  assert.equal(botIdFromMentionHref('mybot:bot:7'), '7');
});

test('longer bot names win and Chinese mentions do not need a space', () => {
  const parts = splitBotMentions('@研究助手帮我看', CHIP_BOTS);
  assert.equal(parts[0].type, 'mention');
  assert.equal(parts[0].bot.id, 8);
  assert.equal(parts[1].value, '帮我看');
});
