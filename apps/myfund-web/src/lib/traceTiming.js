export function formatTraceClock(ms) {
  if (ms == null || !Number.isFinite(Number(ms)) || Number(ms) <= 0) return '';
  const n = Number(ms);
  if (n < 1000) return `${Math.max(1, Math.round(n))}ms`;
  if (n < 60_000) return `${Math.round(n / 1000)}s`;
  const m = Math.floor(n / 60_000);
  const s = Math.round((n % 60_000) / 1000);
  return `${m}m${String(s).padStart(2, '0')}s`;
}

export function totalDurationMs(items) {
  const stamps = (items || [])
    .map((it) => Number(it.ts))
    .filter((n) => Number.isFinite(n) && n > 0);
  if (stamps.length >= 2) {
    const minTs = Math.min(...stamps);
    const maxEnd = items.reduce((acc, it) => {
      const t = Number(it.ts) || 0;
      const d = Number(it.durationMs) || 0;
      return Math.max(acc, t + d);
    }, minTs);
    return Math.max(0, maxEnd - minTs);
  }
  const sum = (items || []).reduce((acc, it) => acc + (Number(it.durationMs) || 0), 0);
  return sum > 0 ? sum : 0;
}
