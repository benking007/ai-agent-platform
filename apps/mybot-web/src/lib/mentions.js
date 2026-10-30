// 输入框 @ 补全只列出当前账号的机器人，包含当前机器人。
// token 仍是发给模型的原文；label 只是选择器里看到的名字。

import { translate } from './i18n.js';

function normalize(value) {
  return String(value || '').trim().toLowerCase();
}

function hit(query, fields) {
  const q = normalize(query);
  if (!q) return true;
  return fields.some((field) => {
    const value = normalize(field);
    if (!value) return false;
    if (value.startsWith(q)) return true;
    return q.length >= 2 && value.includes(q);
  });
}

export function activeMentionQuery(text, cursor) {
  const source = String(text || '');
  const end = Math.max(0, Math.min(Number(cursor) || 0, source.length));
  const before = source.slice(0, end);
  const match = before.match(/(^|[\s\u3000])[@＠]([A-Za-z0-9_\u4e00-\u9fff]*)$/);
  if (!match) return null;
  const query = match[2] || '';
  return {
    start: before.length - query.length - 1,
    query,
  };
}

export function insertMention(text, cursor, token) {
  const source = String(text || '');
  const end = Math.max(0, Math.min(Number(cursor) || 0, source.length));
  const active = activeMentionQuery(source, end);
  const name = String(token || '').trim();
  if (!active || !name) return { text: source, cursor: end };
  const insert = `@${name} `;
  const next = source.slice(0, active.start) + insert + source.slice(end);
  return { text: next, cursor: active.start + insert.length };
}

export function mentionSession({ draft, cursor, bots, currentBotId } = {}) {
  const active = activeMentionQuery(draft, cursor ?? String(draft || '').length);
  if (!active) return null;
  const query = active.query;
  const items = [];
  const seen = new Set();
  (Array.isArray(bots) ? bots : []).forEach((bot) => {
    const name = String(bot?.name || '').trim();
    if (bot?.id == null || bot.id === '' || !name || seen.has(String(bot.id)) || !hit(query, [name])) return;
    seen.add(String(bot.id));
    items.push({
      kind: 'bot',
      token: name,
      id: bot.id,
      name,
      icon: bot.icon || null,
      label: bot.enabled === false ? translate('mention.disabled') : String(bot.id) === String(currentBotId) ? translate('mention.current') : translate('mention.send'),
    });
  });
  if (!items.length) return null;
  return { query, start: active.start, items };
}

/** 正文里的 @bot。邮箱保持原文；已知 bot 名字变成可点的头像名字。 */

const PUNCT = new Set('，。！？、,.!?;:；：）)】]》>"\'`'.split(''));

function boundaryBefore(text, index) {
  if (index <= 0) return true;
  const prev = text[index - 1];
  return !( /[A-Za-z0-9._%+\-@]/.test(prev) );
}

function boundaryAfter(ch) {
  if (!ch) return true;
  if (/\s/.test(ch) || PUNCT.has(ch)) return true;
  return ch >= '\u4e00' && ch <= '\u9fff';
}

export function mentionBots(bots) {
  const list = Array.isArray(bots) ? bots : [];
  return list
    .map((bot) => ({
      id: bot?.id,
      name: String(bot?.name || '').trim(),
      icon: bot?.icon ?? null,
    }))
    .filter((bot) => bot.id != null && bot.id !== '' && bot.name)
    .sort((a, b) => b.name.length - a.name.length);
}

export function splitBotMentions(text, bots) {
  const raw = String(text || '');
  const catalog = mentionBots(bots);
  if (!raw || !catalog.length || !raw.includes('@')) {
    return [{ type: 'text', value: raw }];
  }
  const hits = [];
  const occupied = [];
  for (const bot of catalog) {
    const needle = `@${bot.name}`;
    let start = 0;
    while (start < raw.length) {
      const index = raw.indexOf(needle, start);
      if (index < 0) break;
      const end = index + needle.length;
      const after = end < raw.length ? raw[end] : '';
      const overlaps = occupied.some(([left, right]) => !(end <= left || index >= right));
      if (boundaryBefore(raw, index) && boundaryAfter(after) && !overlaps) {
        occupied.push([index, end]);
        hits.push({ start: index, end, bot });
      }
      start = index + 1;
    }
  }
  if (!hits.length) return [{ type: 'text', value: raw }];
  hits.sort((a, b) => a.start - b.start);
  const parts = [];
  let cursor = 0;
  for (const hit of hits) {
    if (hit.start > cursor) {
      parts.push({ type: 'text', value: raw.slice(cursor, hit.start) });
    }
    parts.push({ type: 'mention', bot: hit.bot, value: raw.slice(hit.start, hit.end) });
    cursor = hit.end;
  }
  if (cursor < raw.length) parts.push({ type: 'text', value: raw.slice(cursor) });
  return parts;
}

export function mentionHref(botId) {
  return `mybot:bot:${botId}`;
}

export function botIdFromMentionHref(href) {
  const match = /^mybot:bot:(\d+)$/.exec(String(href || ''));
  return match ? match[1] : '';
}
