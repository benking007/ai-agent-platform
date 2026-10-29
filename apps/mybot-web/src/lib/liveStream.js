import { dedupeTaskApprovals, normalizeTaskApproval } from './thread.js';

/** 把 MyBot SSE 收成头像行上的一条思考文案，以及正在生长的回答。专家回合不在这里铺 token。 */

export const THINKING_ROTATE_MS = 400;
export const THINKING_LINE_LIMIT = 42;
export const STREAM_INTERRUPTED = '实时输出中断，结果出来后会刷新';

const BROWSER_FETCH_FAILURE = /Load failed|Failed to fetch|NetworkError|Network request failed|The Internet connection appears to be offline|ERR_NETWORK|ECONNRESET|ECONNREFUSED|network error|fetch failed/i;

export function isBrowserFetchFailureMessage(message) {
  return BROWSER_FETCH_FAILURE.test(String(message || ''));
}

/** Safari 中断 fetch 时经常是 TypeError「Load failed」，不是 AbortError。调用方已 abort 时一律当取消。 */
export function isStreamAbort(err, signal) {
  if (signal?.aborted) return true;
  return String(err?.name || '') === 'AbortError';
}

export function isExpertHandoff(live, run) {
  if (String(live?.execution || '').toLowerCase() === 'expert') return true;
  if (String(run?.execution || '').toLowerCase() === 'expert') return true;
  const delivery = run?.delivery;
  if (!delivery || typeof delivery !== 'object') return false;
  return Boolean(delivery.call_id || delivery.direction || delivery.agent);
}

export function shouldOpenRunStream({ botId, runId, runBotId, done, expert } = {}) {
  if (!botId || !runId || done || expert) return false;
  // 没有归属、或归属不是当前 bot，就不能开这条 run 的流。
  // 否则从 A 切到 B 时会拿 A 的 run_id 去请求 B，服务端回「运行不存在」。
  if (runBotId == null || runBotId === '' || String(runBotId) !== String(botId)) return false;
  return true;
}

/**
 * 流失败时给对话区的那一行字。
 * 专家转交和主动断开都不显示；浏览器自己的 Load failed / Failed to fetch 换成中文，不把原文铺上去。
 */
export function streamFailureMessage(err, { aborted = false, expert = false } = {}) {
  if (expert || aborted || String(err?.name || '') === 'AbortError') return '';
  const message = String(err?.message || '').trim();
  if (!message || isBrowserFetchFailureMessage(message)) return STREAM_INTERRUPTED;
  return message;
}

export function isRecoverableStreamError(text) {
  const value = String(text || '').trim();
  if (!value) return false;
  if (value === STREAM_INTERRUPTED) return true;
  return isBrowserFetchFailureMessage(value);
}

export function emptyLive(runId, botId) {
  return {
    runId: runId == null ? null : Number(runId),
    botId: botId == null || botId === '' ? null : String(botId),
    execution: '',
    steps: [],
    answer: '',
    taskApprovals: [],
    done: false,
    status: '',
    lastSeq: 0,
  };
}

/** 这条 live 是不是当前打开的 bot 的。换焦点后上一只的 run 必须当没有。 */
export function liveForFocus(live, focusBotId) {
  if (!live || !Number(live.runId)) return null;
  if (focusBotId == null || focusBotId === '') return null;
  if (live.botId == null || live.botId === '') return null;
  if (String(live.botId) !== String(focusBotId)) return null;
  return live;
}

const NO_RUNS = [];

/**
 * 当前页面允许当成「这只 bot 正在跑」的那一份。
 * 历史、live、发送中只要还挂在上一只 bot 上，这里一律看成空闲，避免轨和对话串台。
 */
export function focusedRunView({
  focusBotId = null,
  sending = false,
  sendingBotId = null,
  historyBotId = null,
  runs = null,
  live = null,
} = {}) {
  const focused = focusBotId != null && String(focusBotId) !== '';
  const historyMatches = focused && String(historyBotId ?? '') === String(focusBotId);
  const visibleRuns = historyMatches && Array.isArray(runs) ? runs : NO_RUNS;
  const scoped = liveForFocus(live, focusBotId);
  const running = visibleRuns.some((run) => {
    const status = String(run?.status || '');
    return status === 'running' || status === 'queued';
  });
  const liveBusy = Boolean(scoped && !scoped.done && scoped.execution !== 'expert');
  const sendingHere = Boolean(sending)
    && sendingBotId != null
    && String(sendingBotId) !== ''
    && focused
    && String(sendingBotId) === String(focusBotId);
  return {
    runs: visibleRuns,
    live: scoped,
    running,
    liveBusy,
    sendingHere,
    working: sendingHere || running || liveBusy,
  };
}

