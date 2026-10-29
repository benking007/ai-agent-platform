import { currentLanguage, translate } from './i18n.js';

const SHANGHAI = 'Asia/Shanghai';

function parseLibraryInstant(value) {
  const raw = String(value || '').trim();
  if (!raw) return null;
  let iso = raw.includes('T') ? raw : raw.replace(' ', 'T');
  if (!/(?:[zZ]|[+-]\d{2}:?\d{2})$/.test(iso)) iso += 'Z';
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return null;
  return date;
}

function shanghaiDate(value) {
  const date = parseLibraryInstant(value);
  if (!date) return '';
  return new Intl.DateTimeFormat('en-CA', {
    timeZone: SHANGHAI,
    year: 'numeric',
    month: '2-digit',
    day: '2-digit',
  }).format(date);
}

export function libraryHoverTime(createdAt, language = currentLanguage()) {
  const date = parseLibraryInstant(createdAt);
  if (!date) return '';
  if (language === 'en') {
    return new Intl.DateTimeFormat('en', {
      timeZone: SHANGHAI,
      weekday: 'short',
      month: 'short',
      day: 'numeric',
      hour: 'numeric',
      minute: '2-digit',
      hourCycle: 'h23',
    }).format(date);
  }
  const parts = new Intl.DateTimeFormat('zh-CN', {
    timeZone: SHANGHAI,
    month: 'numeric',
    day: 'numeric',
    weekday: 'short',
    hour: 'numeric',
    minute: '2-digit',
    hourCycle: 'h23',
  }).formatToParts(date);
  const bag = {};
  for (const part of parts) {
    if (part.type !== 'literal') bag[part.type] = part.value;
  }
  const minute = String(bag.minute || '0').padStart(2, '0');
  return `${Number(bag.month)}月${Number(bag.day)}日${bag.weekday} ${Number(bag.hour)}:${minute}`;
}

export function libraryDayLabel(createdAt, now = new Date()) {
  const key = shanghaiDate(createdAt);
  if (!key) return '';
  const today = shanghaiDate(now.toISOString());
  const yesterday = shanghaiDate(new Date(now.getTime() - 24 * 60 * 60 * 1000).toISOString());
  if (key === today) return translate('library.today');
  if (key === yesterday) return translate('library.yesterday');
  return key;
}

export function groupLibraryByDay(items, now = new Date()) {
  const groups = [];
  const index = new Map();
  for (const item of items || []) {
    const label = libraryDayLabel(item?.created_at, now) || translate('library.earlier');
    let group = index.get(label);
    if (!group) {
      group = { label, items: [] };
      index.set(label, group);
      groups.push(group);
    }
    group.items.push(item);
  }
  return groups;
}
