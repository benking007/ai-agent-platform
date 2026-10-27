const NO_TIMEZONE_SECONDS_RE = /^\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}:\d{2}(?:\.\d+)?$/;
const BEIJING_TIME_ZONE = 'Asia/Shanghai';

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

function parseBeijingTime(value) {
  if (value == null || value === '') return null;
  if (value instanceof Date) {
    const timestamp = value.getTime();
    return Number.isNaN(timestamp) ? null : new Date(timestamp);
  }
  if (typeof value === 'string') {
    const raw = value.trim();
    if (!raw) return null;
    const normalized = NO_TIMEZONE_SECONDS_RE.test(raw)
      ? `${raw.replace(' ', 'T')}+08:00`
      : raw;
    const date = new Date(normalized);
    return Number.isNaN(date.getTime()) ? null : date;
  }
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? null : date;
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

export function formatUserTime(value, opts = {}) {
  const date = parseBeijingTime(value);
  if (!date) return '';
  const { timezone, language = 'zh', style = 'medium' } = opts ?? {};
  const locale = localeFor(language);
  if (style === 'compact') return formatCompact(date, locale, timezone);
  return createFormatter(locale, {
    dateStyle: 'medium',
    timeStyle: 'short',
  }, timezone).format(date);
}

export function resolveUserTimezone() {
  return BEIJING_TIME_ZONE;
}