export function reduceStreamEvent(state, event) {
  const base = state || emptyLive(null);
  const seq = Number(event?.seq) || 0;
  if (seq && base.lastSeq && seq <= base.lastSeq) return base;
  const next = {
    ...base,
    steps: Array.isArray(base.steps) ? base.steps.slice() : [],
    taskApprovals: Array.isArray(base.taskApprovals) ? base.taskApprovals.slice() : [],
    lastSeq: seq || base.lastSeq || 0,
  };
  const kind = event?.kind;
  if (kind === 'meta') {
    next.execution = String(event.execution || next.execution || '');
    return next;
  }
  if (kind === 'answer_reset') {
    next.answer = '';
    return next;
  }
  if (kind === 'answer_delta') {
    next.answer = `${next.answer || ''}${String(event.text || '')}`;
    return next;
  }
  if (kind === 'step') {
    if (event.step === 'plan' && Array.isArray(event.items) && event.items.length) {
      event.items.forEach((item) => {
        const text = String(item || '').trim();
        if (text) next.steps.push({ step: 'plan', text, partial: false, status: '' });
      });
      return next;
    }
    const raw = String(event.text || '');
    const text = raw.trim();
    if (!text) return next;
    if (event.partial && event.step === 'think' && next.steps.length) {
      const last = next.steps[next.steps.length - 1];
      if (last && last.step === 'think' && last.partial) {
        next.steps[next.steps.length - 1] = { ...last, text: `${last.text}${raw}` };
        return next;
      }
    }
    next.steps.push({
      step: String(event.step || 'think'),
      text: event.partial ? raw : text,
      partial: Boolean(event.partial),
      status: String(event.status || ''),
    });
    return next;
  }
  if (kind === 'task_approval') {
    const card = normalizeTaskApproval(event.card);
    if (!card) return next;
    const index = next.taskApprovals.findIndex((item) => item.approval_id === card.approval_id);
    if (index >= 0) next.taskApprovals[index] = card;
    else next.taskApprovals.push(card);
    return next;
  }
  if (kind === 'done') {
    next.done = true;
    next.status = String(event.status || '');
    if (event.answer) next.answer = String(event.answer);
    return next;
  }
  return next;
}

