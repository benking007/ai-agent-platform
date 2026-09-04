import { translate } from './lib/i18n.js';

const COLLAPSED_BODY_MAX = 12;
const REASON_MIN_CHARS = 6;
const PLACEHOLDER_REASON_RE = /^(?:分析[:：]\s*(?:思考(?:研究)?)?|思考)$/u;
const INTERNAL_TRACE_REF_RE = /\bchild_[0-9]{2}\b|\bevidence_(?:path|locator)\b|(?:^|\s)(?:[^\s]*[/\\])?(?:workspace|derived|evidence)[/\\][^\s]*/giu;

export function sanitizePublicTraceText(value) {
  return String(value || '')
    .replace(/\[证据已落盘\][^\n]*/gu, '')
    .replace(INTERNAL_TRACE_REF_RE, ' ')
    .replace(/[ \t]+/g, ' ')
    .replace(/\n{3,}/g, '\n\n')
    .trim();
}

export function normalizeChildDataStatus(raw) {
  if (!raw || typeof raw !== 'object') return null;
  const state = String(raw.state || '').trim().slice(0, 32);
  const message = sanitizePublicTraceText(raw.message);
  const reasonCodes = (Array.isArray(raw.reason_codes) ? raw.reason_codes : [])
    .map((code) => sanitizePublicTraceText(code))
    .filter(Boolean)
    .slice(0, 16);
  if (!state && !message && !reasonCodes.length) return null;
  return {
    state,
    message,
    reason_codes: reasonCodes,
  };
}

export function publicTraceLabel(value, translateLabel = translate) {
  const raw = sanitizePublicTraceText(value).replace(/\n/g, ' ').trim();
  if (!raw) return translateLabel('chat.parallelAnalysis');
  if (/^(?:planner|planning|规划|拆解)$/iu.test(raw)) return translateLabel('chat.phasePlanning');
  if (/^(?:parallel research|并行研究)$/iu.test(raw)) return translateLabel('chat.phaseParallelResearch');
  if (/^(?:gate|verification|核验|校验)$/iu.test(raw)) return translateLabel('chat.phaseVerification');
  if (/^(?:harness|report|drafting|成稿|汇总)$/iu.test(raw)) return translateLabel('chat.phaseDrafting');
  return raw.slice(0, 80);
}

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

