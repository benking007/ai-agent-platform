export type Quote = { id?: number; symbol: string; price?: number | null; change_pct?: number | null; updated_at?: string };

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
