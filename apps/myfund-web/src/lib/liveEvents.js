import { isPlaceholderReason, reasonTextsRelated } from '../traceEvents.js';

export function keepLiveEvent(ev) {
  if (!ev) return false;
  const kind = ev.kind || ev.type;
  if (kind === 'todo_step') return true;
  if (kind === 'todo' && ev.items?.length) return true;
  return Boolean(ev.text);
}

export function pickEventFields(obj) {
  if (!obj || typeof obj !== 'object') return { text: '' };
  const kind = obj.kind === 'op' || obj.kind === 'reason' ? obj.kind : obj.kind;
  const index = Number(obj.index);
  const total = Number(obj.total);
  return {
    kind,
    text: obj.text || obj.label || obj.message || obj.name || '',
    icon: obj.icon,
    label: obj.label,
    status: obj.status,
    detail: obj.detail,
    durationMs: obj.durationMs,
    ts: obj.ts,
    items: Array.isArray(obj.items) ? obj.items : undefined,
    index: Number.isFinite(index) ? index : undefined,
    total: Number.isFinite(total) && total > 0 ? total : undefined,
  };
}

export function parseLiveEvent(raw) {
  const s = String(raw || '').trim();
  if (!s) return null;
  if (s.startsWith('{')) {
    try {
      const obj = JSON.parse(s);
      if (obj && typeof obj === 'object' && (obj.text || obj.kind)) {
        return pickEventFields(obj);
      }
    } catch {
      // 旧版纯文本
    }
  }
  return { text: s };
}

export function compactLiveEvents(list) {
  const out = [];
  for (const ev of list || []) {
    if (!ev) continue;
    const kind = ev.kind || ev.type;
    if (kind === 'proposal' || kind === 'clarification' || kind === 'ask_user' || kind === 'denied') continue;
    if (kind === 'todo_step') {
      out.push(ev);
      continue;
    }
    if (!ev.text && !(kind === 'todo' && ev.items?.length)) continue;
    const isReason = kind === 'reason' || kind === 'reflect' || kind === 'status' || !kind;
    if (isReason && isPlaceholderReason(ev.text)) continue;
    const last = out[out.length - 1];
    if (
      last
      && isReason
      && (last.kind === 'reason' || last.kind === 'reflect' || last.kind === 'status' || !last.kind)
      && reasonTextsRelated(last.text, ev.text)
    ) {
      if (String(ev.text).length >= String(last.text || '').length) out[out.length - 1] = ev;
      continue;
    }
    out.push(ev);
  }
  return out;
}

export function eventsFromStatus(status) {
  if (Array.isArray(status?.events) && status.events.length) {
    return compactLiveEvents(status.events
      .filter((e) => {
        const kind = e?.kind || e?.type;
        return kind !== 'proposal' && kind !== 'clarification' && kind !== 'ask_user' && kind !== 'denied';
      })
      .map((e) => {
        if (typeof e === 'string') return parseLiveEvent(e);
        const nested = typeof e.text === 'string' ? parseLiveEvent(e.text) : null;
        if (nested && nested.kind && nested.text !== e.text) {
          return pickEventFields({ ...e, ...nested });
        }
        return pickEventFields(e);
      }).filter(keepLiveEvent));
  }
  const tail = String(status?.log_tail || '');
  const lines = [];
  for (const line of tail.split('\n')) {
    if (line.includes('[agim_ask] event ')) {
      const rec = parseLiveEvent(line.replace(/^.*\[agim_ask\] event\s+/, '').trim());
      if (rec) lines.push(rec);
    }
  }
  return compactLiveEvents(lines);
}