const JSONISH_RE = /^\s*[\{\[]/;

export function looksLikeJson(s) {
  const raw = String(s || '').trim();
  if (!raw || !JSONISH_RE.test(raw)) return false;
  try {
    const obj = JSON.parse(raw);
    return obj !== null && typeof obj === 'object';
  } catch {
    return JSONISH_RE.test(raw) && raw.length > 8;
  }
}

/** 拆 `# 检索资讯\\n{json}` / 纯 JSON / 普通文本，避免 `#` 与 payload 糊成一行。 */
export function splitTracePayload(raw) {
  const s = String(raw || '').trim();
  if (!s) return { title: '', payload: '' };
  const heading = s.match(/^#+\s*([^\n]*)\n+([\s\S]+)$/);
  if (heading) {
    return { title: heading[1].trim(), payload: heading[2].trim() };
  }
  if (s === '#' || /^#+\s*$/.test(s)) return { title: '', payload: '' };
  if (looksLikeJson(s)) return { title: '', payload: s };
  const nl = s.indexOf('\n');
  if (nl !== -1) {
    const first = s.slice(0, nl).trim().replace(/^#+\s*/, '');
    const rest = s.slice(nl + 1).trim();
    if (looksLikeJson(rest)) return { title: first, payload: rest };
  }
  return { title: s, payload: '' };
}

export function minifyTracePayload(s) {
  const raw = String(s || '').trim();
  if (!raw) return '';
  try {
    const obj = JSON.parse(raw);
    if (obj && typeof obj === 'object') return JSON.stringify(obj);
  } catch {
    // 非 JSON
  }
  return raw.replace(/\s+/g, ' ').trim();
}

export function humanToolName(label, text, translateLabel = translate) {
  const publicLabel = publicTraceLabel(label, translateLabel);
  const low = publicLabel.toLowerCase();
  if (/call_agent|subagent|子代理/i.test(label || '')) return translateLabel('chat.parallelAnalysis');
  if (/research|研报/i.test(low)) return translateLabel('chat.analyzeResearch');
  if (/announce|公告/i.test(low)) return translateLabel('chat.searchNews');
  if (/news|资讯|flash/i.test(low)) return translateLabel('chat.searchNews');
  if (/web_search|(?:^|_)search/i.test(low)) return translateLabel('chat.searchNews');
  if (/web_fetch|fetch/i.test(low)) return translateLabel('chat.readWeb');
  if (/moneyflow|资金流/i.test(low)) return translateLabel('chat.queryMoneyFlow');
  if (/hk_kline|(?:^|_)kline|日k/i.test(low)) return translateLabel('chat.queryKline');
  if (/quote|行情|realtime/i.test(low)) return translateLabel('chat.queryQuote');
  if (/fund_nav|etf|净值/i.test(low)) return translateLabel('chat.queryFund');
  if (/dossier|综述/i.test(low)) return translateLabel('chat.queryDossier');
  if (/catalog|目录/i.test(low)) return translateLabel('chat.queryCatalog');
  const { title } = splitTracePayload(stripTracePrefix(text));
  if (title && !looksLikeJson(title) && title !== '#') {
    const verb = title.split(/\s+/).find((tok) => tok && tok !== '#' && !looksLikeJson(tok));
    if (verb) return verb;
  }
  const lab = publicLabel.trim();
  if (lab && lab.length <= 40 && !looksLikeJson(lab)) return lab;
  return translateLabel('chat.queryQuote');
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
  return sanitizePublicTraceText(rec?.text || rec?.label || rec?.message || rec?.name || '');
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
  if (/^child_complete$/i.test(type)) return 'child_complete';
  if (/^todo_step$/i.test(type)) return 'todo_step';
  if (/^todo$/i.test(type)) return 'todo';
  if (/^(reason|reflect|think)/i.test(type)) return 'reason';
  if (/^(op|tool|skill|agent|action|call)/i.test(type)) return 'op';
  if (/^操作\s*[·•]/.test(text) || /查询行情|检索资讯|分析研报|读取网页|查询资金流|查询日K|子代理|正在查询|正在检索|正在读取/.test(text)) {
    return 'op';
  }
  if (/tool_call|tool_use|function_call|调用了|操作了|执行了|running tool|calling /i.test(blob)) return 'op';
  return 'reason';
}

function opHeadlineText(rec, body, translateLabel) {
  const { title } = splitTracePayload(body);
  const name = humanToolName(rec?.label, body, translateLabel);
  if (name && !looksLikeJson(name) && name !== '#') return name;
  if (title && !looksLikeJson(title) && title !== '#') return title;
  return translateLabel('chat.traceOperationRunning');
}

export function formatTraceLine(ev, translateLabel = translate) {
  const rec = coerceEvent(ev);
  const kind = eventKind(rec);
  const raw = eventText(rec);
  const body = stripTracePrefix(raw);
  if (!body) return kind === 'op'
    ? translateLabel('chat.traceOperationRunning')
    : translateLabel('chat.analyzing');
  const icon = inferIcon(kind, body, rec?.icon);
  const prefix = kind === 'op' ? translateLabel('chat.traceOperation') : translateLabel('chat.traceReason');
  if (kind === 'reason') {
    const summary = reasonSummary(body);
    return `${prefix} · ${icon} ${summary || translateLabel('chat.analyzing')}`;
  }
  return `${prefix} · ${icon} ${opHeadlineText(rec, body, translateLabel)}`;
}

/** 折叠头：icon + 约 12 字 + …（推理只取一句话摘要） */
export function formatCollapsedHead(ev, maxChars = COLLAPSED_BODY_MAX, translateLabel = translate) {
  const rec = coerceEvent(ev);
  const kind = eventKind(rec);
  const raw = eventText(rec);
  const body = stripTracePrefix(raw);
  if (!body) return kind === 'op'
    ? translateLabel('chat.traceOperationRunning')
    : translateLabel('chat.analyzing');
  const icon = inferIcon(kind, body, rec?.icon);
  const prefix = kind === 'op' ? translateLabel('chat.traceOperation') : translateLabel('chat.traceReason');
  const short = kind === 'reason'
    ? reasonSummary(body, maxChars)
    : clipChars(opHeadlineText(rec, body, translateLabel), maxChars);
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
export function classifyEvents(events = [], translateLabel = translate) {
  const mapped = (Array.isArray(events) ? events : []).map((ev) => {
    const rec = coerceEvent(ev);
    const text = eventText(rec);
    const kind = eventKind(rec);
    return {
      text,
      kind,
      icon: inferIcon(kind, text, rec?.icon),
      display: formatTraceLine(rec, translateLabel),
      collapsed: formatCollapsedHead(rec, COLLAPSED_BODY_MAX, translateLabel),
      label: rec?.label || '',
      detail: rec?.detail || '',
      durationMs: rec?.durationMs,
      ts: rec?.ts,
      status: rec?.status,
    };
  }).filter((x) => x.kind !== 'todo' && x.kind !== 'todo_step' && x.kind !== 'child_complete')
    .filter((x) => x.text)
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

export function normalizeChildCompleteEvent(event, translateLabel = translate) {
  const rec = coerceEvent(event);
  if (eventKind(rec) !== 'child_complete' || rec?.card_type !== 'research_child_result') return null;
  const status = ['success', 'partial', 'timeout'].includes(rec.status) ? rec.status : 'partial';
  const confidence = ['high', 'medium', 'low'].includes(rec.confidence) ? rec.confidence : 'low';
  const keyFindings = (Array.isArray(rec.key_findings) ? rec.key_findings : rec.items || [])
    .map((item) => sanitizePublicTraceText(item))
    .filter(Boolean)
    .slice(0, 5);
  const tokenUsage = rec.token_usage && typeof rec.token_usage === 'object'
    ? rec.token_usage
    : {};
  const duration = Number(rec.duration_ms ?? rec.durationMs);
  return {
    card_type: rec.card_type,
    child_label: publicTraceLabel(rec.child_label || rec.label, translateLabel),
    objective_summary: sanitizePublicTraceText(rec.objective_summary || rec.text),
    key_findings: keyFindings,
    confidence,
    status,
    duration_ms: Number.isFinite(duration) && duration >= 0 ? duration : 0,
    tool_calls: Array.isArray(rec.tool_calls) ? rec.tool_calls.map(String).filter(Boolean) : [],
    token_usage: {
      input_tokens: Math.max(0, Number(tokenUsage.input_tokens) || 0),
      output_tokens: Math.max(0, Number(tokenUsage.output_tokens) || 0),
      cached_input_tokens: Math.max(0, Number(tokenUsage.cached_input_tokens) || 0),
    },
    evidence_note: sanitizePublicTraceText(rec.evidence_note),
    data_status: normalizeChildDataStatus(rec.data_status),
  };
}

export function extractChildCompleteCards(events = [], translateLabel = translate) {
  return (Array.isArray(events) ? events : [])
    .map((event) => normalizeChildCompleteEvent(event, translateLabel))
    .filter(Boolean);
}
