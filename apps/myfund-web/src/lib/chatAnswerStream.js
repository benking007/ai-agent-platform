const DELTA_KIND = 'answer_delta';
const RESET_KIND = 'answer_reset';

export function answerFromDeltaEvents(events = [], fallback = '') {
  let answer = '';
  let started = false;
  const seen = new Set();
  for (const event of Array.isArray(events) ? events : []) {
    const kind = event?.kind || event?.type;
    if (kind !== DELTA_KIND && kind !== RESET_KIND) continue;
    const key = event?.seq != null
      ? `seq:${event.seq}`
      : JSON.stringify([kind, event?.stream_id || '', event?.text || '']);
    if (seen.has(key)) continue;
    seen.add(key);
    started = true;
    if (kind === RESET_KIND) answer = '';
    else answer += String(event?.text || '');
  }
  return started ? answer : String(fallback || '');
}

export function nextTypewriterText(current, target, maxStep = 12) {
  const shown = String(current || '');
  const wanted = String(target || '');
  if (shown === wanted) return shown;
  if (!wanted.startsWith(shown)) return wanted.slice(0, Math.min(wanted.length, maxStep));
  const remaining = wanted.length - shown.length;
  const step = Math.max(1, Math.min(maxStep, Math.ceil(remaining / 8)));
  return wanted.slice(0, shown.length + step);
}

export function matchSubagentHints(value, subagents = [], limit = 6) {
  const text = String(value || '');
  const match = text.match(/(?:^|[^A-Za-z0-9_@])@([A-Za-z0-9_]*)$/);
  if (!match) return [];
  const fragment = match[1].toLowerCase();
  return (Array.isArray(subagents) ? subagents : [])
    .filter((item) => String(item?.name || '').toLowerCase().startsWith(fragment))
    .slice(0, Math.max(0, limit));
}

export function applySubagentHint(value, name) {
  const text = String(value || '');
  const mention = `@${String(name || '').trim()} `;
  return text.replace(/(^|[^A-Za-z0-9_@])@[A-Za-z0-9_]*$/, (_whole, prefix) => `${prefix}${mention}`);
}
