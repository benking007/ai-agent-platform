const COLLAPSED_BODY_MAX = 12;
const REASON_MIN_CHARS = 6;
const PLACEHOLDER_REASON_RE = /^(?:分析[:：]\s*(?:思考(?:研究)?)?|思考)$/u;

export function clipChars(s, n) {
  const chars = [...String(s || '')];
  if (chars.length <= n) return chars.join('');
  return `${chars.slice(0, n).join('')}…`;
}

export function stripTracePrefix(text) {
  return String(text || '')
    .replace(/^(推理|操作)\s*[·•.\-—]?\s*/u, '')
    .replace(/^正在/u, '')
    .trim();
}

/** 推理一句话摘要：取首句/首短语，截断至 maxChars。 */
export function reasonSummary(s, maxChars = 22) {
  let core = reasonCoreText(s);
  if (!core) return '';
  const first = core.split(/[。！？；;!?\n]/u)[0] || core;
  return clipChars(first.trim(), maxChars);
}

export function reasonCoreText(s) {
  return stripTracePrefix(s).replace(/^[💭🔍📚🌐🔄📰📈]\s*/u, '').trim();
}

export function isPlaceholderReason(text) {
  const core = reasonCoreText(text);
  if (!core) return true;
  if (PLACEHOLDER_REASON_RE.test(core)) return true;
  const chars = core.replace(/[\s\p{P}\p{S}]/gu, '');
  return chars.length < REASON_MIN_CHARS;
}

export function reasonTextsRelated(a, b) {
  const x = reasonCoreText(a);
  const y = reasonCoreText(b);
  if (!x || !y) return false;
  return x === y || x.startsWith(y) || y.startsWith(x);
}

function parseEventPayload(raw) {
  const s = String(raw || '').trim();
  if (!s.startsWith('{')) return null;
  try {
    const obj = JSON.parse(s);
    if (obj && typeof obj === 'object' && (obj.text || obj.kind)) return obj;
  } catch {
    // 非 JSON
  }
  return null;
}

export function coerceEvent(ev) {
  if (typeof ev === 'string') return parseEventPayload(ev) || { text: ev };
  if (!ev || typeof ev !== 'object') return { text: '' };
  const nested = typeof ev.text === 'string' ? parseEventPayload(ev.text) : null;
  return nested ? { ...ev, ...nested } : ev;
}

export function eventText(ev) {
  const rec = coerceEvent(ev);
  if (typeof rec === 'string') return rec;
  return rec?.text || rec?.label || rec?.message || rec?.name || '';
}

export function inferIcon(kind, text, icon) {
  if (icon) return icon;
  const t = String(text || '');
  if (kind === 'reason' || /分析：/.test(t)) return '💭';
  if (/研报/.test(t)) return '📚';
  if (/网页/.test(t)) return '🌐';
  if (/子代理/.test(t)) return '🔄';
  if (/资讯/.test(t)) return '📰';
  return kind === 'op' ? '🔍' : '💭';
}

export function eventKind(ev) {
  const rec = coerceEvent(ev);
  const type = typeof rec === 'object' && rec ? String(rec.type || rec.kind || rec.event || rec.role || '') : '';
  const text = eventText(rec);
  const blob = `${type} ${text}`;
  if (/^(reason|reflect|think)/i.test(type)) return 'reason';
  if (/^(op|tool|skill|agent|action|call)/i.test(type)) return 'op';
  if (/^操作\s*[·•]/.test(text) || /查询行情|检索资讯|分析研报|读取网页|查询资金流|查询日K|子代理|正在查询|正在检索|正在读取/.test(text)) {
    return 'op';
  }
  if (/tool_call|tool_use|function_call|调用了|操作了|执行了|running tool|calling /i.test(blob)) return 'op';
  return 'reason';
}

export function formatTraceLine(ev) {
  const rec = coerceEvent(ev);
  const kind = eventKind(rec);
  const raw = eventText(rec);
  const body = stripTracePrefix(raw);
  if (!body) return kind === 'op' ? '操作 · 执行中' : '推理 · 分析中…';
  const icon = inferIcon(kind, body, rec?.icon);
  const prefix = kind === 'op' ? '操作' : '推理';
  if (kind === 'reason') {
    const summary = reasonSummary(body);
    return `${prefix} · ${icon} ${summary || '分析中…'}`;
  }
  return `${prefix} · ${icon} ${body}`;
}

/** 折叠头：icon + 约 12 字 + …（推理只取一句话摘要） */
export function formatCollapsedHead(ev, maxChars = COLLAPSED_BODY_MAX) {
  const rec = coerceEvent(ev);
  const kind = eventKind(rec);
  const raw = eventText(rec);
  const body = stripTracePrefix(raw);
  if (!body) return kind === 'op' ? '操作 · 执行中' : '推理 · 分析中…';
  const icon = inferIcon(kind, body, rec?.icon);
  const prefix = kind === 'op' ? '操作' : '推理';
  const short = kind === 'reason' ? reasonSummary(body, maxChars) : clipChars(body, maxChars);
  return `${prefix} · ${icon} ${short}`;
}

function pickLongerItem(prev, next) {
  const prevText = String(prev.text || '');
  const nextText = String(next.text || '');
  const keep = nextText.length >= prevText.length ? next : prev;
  const other = keep === next ? prev : next;
  if ((other.detail || '').length > (keep.detail || '').length) {
    return { ...keep, detail: other.detail };
  }
  return keep;
}

/**
 * 分类 + 去占位 + 连续思考合并（相同或互为前缀保留更长一条）。
 * 推理 N / 操作 M 按合并后的 distinct 条目计数。
 */
export function classifyEvents(events = []) {
  const mapped = (Array.isArray(events) ? events : []).map((ev) => {
    const rec = coerceEvent(ev);
    const text = eventText(rec);
    const kind = eventKind(rec);
    return {
      text,
      kind,
      icon: inferIcon(kind, text, rec?.icon),
      display: formatTraceLine(rec),
      collapsed: formatCollapsedHead(rec),
      label: rec?.label || '',
      detail: rec?.detail || '',
      durationMs: rec?.durationMs,
      ts: rec?.ts,
      status: rec?.status,
    };
  }).filter((x) => x.text)
    .filter((x) => x.kind !== 'reason' || !isPlaceholderReason(x.text));

  const items = [];
  for (const it of mapped) {
    const prev = items[items.length - 1];
    // 推理合并：仅当文本完全相同才合并（保留更长 detail）；前缀相关但不同步的思考保留（推理更频繁，不吞步）
    if (prev && prev.kind === 'reason' && it.kind === 'reason') {
      const x = reasonCoreText(prev.text);
      const y = reasonCoreText(it.text);
      if (x && y && x === y) {
        items[items.length - 1] = pickLongerItem(prev, it);
        continue;
      }
    }
    if (
      prev
      && prev.kind === it.kind
      && stripTracePrefix(prev.text) === stripTracePrefix(it.text)
      && String(prev.detail || '') === String(it.detail || '')
    ) continue;
    items.push(it);
  }
  const reasoning = items.filter((x) => x.kind === 'reason');
  const operations = items.filter((x) => x.kind === 'op');
  const latest = items.length ? items[items.length - 1] : null;
  return { items, reasoning, operations, latest };
}
