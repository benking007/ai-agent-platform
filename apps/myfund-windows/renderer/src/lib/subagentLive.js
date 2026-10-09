const SPECIALIST_KINDS = new Set(['subagent_queued', 'subagent_started', 'subagent_terminal']);
const TERMINAL = new Set(['completed', 'failed']);

export function isSpecialistEvent(event) {
  return SPECIALIST_KINDS.has(event?.kind || event?.type);
}

export function subagentEventKey(event = {}) {
  const dispatch = String(event.dispatch_id || event.dispatchId || '').trim();
  if (dispatch) return `dispatch:${dispatch}`;
  const trace = String(event.trace_id || event.span_trace_id || '').trim();
  if (trace) return `trace:${trace}`;
  const run = String(event.run_id || '').trim();
  if (run) return `run:${run}`;
  const name = String(event.subagent || event.name || '').trim();
  return name ? `name:${name}` : '';
}

export function specialistStatus(event = {}) {
  const kind = event.kind || event.type;
  if (kind === 'subagent_queued') return 'queued';
  if (kind === 'subagent_started') return 'running';
  if (kind !== 'subagent_terminal') return 'queued';
  const status = String(event.status || '').toLowerCase();
  return ['success', 'completed', 'done', 'partial'].includes(status) ? 'completed' : 'failed';
}

export function normalizeSpecialistEvent(event = {}) {
  if (!isSpecialistEvent(event)) return null;
  const key = subagentEventKey(event);
  if (!key) return null;
  return {
    key,
    name: String(event.subagent || event.name || '').trim(),
    displayName: String(event.display_name || event.displayName || event.subagent || event.name || '').trim(),
    description: String(event.description || event.objective || '').trim(),
    summary: String(event.summary || (event.kind === 'subagent_terminal' ? event.text : '') || '').trim(),
    status: specialistStatus(event),
    resultStatus: String(event.status || '').toLowerCase(),
    durationMs: Math.max(0, Number(event.duration_ms ?? event.durationMs) || 0),
    traceId: String(event.trace_id || event.span_trace_id || '').trim(),
    runId: String(event.run_id || '').trim(),
    dispatchId: String(event.dispatch_id || event.dispatchId || '').trim(),
    toolCalls: Array.isArray(event.tool_calls) ? event.tool_calls.map(String) : [],
  };
}

export function mergeSpecialistEvents(events = []) {
  const cards = [];
  const byKey = new Map();
  const nameSlots = new Map();
  for (const raw of Array.isArray(events) ? events : []) {
    const next = normalizeSpecialistEvent(raw);
    if (!next) continue;
    let index = byKey.get(next.key);
    if (index == null && next.name && nameSlots.has(next.name)) index = nameSlots.get(next.name);
    if (index == null) {
      index = cards.length;
      cards.push(next);
    } else {
      const previous = cards[index];
      if (TERMINAL.has(previous.status) && !TERMINAL.has(next.status)) continue;
      cards[index] = {
        ...previous,
        ...next,
        displayName: next.displayName || previous.displayName,
        description: next.description || previous.description,
        summary: next.summary || previous.summary,
        traceId: next.traceId || previous.traceId,
        runId: next.runId || previous.runId,
      };
    }
    byKey.set(next.key, index);
    if (cards[index].dispatchId) byKey.set(`dispatch:${cards[index].dispatchId}`, index);
    if (cards[index].traceId) byKey.set(`trace:${cards[index].traceId}`, index);
    if (cards[index].runId) byKey.set(`run:${cards[index].runId}`, index);
    if (cards[index].name) nameSlots.set(cards[index].name, index);
  }
  return cards;
}

export function specialistWaitingCount(cards = []) {
  return cards.filter((card) => card.status === 'queued' || card.status === 'running').length;
}

export function toolStepState(item = {}) {
  const status = String(item.status || '').trim().toLowerCase();
  if (['completed', 'success', 'ok', 'done', 'finished'].includes(status)) return 'completed';
  if (['failed', 'error', 'timeout', 'cancelled', 'skipped'].includes(status)) return 'failed';
  if (['running', 'queued', 'pending'].includes(status)) return 'running';
  const text = `${item.text || ''} ${item.detail || ''}`.trim();
  const isDocumentOutput = text.length > 400 || /(^|\n)\s{0,3}#{1,6}\s+\S/m.test(text);
  if (!isDocumentOutput && /(?:失败|错误|超时|不可用|failed|error|timeout)/i.test(text)) return 'failed';
  return 'completed';
}
