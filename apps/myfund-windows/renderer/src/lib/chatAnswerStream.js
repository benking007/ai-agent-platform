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

export function getSubagentHintFragment(value) {
  const text = String(value || '');
  const match = text.match(/(?:^|[^A-Za-z0-9_@])@([A-Za-z0-9_]*)$/);
  return match ? match[1].toLowerCase() : null;
}

export function matchSubagentHints(value, subagents = [], limit = 6) {
  const fragment = getSubagentHintFragment(value);
  if (fragment === null) return [];
  return (Array.isArray(subagents) ? subagents : [])
    .filter((item) => {
      const name = String(item?.name || '').trim().toLowerCase();
      return name && name.startsWith(fragment);
    })
    .slice(0, Math.max(0, limit));
}

export function applySubagentHint(value, name) {
  const text = String(value || '');
  const mention = `@${String(name || '').trim()} `;
  return text.replace(/(^|[^A-Za-z0-9_@])@[A-Za-z0-9_]*$/, (_whole, prefix) => `${prefix}${mention}`);
}

export function moveSubagentHintSelection(current, key, itemCount) {
  const count = Math.max(0, Number(itemCount) || 0);
  if (!count) return -1;
  const index = Number.isInteger(current) && current >= 0 ? current : 0;
  if (key === 'ArrowDown') return (index + 1) % count;
  if (key === 'ArrowUp') return (index - 1 + count) % count;
  return Math.min(index, count - 1);
}
