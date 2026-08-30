export function parseTodoItems(ev) {
  if (!ev) return [];
  if (Array.isArray(ev.items) && ev.items.length) {
    return ev.items.map((x) => String(x).trim()).filter(Boolean);
  }
  const raw = String(ev.text || '').trim();
  if (!raw) return [];
  try {
    const obj = JSON.parse(raw);
    const list = Array.isArray(obj) ? obj : (obj && (obj.items || obj.steps || obj.plan));
    return Array.isArray(list) ? list.map((x) => String(x).trim()).filter(Boolean) : [];
  } catch {
    return [];
  }
}

export function extractTodoItems(events) {
  const list = Array.isArray(events) ? events : [];
  for (let i = 0; i < list.length; i += 1) {
    const ev = list[i];
    if (!ev || (ev.kind !== 'todo' && ev.type !== 'todo')) continue;
    const items = parseTodoItems(ev);
    if (items.length) return items;
  }
  return [];
}

export function extractTodoCursor(events) {
  let cursor = null;
  let hasAnswer = false;
  for (const ev of Array.isArray(events) ? events : []) {
    const kind = ev?.kind || ev?.type;
    if (kind === 'todo_step') {
      const index = Number(ev.index);
      const total = Number(ev.total);
      if (Number.isFinite(index)) {
        cursor = {
          index,
          total: Number.isFinite(total) && total > 0 ? total : undefined,
        };
      }
    }
    if (kind === 'answer') hasAnswer = true;
  }
  return { cursor, hasAnswer };
}

export function hasUnansweredAsk(events) {
  const list = Array.isArray(events) ? events : [];
  for (let i = list.length - 1; i >= 0; i -= 1) {
    const ev = list[i];
    if (!ev) continue;
    const kind = ev.kind || ev.type;
    if (kind !== 'clarification' && kind !== 'ask_user' && !ev.question) continue;
    return !ev.answered;
  }
  return false;
}

/**
 * 每步 pending | running | done | static。
 * 无 todo_step 保持 static；index=N+1 / answer / 流结束 → 全 done。
 * 本条仍有未答澄清时不因 answer / 流结束全勾。
 */
export function resolveTodoStepStates(items, events, { live = false } = {}) {
  const n = (items || []).length;
  if (!n) return [];
  const { cursor, hasAnswer } = extractTodoCursor(events);
  if (!cursor) return items.map(() => 'static');
  const total = cursor.total || n;
  const openAsk = hasUnansweredAsk(events);
  const explicitComplete = cursor.index > total;
  const allDone = !openAsk && (explicitComplete || hasAnswer || !live);
  if (allDone) return items.map(() => 'done');
  if (openAsk && explicitComplete) return items.map(() => 'static');
  return items.map((_, i) => {
    const step = i + 1;
    if (step < cursor.index) return 'done';
    if (step === cursor.index) return 'running';
    return 'pending';
  });
}
