// 输入框 @ 补全。连接器芯片与服务端第一批别名对齐；bot 用当前用户的其它 bot。
// token 仍是发给模型的原文；label 只是选择器里看到的名字。

import { translate } from './i18n.js';

export const PREFERRED_MENTIONS = [
  { kind: 'connector', token: 'Docling', slug: 'docling', label: 'Docling', aliases: ['docling'] },
  { kind: 'connector', token: 'Tavily', slug: 'tavily', label: 'Tavily', aliases: ['tavily'] },
  { kind: 'connector', token: 'QQ邮箱', slug: 'qqmail', labelKey: 'mention.qq', aliases: ['qqmail', 'qq邮箱', 'foxmail'] },
  { kind: 'connector', token: '网易邮箱', slug: 'netease', labelKey: 'mention.netease', aliases: ['netease', '网易邮箱', '网易', '163邮箱', '126邮箱'] },
  { kind: 'connector', token: 'Gmail', slug: 'gmailbox', label: 'Gmail', aliases: ['gmailbox', 'gmail', 'googlemail'] },
  { kind: 'connector', token: 'Outlook', slug: 'outlook', label: 'Outlook / Hotmail', aliases: ['outlook', 'hotmail', 'outlook邮箱'] },
  { kind: 'connector', token: '新浪邮箱', slug: 'sinamail', labelKey: 'mention.sina', aliases: ['sinamail', '新浪邮箱', '新浪'] },
  { kind: 'connector', token: '搜狐邮箱', slug: 'sohumail', labelKey: 'mention.sohu', aliases: ['sohumail', '搜狐邮箱', '搜狐'] },
  { kind: 'connector', token: 'Notion', slug: 'notion', label: 'Notion', aliases: ['notion'] },
  { kind: 'connector', token: 'GitHub', slug: 'github', label: 'GitHub', aliases: ['github'] },
  {
    kind: 'connector',
    token: 'GoogleDrive',
    slug: 'google',
    label: 'Google Drive',
    aliases: ['google', 'googledrive', 'gdrive', 'drive', '谷歌', '谷歌网盘', '谷歌云盘', '谷歌云端硬盘'],
  },
  {
    kind: 'connector',
    token: '钉钉文档',
    slug: 'dingdoc',
    labelKey: 'mention.dingdoc',
    aliases: ['dingdoc', '钉钉云文档'],
  },
];

const GENERIC_LABELS = ['其他bot', '其它bot', '另一个bot', 'bot', '其他机器人'];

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

function otherBots(bots, currentBotId) {
  return (Array.isArray(bots) ? bots : []).filter((bot) => {
    if (!bot || bot.enabled === false) return false;
    if (currentBotId == null || currentBotId === '') return true;
    return String(bot.id) !== String(currentBotId);
  });
}

export function mentionSession({ draft, cursor, bots, currentBotId } = {}) {
  const active = activeMentionQuery(draft, cursor ?? String(draft || '').length);
  if (!active) return null;
  const query = active.query;
  const connectors = PREFERRED_MENTIONS.filter((item) => item.kind === 'connector' && hit(query, [
    item.token,
    item.label,
    item.labelKey ? translate(item.labelKey) : '',
    item.slug,
    ...(item.aliases || []),
  ])).map((item) => ({
    kind: 'connector',
    token: item.token,
    slug: item.slug,
    label: item.labelKey ? translate(item.labelKey) : item.label,
  }));
  const peers = otherBots(bots, currentBotId);
  const items = [...connectors];
  if (peers.length && hit(query, GENERIC_LABELS)) {
    const only = peers.length === 1 ? peers[0] : null;
    items.push({
      kind: 'bot',
      token: '其他bot',
      id: only?.id,
      name: only ? String(only.name || '').trim() : '其他bot',
      icon: only?.icon || null,
      generic: !only,
      label: only ? only.name : translate('mention.peerCount', { count: peers.length }),
    });
  }
  peers.forEach((bot) => {
    const name = String(bot.name || '').trim();
    if (!name || !hit(query, [name])) return;
    items.push({
      kind: 'bot',
      token: name,
      id: bot.id,
      name,
      icon: bot.icon || null,
      label: translate('mention.send'),
    });
  });
  const visible = items.slice(0, 16);
  if (!visible.length) return null;
  return { query, start: active.start, items: visible };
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
