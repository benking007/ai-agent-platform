export type Quote = {
  id?: number;
  symbol: string;
  price?: number | null;
  change_pct?: number | null;
  as_of?: string | null;
  updated_at?: string | null;
};

const BEIJING_TIMEZONE = 'Asia/Shanghai';
const GLOBAL_METAL_CODES = new Set(['XAUUSD', 'XAGUSD', 'GC', 'HF_XAU', 'HF_XAG', 'HF_GC']);

export function marketTimezone(
  market?: string | null,
  type?: string | null,
  symbol?: string | null,
): string {
  const sym = String(symbol || '').trim().toUpperCase();
  if (GLOBAL_METAL_CODES.has(sym)) return 'America/New_York';
  const mkt = String(market || '').trim().toUpperCase();
  if (mkt === 'US' || mkt === 'USA' || mkt === 'GLOBAL' || mkt === 'FX') return 'America/New_York';
  if (mkt === 'HK' || mkt === 'HKG' || mkt === 'HKEX') return 'Asia/Hong_Kong';
  const kind = String(type || '').trim().toLowerCase();
  if (kind === 'us') return 'America/New_York';
  if (kind === 'hk') return 'Asia/Hong_Kong';
  return BEIJING_TIMEZONE;
}

function parseTimestampMs(value: string): number {
  const text = value.trim();
  if (!text || /^\d{8}$/.test(text) || /^\d{4}-\d{2}-\d{2}$/.test(text)) return NaN;
  if (/^\d{14}$/.test(text)) {
    return Date.parse(
      `${text.slice(0, 4)}-${text.slice(4, 6)}-${text.slice(6, 8)}T${text.slice(8, 10)}:${text.slice(10, 12)}:${text.slice(12, 14)}+08:00`,
    );
  }
  if (!/^\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}/.test(text)) return NaN;
  let normalized = text.includes('T') ? text : text.replace(' ', 'T');
  if (/[zZ]$/.test(normalized)) {
    normalized = `${normalized.slice(0, -1)}Z`;
  } else if (/[+-]\d{4}$/.test(normalized)) {
    normalized = `${normalized.slice(0, -2)}:${normalized.slice(-2)}`;
  } else if (!/[+-]\d{2}:\d{2}$/.test(normalized)) {
    normalized = `${normalized}+08:00`;
  }
  return Date.parse(normalized);
}

/** 统一换算为北京时间（UTC+8）展示，不裸显 .000000Z 或截掉 Z 少 8 小时。 */
export function formatQuoteTime(
  value: string | null | undefined,
  options: { compact?: boolean; market?: string | null } = {},
): string {
  if (!value) return '--';
  const text = String(value).trim();
  if (!text) return '--';
  if (/^\d{8}$/.test(text)) return `${text.slice(0, 4)}-${text.slice(4, 6)}-${text.slice(6, 8)}`;
  if (/^\d{4}-\d{2}-\d{2}$/.test(text)) return text;
  const ms = parseTimestampMs(text);
  if (!Number.isFinite(ms)) return text;
  const parts: Record<string, string> = {};
  for (const part of new Intl.DateTimeFormat('en-CA', {
    timeZone: BEIJING_TIMEZONE,
    year: 'numeric',
    month: '2-digit',
    day: '2-digit',
    hour: '2-digit',
    minute: '2-digit',
    second: '2-digit',
    hourCycle: 'h23',
  }).formatToParts(new Date(ms))) {
    if (part.type !== 'literal') parts[part.type] = part.value;
  }
  if (options.compact) {
    return `${parts.month}-${parts.day} ${parts.hour}:${parts.minute}`;
  }
  const full = `${parts.year}-${parts.month}-${parts.day} ${parts.hour}:${parts.minute}:${parts.second}`;
  const mkt = String(options.market || '').trim().toUpperCase();
  if (mkt === 'US' || mkt === 'GLOBAL' || mkt === 'FX') {
    return `${full} 北京时间`;
  }
  return full;
}

export function formatPrice(value: number | null | undefined): string {
  if (value === null || value === undefined || !Number.isFinite(Number(value))) return '--';
  const num = Number(value);
  return num >= 1000 ? num.toFixed(2) : num.toFixed(num >= 1 ? 2 : 4);
}

export function formatChange(value: number | null | undefined): string {
  if (value === null || value === undefined || !Number.isFinite(Number(value))) return '--';
  const num = Number(value);
  return `${num > 0 ? '+' : ''}${num.toFixed(2)}%`;
}

export function changeTone(value: number | null | undefined): 'up' | 'down' | 'flat' {
  const num = Number(value);
  if (!Number.isFinite(num) || num === 0) return 'flat';
  return num > 0 ? 'up' : 'down';
}

const SCHEDULE_WORDS: Record<string, string> = { daily: '每天', weekly: '每周', interval: '每隔', cron: '定时', once: '一次' };

export function scheduleLabel(type: string, value: string): string {
  const word = SCHEDULE_WORDS[type] || type || '定时';
  return value ? `${word} ${value}` : word;
}

export function marketLabel(item: { type?: string; market?: string | null }): string {
  if (item.type === 'us') return 'US';
  if (item.type === 'hk') return 'HK';
  if (item.type === 'fund') return '基金';
  return item.market || 'CN';
}