const JSONISH_PREFIX_RE = /^\s*[\[{]/;
const TOOL_JSON_PAYLOAD_RE = /[：:]\s*[\[{]/;

const TOOL_STATUS_ZH = {
  quote_a_realtime: '查询行情',
  kline_a_daily: '查询K线',
  kline_hk_daily: '查询港股K线',
  stock_daily_basic: '查询每日指标',
  fina_indicator: '查询财务指标',
  fina_statement: '查询财务报表',
  web_search: '检索资讯',
  web_fetch: '读取网页',
  moneyflow: '查询资金流向',
  fund_nav: '查询基金净值',
  announcements: '检索公告',
  major_news: '检索资讯',
  research_report: '检索研报',
};

export function looksLikeJsonSnippet(text) {
  const raw = String(text || '').trim();
  if (!raw) return false;
  if (JSONISH_PREFIX_RE.test(raw)) {
    try {
      const parsed = JSON.parse(raw);
      return parsed !== null && typeof parsed === 'object';
    } catch {
      return raw.length > 8;
    }
  }
  const split = raw.split(TOOL_JSON_PAYLOAD_RE);
  if (split.length < 2) return false;
  const tail = raw.slice(raw.search(TOOL_JSON_PAYLOAD_RE)).replace(/^[：:\s]+/, '');
  const jsonStart = tail.search(/[\[{]/);
  if (jsonStart === -1) return false;
  const payload = tail.slice(jsonStart).trim();
  try {
    const parsed = JSON.parse(payload);
    return parsed !== null && typeof parsed === 'object';
  } catch {
    return payload.length > 8;
  }
}

function toolNameFromStep(step, text) {
  if (step && typeof step === 'object') {
    const label = String(step.label || '').trim();
    if (label) return label;
    const kind = String(step.step || '').trim();
    if (kind === 'tool') {
      const head = text.split(/[：:]/)[0]?.trim();
      if (head && /^[a-z][a-z0-9_]*$/i.test(head)) return head;
    }
  }
  const head = text.split(/[：:]/)[0]?.trim();
  return head && /^[a-z][a-z0-9_]*$/i.test(head) ? head : '';
}

function humanizeToolStatus(step, text) {
  const name = toolNameFromStep(step, text);
  if (name && TOOL_STATUS_ZH[name]) return TOOL_STATUS_ZH[name];
  if (name) return '正在查询数据';
  return '';
}

export function normalizeThinkingStepLine(step) {
  const raw = typeof step === 'string' ? step : step?.text;
  const text = String(raw || '').replace(/\s+/g, ' ').trim();
  if (!text) return '';
  const stepKind = typeof step === 'string' ? '' : String(step?.step || '');
  const payload = text.split(/[：:]/).slice(1).join(':').trim();
  if (stepKind === 'tool' || TOOL_JSON_PAYLOAD_RE.test(text)) {
    if (TOOL_JSON_PAYLOAD_RE.test(text) || looksLikeJsonSnippet(payload)) {
      const friendly = humanizeToolStatus(step, text);
      if (friendly) return friendly;
      return '';
    }
  }
  if (looksLikeJsonSnippet(text)) return '';
  if (/^[a-z][a-z0-9_]*$/i.test(text) && text.includes('_')) {
    return humanizeToolStatus(step, text);
  }
  return text;
}

export function thinkingStepLines(steps) {
  const lines = [];
  const source = Array.isArray(steps) ? steps : [];
  source.forEach((step) => {
    const text = normalizeThinkingStepLine(step);
    if (text) lines.push(text);
  });
  return lines;
}

/** 轮播签名按截断后的可见文案计算，避免 SSE 增量拉长同一句时反复重置 UI。 */
export function thinkingRotateSignature(steps, limit = THINKING_LINE_LIMIT) {
  return thinkingStepLines(steps)
    .map((line) => truncateThinkingLine(line, limit))
    .join('\u0001');
}

export function truncateThinkingLine(text, limit = THINKING_LINE_LIMIT) {
  const value = String(text || '').replace(/\s+/g, ' ').trim();
  const max = Number(limit);
  if (!Number.isFinite(max) || max <= 1) return value;
  if (value.length <= max) return value;
  return `${value.slice(0, max - 1).trimEnd()}…`;
}

export function thinkingLineAt(steps, tick = 0, limit = THINKING_LINE_LIMIT) {
  const lines = thinkingStepLines(steps);
  if (!lines.length) return '正在思考';
  const count = lines.length;
  let index = Math.trunc(Number(tick));
  if (!Number.isFinite(index)) index = 0;
  index = ((index % count) + count) % count;
  return truncateThinkingLine(lines[index], limit);
}

/** 历史里这条 run 已经有终态正文。这时才能撤掉直播气泡，否则会退回「正在思考」。 */
export function historyHoldsLiveAnswer(run) {
  if (!run) return false;
  const status = String(run.status || '');
  if (status === 'running' || status === 'queued') return false;
  if (Array.isArray(run.task_approvals) && run.task_approvals.length) return true;
  return Boolean(String(run.answer || run.error || '').trim());
}

/**
 * 发送接口晚于 run_started 回来时，这条 run 的流如果已经在长，不要换成空 live。
 * 空 live 会把 lastSeq 清零，而 SSE 不会重放已经画出来的正文。
 */
export function keepLiveOnSend(prev, runId, botId) {
  const id = Number(runId);
  if (
    prev
    && Number(prev.runId) === id
    && String(prev.botId ?? '') === String(botId ?? '')
  ) {
    return prev;
  }
  return emptyLive(runId, botId);
}

export function applyLiveOverlay(items, live, runs) {
  if (!live || !live.runId || live.execution === 'expert') return items;
  const run = (Array.isArray(runs) ? runs : []).find(
    (item) => Number(item?.id) === Number(live.runId),
  );
  if (historyHoldsLiveAnswer(run)) return items;
  const list = Array.isArray(items) ? items.slice() : [];
  if (list.length && list[list.length - 1]?.role === 'status') list.pop();
  const lines = thinkingStepLines(live.steps);
  const origin = String(run?.origin || '').trim().toLowerCase();
  const closesFollowUp = origin === 'schedule' || origin === 'wake';
  const cards = Array.isArray(live.taskApprovals) ? live.taskApprovals : [];
  if (!live.answer && !live.done) {
    const status = {
      role: 'status',
      text: lines.length ? thinkingLineAt(live.steps, lines.length - 1) : '正在思考',
      lines: live.steps,
    };
    if (closesFollowUp) status.closesFollowUp = true;
    list.push(status);
  }
  if (live.answer || cards.length) {
    const bubble = {
      role: 'bot',
      text: live.answer || '',
      streaming: Boolean(live.answer) && !live.done,
      ask: null,
      proposal: null,
      reader: null,
    };
    if (cards.length) bubble.taskApprovals = cards;
    if (closesFollowUp) bubble.closesFollowUp = true;
    list.push(bubble);
  }
  return dedupeTaskApprovals(list);
}

export function parseSseBlock(block) {
  const lines = String(block || '').split(/\r?\n/);
  let eventName = 'message';
  const data = [];
  let id = '';
  for (const line of lines) {
    if (!line || line.startsWith(':')) continue;
    if (line.startsWith('event:')) eventName = line.slice(6).trim();
    else if (line.startsWith('data:')) data.push(line.slice(5).replace(/^ /, ''));
    else if (line.startsWith('id:')) id = line.slice(3).trim();
  }
  if (!data.length) return null;
  try {
    const payload = JSON.parse(data.join('\n'));
    if (!payload || typeof payload !== 'object') return null;
    if (payload.seq == null && id) payload.seq = Number(id);
    if (!payload.kind) payload.kind = eventName;
    return payload;
  } catch {
    return null;
  }
}

export function consumeSseBuffer(buffer) {
  const parts = String(buffer || '').split(/\r?\n\r?\n/);
  const rest = parts.pop() ?? '';
  const events = [];
  parts.forEach((part) => {
    const event = parseSseBlock(part);
    if (event) events.push(event);
  });
  return { events, rest };
}
