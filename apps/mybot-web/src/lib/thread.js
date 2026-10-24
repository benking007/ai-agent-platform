function extractJsonObject(text, start) {
  if (text[start] !== '{') return '';
  let depth = 0;
  let inStr = false;
  let esc = false;
  for (let i = start; i < text.length; i += 1) {
    const ch = text[i];
    if (inStr) {
      if (esc) esc = false;
      else if (ch === '\\') esc = true;
      else if (ch === '"') inStr = false;
      continue;
    }
    if (ch === '"') inStr = true;
    else if (ch === '{') depth += 1;
    else if (ch === '}') {
      depth -= 1;
      if (depth === 0) return text.slice(start, i + 1);
    }
  }
  return '';
}

export function splitAskUser(raw) {
  const text = String(raw || '');
  const marker = '"ask_user"';
  const idx = text.lastIndexOf(marker);
  if (idx < 0) return { text: text.trim(), ask: null };
  const start = text.lastIndexOf('{', idx);
  if (start < 0) return { text: text.trim(), ask: null };
  const blob = extractJsonObject(text, start);
  if (!blob) return { text: text.trim(), ask: null };
  let parsed;
  try {
    parsed = JSON.parse(blob);
  } catch {
    return { text: text.trim(), ask: null };
  }
  const payload = parsed && parsed.ask_user;
  if (!payload || !payload.question) return { text: text.trim(), ask: null };
  const choices = Array.isArray(payload.choices)
    ? payload.choices.map((item) => String(item))
    : [];
  const cleaned = `${text.slice(0, start)}${text.slice(start + blob.length)}`
    .replace(/```(?:json)?[ \t]*$/i, '')
    .trim();
  return {
    text: cleaned,
    ask: { question: String(payload.question), choices },
  };
}

export function itemsForRun(run) {
  const user = { role: 'user', text: String(run?.user_message || '') };
  const status = String(run?.status || '');
  if (status === 'running' || status === 'queued') {
    return [user, { role: 'status', text: '正在思考' }];
  }
  const answer = String(run?.answer || '').trim();
  if (answer) {
    const split = splitAskUser(answer);
    return [user, { role: 'bot', text: split.text, ask: split.ask }];
  }
  if (status === 'failed') {
    return [user, { role: 'bot', text: String(run?.error || '这次没有完成。'), ask: null }];
  }
  return [user];
}

export function threadItems(runs) {
  const items = (Array.isArray(runs) ? runs : []).flatMap(itemsForRun);
  let laterUser = false;
  for (let i = items.length - 1; i >= 0; i -= 1) {
    const item = items[i];
    if (item.role === 'user') laterUser = true;
    else if (item.role === 'bot' && item.ask) {
      items[i] = { ...item, askAnswered: laterUser };
    }
  }
  return items;
}
