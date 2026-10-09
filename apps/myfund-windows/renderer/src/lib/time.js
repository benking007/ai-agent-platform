const NO_TIMEZONE_SECONDS_RE = /^\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}:\d{2}(?:\.\d+)?$/;
const BEIJING_TIME_ZONE = 'Asia/Shanghai';

export const AUTO_TIMEZONE = '__auto__';
export const CUSTOM_TIMEZONE = '__custom__';
export const COMMON_TIMEZONES = [
  'Asia/Shanghai',
  'UTC',
  'America/New_York',
  'Europe/London',
  'Asia/Tokyo',
  'Australia/Sydney',
];

export function timezoneFromUser(user) {
  const value = user?.preferences?.timezone;
  return typeof value === 'string' && value.trim() ? value : '';
}

export function timezoneChoiceFor(value) {
  if (typeof value !== 'string' || !value.trim()) return AUTO_TIMEZONE;
  return COMMON_TIMEZONES.includes(value) ? value : CUSTOM_TIMEZONE;
}

function localeFor(language) {
  return language === 'en' ? 'en-US' : 'zh-CN';
}

function createFormatter(locale, options, timezone) {
  const timeZone = timezone || BEIJING_TIME_ZONE;
  try {
    return new Intl.DateTimeFormat(locale, { ...options, timeZone });
  } catch {
    return new Intl.DateTimeFormat(locale, { ...options, timeZone: BEIJING_TIME_ZONE });
  }
}

function partsMap(date, locale, options, timezone) {
  const formatter = createFormatter(locale, options, timezone);
  return Object.fromEntries(formatter.formatToParts(date).map((part) => [part.type, part.value]));
}

export function parseBeijingTime(value) {
  if (value == null || value === '') return null;

  if (value instanceof Date) {
    const timestamp = value.getTime();
    return Number.isNaN(timestamp) ? null : new Date(timestamp);
  }

  let date;
  if (typeof value === 'string') {
    const raw = value.trim();
    if (!raw) return null;
    const normalized = NO_TIMEZONE_SECONDS_RE.test(raw)
      ? `${raw.replace(' ', 'T')}+08:00`
      : raw;
    date = new Date(normalized);
  } else {
    date = new Date(value);
  }

  return Number.isNaN(date.getTime()) ? null : date;
}

function formatMedium(date, locale, timezone) {
  return createFormatter(locale, {
    dateStyle: 'medium',
    timeStyle: 'short',
  }, timezone).format(date);
}

function formatCompact(date, locale, timezone) {
  return createFormatter(locale, {
    year: 'numeric',
    month: '2-digit',
    day: '2-digit',
    hour: '2-digit',
    minute: '2-digit',
  }, timezone).format(date);
}

function timeZoneOffsetLabel(date, timezone) {
  const map = partsMap(date, 'en-US', {
    hour: '2-digit',
    minute: '2-digit',
    hourCycle: 'h23',
    timeZoneName: 'shortOffset',
  }, timezone);
  const value = map.timeZoneName || '';
  if (!value || value === 'GMT') return 'UTC';
  return value.replace(/^GMT/, 'UTC');
}

function formatFull(date, locale, language, timezone) {
  const map = partsMap(date, locale, {
    year: 'numeric',
    month: 'numeric',
    day: 'numeric',
    hour: '2-digit',
    minute: '2-digit',
    hour12: false,
  }, timezone);
  const offset = timeZoneOffsetLabel(date, timezone);
  return language === 'en'
    ? `${map.month}/${map.day}/${map.year} ${map.hour}:${map.minute} ${offset}`
    : `${map.year}年${Number(map.month)}月${Number(map.day)}日 ${map.hour}:${map.minute} ${offset}`;
}

function formatRuntime(date, timezone) {
  const map = partsMap(date, 'en-US', {
    month: '2-digit',
    day: '2-digit',
    hour: '2-digit',
    minute: '2-digit',
    hourCycle: 'h23',
  }, timezone);
  const pad = (value) => String(value).padStart(2, '0');
  return `${pad(map.month)}-${pad(map.day)} ${pad(map.hour)}:${pad(map.minute)}`;
}

export function formatUserTime(value, opts = {}) {
  const date = parseBeijingTime(value);
  if (!date) return '';

  const { timezone, language = 'zh', style = 'medium' } = opts ?? {};
  const locale = localeFor(language);

  if (style === 'compact') return formatCompact(date, locale, timezone);
  if (style === 'full') return formatFull(date, locale, language, timezone);
  if (style === 'runtime') return formatRuntime(date, timezone);
  return formatMedium(date, locale, timezone);
}

export function formatBeijingTime(value, opts = {}) {
  return formatUserTime(value, { ...(opts ?? {}), timezone: BEIJING_TIME_ZONE });
}

export function resolveUserTimezone(user) {
  const timezone = user?.preferences?.timezone;
  if (typeof timezone !== 'string' || !timezone.trim()) return BEIJING_TIME_ZONE;
  try {
    new Intl.DateTimeFormat('en-US', { timeZone: timezone });
    return timezone;
  } catch {
    return BEIJING_TIME_ZONE;
  }
}
