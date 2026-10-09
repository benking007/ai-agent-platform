import {
  childResearchSlotKey,
  isResearchChildKind,
  isPlaceholderReason,
  mergeChildResearchRecord,
  reasonTextsRelated,
} from '../traceEvents.js';
import { isSpecialistEvent, subagentEventKey } from './subagentLive.js';

export function keepLiveEvent(ev) {
  if (!ev) return false;
  const kind = ev.kind || ev.type;
  if (kind === 'answer_delta' || kind === 'answer_reset' || kind === 'answer_draft_progress') return true;
  if (kind === 'todo_clear') return true;
  if (kind === 'todo_step') return true;
  if (kind === 'todo' && ev.items?.length) return true;
  if (isResearchChildKind(kind) && (ev.card_type === 'research_child_result' || !ev.card_type)) return true;
  if (isSpecialistEvent(ev)) return true;
  return Boolean(ev.text);
}

export function pickEventFields(obj) {
  if (!obj || typeof obj !== 'object') return { text: '' };
  const meta = obj.metadata && typeof obj.metadata === 'object' ? obj.metadata : {};
  obj = { ...meta, ...obj };
  const kind = obj.kind === 'op' || obj.kind === 'reason' ? obj.kind : obj.kind;
  const index = Number(obj.index);
  const total = Number(obj.total);
  const seq = Number(obj.seq);
  return {
    id: obj.id ?? obj.event_id,
    seq: Number.isFinite(seq) && seq > 0 ? seq : undefined,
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
    schema_version: obj.schema_version,
    card_type: obj.card_type,
    card_key: obj.card_key,
    start_ts: obj.start_ts,
    child_label: obj.child_label,
    objective_summary: obj.objective_summary,
    key_findings: Array.isArray(obj.key_findings) ? obj.key_findings : undefined,
    confidence: obj.confidence,
    duration_ms: obj.duration_ms,
    tool_calls: Array.isArray(obj.tool_calls) ? obj.tool_calls : undefined,
    token_usage: obj.token_usage && typeof obj.token_usage === 'object'
      ? { ...obj.token_usage }
      : undefined,
    evidence_note: obj.evidence_note,
    data_status: obj.data_status && typeof obj.data_status === 'object'
      ? { ...obj.data_status }
      : undefined,
    subagent: obj.subagent,
    display_name: obj.display_name,
    description: obj.description,
    summary: obj.summary,
    trace_id: obj.trace_id,
    span_trace_id: obj.span_trace_id,
    parent_trace_id: obj.parent_trace_id,
    run_id: obj.run_id,
    dispatch_id: obj.dispatch_id,
    stream_id: obj.stream_id,
    generation: obj.generation,
    source: obj.source,
    reason: obj.reason,
    phase: obj.phase,
    chars: obj.chars,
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
    if (kind === 'todo_clear') {
      out.push(ev);
      continue;
    }
    if (!ev.text && kind !== 'answer_reset' && kind !== 'answer_draft_progress' && !(kind === 'todo' && ev.items?.length) && !isResearchChildKind(kind)) continue;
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

function eventKindOf(ev) {
  return ev?.kind || ev?.type || '';
}

function explicitEventKey(ev) {
  if (ev?.id != null && String(ev.id)) return `id:${String(ev.id)}`;
  const seq = Number(ev?.seq);
  return Number.isFinite(seq) && seq > 0 ? `seq:${seq}` : '';
}

function fallbackEventKey(ev) {
  return JSON.stringify([
    eventKindOf(ev),
    ev?.text || '',
    ev?.label || '',
    ev?.detail || '',
    ev?.index ?? null,
    ev?.total ?? null,
    Array.isArray(ev?.items) ? ev.items : null,
    ev?.card_type || '',
    ev?.card_key || '',
    ev?.child_label || '',
    ev?.objective_summary || '',
  ]);
}

function sameEvent(left, right) {
  const leftKey = explicitEventKey(left);
  const rightKey = explicitEventKey(right);
  if (leftKey || rightKey) return Boolean(leftKey && leftKey === rightKey);
  return fallbackEventKey(left) === fallbackEventKey(right);
}

function insertInSequence(events, ev) {
  const seq = Number(ev?.seq);
  if (!Number.isFinite(seq) || seq <= 0) return [...events, ev];
  const at = events.findIndex((current) => {
    const currentSeq = Number(current?.seq);
    return Number.isFinite(currentSeq) && currentSeq > seq;
  });
  if (at < 0) return [...events, ev];
  return [...events.slice(0, at), ev, ...events.slice(at)];
}

/**
 * 合并轮询快照：有 id/seq 时稳定去重并按序插入，旧事件不会因服务端窗口变化消失。
 * todo 在新 todo 替换或 todo_clear 到达前保持粘性。
 */
export function mergeLiveEvents(previous = [], incoming = []) {
  let merged = Array.isArray(previous) ? previous.filter(Boolean) : [];
  for (const ev of Array.isArray(incoming) ? incoming : []) {
    if (!ev) continue;
    const kind = eventKindOf(ev);
    if (kind === 'todo_clear') {
      merged = merged.filter((item) => !['todo', 'todo_step', 'todo_clear'].includes(eventKindOf(item)));
      merged = insertInSequence(merged, ev);
      continue;
    }
    if (kind === 'todo') {
      const clear = [...merged].reverse().find((item) => eventKindOf(item) === 'todo_clear');
      const clearSeq = Number(clear?.seq);
      const todoSeq = Number(ev?.seq);
      if (Number.isFinite(clearSeq) && (!Number.isFinite(todoSeq) || todoSeq <= clearSeq)) continue;

      const samePlan = merged.findIndex((item) => eventKindOf(item) === 'todo' && sameEvent(item, ev));
      if (samePlan < 0 && merged.some((item) => eventKindOf(item) === 'todo')) {
        merged = merged.filter((item) => !['todo', 'todo_step', 'todo_clear'].includes(eventKindOf(item)));
      }
    }

    const slotKey = childResearchSlotKey(ev);
    if (slotKey) {
      const slotIndex = merged.findIndex((item) => childResearchSlotKey(item) === slotKey);
      if (slotIndex >= 0) {
        merged = merged.map((item, index) => (
          index === slotIndex ? mergeChildResearchRecord(item, ev) : item
        ));
        continue;
      }
    }

    const specialistKey = subagentEventKey(ev);
    if (specialistKey && isSpecialistEvent(ev)) {
      const specialistIndex = merged.findIndex((item) => (
        isSpecialistEvent(item) && subagentEventKey(item) === specialistKey
      ));
      if (specialistIndex >= 0) {
        merged = merged.map((item, index) => (
          index === specialistIndex ? { ...item, ...ev } : item
        ));
        continue;
      }
    }

    const existing = merged.findIndex((item) => sameEvent(item, ev));
    if (existing >= 0) {
      merged = merged.map((item, index) => (index === existing ? { ...item, ...ev } : item));
    } else {
      merged = insertInSequence(merged, ev);
    }
  }
  return merged;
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
