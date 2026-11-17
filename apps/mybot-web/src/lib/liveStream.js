import { dedupeTaskApprovals, normalizeTaskApproval, splitStructured } from './thread.js';
import { isTurnPlanTerminal, mergeTurnPlan } from './turnPlan.js';

/** 把 MyBot SSE 收成头像行上的一条思考文案，以及正在生长的回答。peer 投递 / 历史专家卡不在这里铺 token。 */

export const THINKING_ROTATE_MS = 400;
export const THINKING_LINE_LIMIT = 42;
/**
 * 弱网收口文案。流超时、断流或发送请求失败时撤掉「正在思考」，并让这一回合可以重试。
 * 本地 SSE 大约每 16s 一个注释心跳；超过这个窗口还没有任何字节，就当连接卡住。
 */
export const NETWORK_UNSTABLE = '网络不稳定，点重试';
export const STREAM_IDLE_MS = 45_000;
export const SEND_TIMEOUT_MS = 45_000;
/** 断流不再承诺「结果出来后会刷新」，和 NETWORK_UNSTABLE 同一句。 */
export const STREAM_INTERRUPTED = NETWORK_UNSTABLE;

const BROWSER_FETCH_FAILURE = /Load failed|Failed to fetch|NetworkError|Network request failed|The Internet connection appears to be offline|ERR_NETWORK|ECONNRESET|ECONNREFUSED|network error|fetch failed/i;

export function isBrowserFetchFailureMessage(message) {
  return BROWSER_FETCH_FAILURE.test(String(message || ''));
}

/** Safari 中断 fetch 时经常是 TypeError「Load failed」，不是 AbortError。调用方已 abort 时一律当取消。 */
export function isStreamAbort(err, signal) {
  if (signal?.aborted) return true;
  return String(err?.name || '') === 'AbortError';
}

/** peer 投递或历史专家卡：不走本地 SSE 铺 token。仍接受 execution=expert 以兼容旧行。 */
export function isHandoffExecution(value) {
  const kind = String(value || '').toLowerCase();
  return kind === 'peer' || kind === 'expert';
}

export function isPeerHandoff(live, run) {
  if (isHandoffExecution(live?.execution) || isHandoffExecution(run?.execution)) return true;
  const delivery = run?.delivery;
  if (!delivery || typeof delivery !== 'object') return false;
  return Boolean(delivery.call_id || delivery.direction || delivery.agent);
}

/** @deprecated 用 isPeerHandoff；保留别名避免旧测试/动态 import 断掉。 */
export const isExpertHandoff = isPeerHandoff;

export function shouldOpenRunStream({ botId, runId, runBotId, done, expert } = {}) {
  if (!botId || !runId || done || expert) return false;
  // 没有归属、或归属不是当前 bot，就不能开这条 run 的流。
  // 否则从 A 切到 B 时会拿 A 的 run_id 去请求 B，服务端回「运行不存在」。
  if (runBotId == null || runBotId === '' || String(runBotId) !== String(botId)) return false;
  return true;
}

export function networkStallError() {
  const error = new Error(NETWORK_UNSTABLE);
  error.name = 'TimeoutError';
  error.recoverableNetwork = true;
  return error;
}

/** 用户点了输入条上的停止。和弱网超时不是同一条收口。 */
export function userStopError() {
  const error = new Error('已停止');
  error.name = 'AbortError';
  error.userStop = true;
  return error;
}

export function isUserStop(err, signal) {
  return Boolean(err?.userStop || signal?.reason?.userStop);
}

export function emptyStoppedRuns() {
  return { ids: [], answers: {} };
}

/** 当前还在飞的 run，外加直播上已经打出来的半截正文。 */
export function stopTargetFromTurn({ runs, live } = {}) {
  const ids = inFlightRunIds(runs);
  const liveId = Number(live?.runId) || 0;
  if (liveId > 0 && !ids.includes(liveId)) ids.push(liveId);
  const answers = {};
  const partial = String(live?.answer || '');
  if (liveId > 0 && partial) answers[liveId] = partial;
  return { ids, answers };
}

export function rememberStoppedRuns(prev, runIds, answerById = null) {
  const seen = new Set();
  const ids = [];
  const answers = { ...(prev?.answers || {}) };
  const prior = Array.isArray(prev?.ids) ? prev.ids : [];
  const incoming = Array.isArray(runIds) ? runIds : [];
  for (const raw of [...prior, ...incoming]) {
    const id = Number(raw);
    if (!Number.isInteger(id) || id <= 0 || seen.has(id)) continue;
    seen.add(id);
    ids.push(id);
  }
  if (answerById && typeof answerById === 'object') {
    Object.entries(answerById).forEach(([key, value]) => {
      const id = Number(key);
      const text = String(value || '');
      if (!seen.has(id) || !text || answers[id]) return;
      answers[id] = text;
    });
  }
  return { ids, answers };
}

export function isStoppedRun(stopped, runId) {
  const id = Number(runId);
  if (!Number.isInteger(id) || id <= 0) return false;
  return (Array.isArray(stopped?.ids) ? stopped.ids : []).some((item) => Number(item) === id);
}

/** 服务端已经终态的 run 不必再记着。历史里还没有的 id 留着，避免停完又被轮询画回思考。 */
export function pruneStoppedRuns(stopped, runs) {
  const current = Array.isArray(stopped?.ids) ? stopped.ids : [];
  if (!current.length) return stopped || emptyStoppedRuns();
  const list = Array.isArray(runs) ? runs : [];
  const ids = current.filter((raw) => {
    const id = Number(raw);
    const run = list.find((item) => Number(item?.id) === id);
    if (!run) return true;
    const status = String(run.status || '');
    return status === 'running' || status === 'queued';
  });
  if (ids.length === current.length) return stopped;
  const answers = {};
  ids.forEach((id) => {
    if (stopped?.answers?.[id]) answers[id] = stopped.answers[id];
  });
  return { ids, answers };
}

/**
 * 只改展示副本。用户停止后，历史里仍是 running 的回合不再画「正在思考」。
 * 直播里已经打出的半截正文挂到 answer 上，避免一停字就没了。
 */
export function presentRunsForStop(runs, stopped) {
  const list = Array.isArray(runs) ? runs : [];
  const ids = new Set((Array.isArray(stopped?.ids) ? stopped.ids : []).map((id) => Number(id)));
  if (!ids.size) return list;
  const answers = stopped?.answers || {};
  return list.map((run) => {
    const id = Number(run?.id);
    if (!ids.has(id)) return run;
    const status = String(run?.status || '');
    if (status !== 'running' && status !== 'queued') return run;
    const partial = String(answers[id] || '').trim();
    const existing = String(run?.answer || '').trim();
    const next = { ...run, status: 'client_stopped' };
    if (!existing && partial) next.answer = partial;
    return next;
  });
}

export function suppressLiveForStop(live, stopped) {
  if (!live) return null;
  if (isStoppedRun(stopped, live.runId)) return null;
  return live;
}

export function isRecoverableNetworkFailure(err) {
  if (!err) return false;
  if (err.recoverableNetwork || String(err.name || '') === 'TimeoutError') return true;
  return isBrowserFetchFailureMessage(err.message);
}

/**
 * 流失败时给对话区的那一行字。
 * 专家转交和页面主动断开都不显示。超时、断流和浏览器的 Load failed 换成可重试的中文，不把原文铺上去。
 */
export function streamFailureMessage(err, { aborted = false, expert = false } = {}) {
  if (expert) return '';
  // 调用方主动 abort（换 bot、专家转交）不展示。空闲超时是我们自己中止的，仍要给重试文案。
  const timedOut = Boolean(err?.recoverableNetwork) || String(err?.name || '') === 'TimeoutError';
  if (!timedOut && (aborted || String(err?.name || '') === 'AbortError')) return '';
  if (timedOut || isRecoverableNetworkFailure(err)) return NETWORK_UNSTABLE;
  const message = String(err?.message || '').trim();
  if (!message || isBrowserFetchFailureMessage(message)) return NETWORK_UNSTABLE;
  return message;
}

/**
 * 这条流没有正常收完。超时和断流要结束思考；专家转交、调用方 abort、已经 done 的都不算失败。
 * `closed` 表示读流正常返回，但没看到 done。
 */
export function shouldFailOpenTurn({
  sawDone = false,
  aborted = false,
  expert = false,
  timedOut = false,
  closed = false,
  failed = false,
} = {}) {
  if (expert || sawDone) return false;
  if (timedOut || failed) return true;
  if (aborted) return false;
  return Boolean(closed);
}

/** V2 断流后按 3 秒间隔续接的上限。超过后交给重试行，不再无限锁着输入条。 */
export const STREAM_RECONNECT_LIMIT = 8;

// paused / waiting_user 的 WorkTurn 还能续跑，由计划快照重新打开，不算收口。
const UNSETTLED_RUN = new Set(['running', 'queued', 'paused', 'waiting_user']);

function runSettled(run) {
  const status = String(run?.status || '');
  return Boolean(status) && !UNSETTLED_RUN.has(status);
}

/** 这条 live 对应的回合在服务端已经收口（计划终态或历史行不再在飞），不能再算忙。 */
export function liveRunSettled({ live, runs, plan } = {}) {
  const id = Number(live?.runId) || 0;
  if (!id) return false;
  if (isTurnPlanTerminal(plan || live.turnPlan)) return true;
  return runSettled((Array.isArray(runs) ? runs : []).find((run) => Number(run?.id) === id));
}

/**
 * V2 断流后的下一步：`finish` 回合已终态，直接收口；`retry` 继续续接；
 * `give_up` 续接次数用完；`fail` 没有计划（legacy），走原来的重试行。
 */
export function planStreamReconnect({ plan, run, attempts = 0, limit = STREAM_RECONNECT_LIMIT } = {}) {
  if (!plan) return 'fail';
  if (isTurnPlanTerminal(plan) || runSettled(run)) return 'finish';
  if (attempts >= limit) return 'give_up';
  return 'retry';
}

export function inFlightRunIds(runs) {
  const ids = [];
  (Array.isArray(runs) ? runs : []).forEach((run) => {
    const status = String(run?.status || '');
    if (status !== 'running' && status !== 'queued') return;
    const id = Number(run?.id);
    if (Number.isInteger(id) && id > 0 && !ids.includes(id)) ids.push(id);
  });
  return ids;
}

/** 失败收口还在：这些 run 仍是 running/queued，或发送请求根本没拿到 run。 */
export function faultStillOpen(fault, runs) {
  if (!fault) return false;
  const ids = (Array.isArray(fault.runIds) ? fault.runIds : [])
    .map((id) => Number(id))
    .filter((id) => Number.isInteger(id) && id > 0);
  if (!ids.length) return true;
  return ids.some((id) => {
    const run = (Array.isArray(runs) ? runs : []).find((item) => Number(item?.id) === id);
    if (!run) return true;
    const status = String(run.status || '');
    return status === 'running' || status === 'queued';
  });
}

/** 只改展示副本，避免把 client_stalled 写进历史缓存。 */
export function presentRunsForFault(runs, fault) {
  const list = Array.isArray(runs) ? runs : [];
  if (!faultStillOpen(fault, list)) return list;
  const ids = new Set((fault.runIds || []).map((id) => Number(id)));
  if (!ids.size) return list;
  return list.map((run) => {
    if (!ids.has(Number(run?.id))) return run;
    const status = String(run?.status || '');
    if (status !== 'running' && status !== 'queued') return run;
    return { ...run, status: 'client_stalled', error: fault.message || NETWORK_UNSTABLE };
  });
}

/** 卡住的那条 live 不能再把「正在思考」画回去。 */
export function suppressLiveForFault(live, fault, runs) {
  if (!live || !faultStillOpen(fault, runs)) return live || null;
  const ids = (fault.runIds || []).map((id) => Number(id)).filter((id) => id > 0);
  if (!ids.length || ids.includes(Number(live.runId))) return null;
  return live;
}

/**
 * 历史里还没有这条失败回合时（请求没返回 run），补上用户句和重试行。
 * 已经有 retry 行就不再叠一条。
 */
export function ensureTurnFaultRow(items, fault, runs) {
  const list = Array.isArray(items) ? items.slice() : [];
  if (!faultStillOpen(fault, runs)) return list;
  if (!list.some((item) => item?.role === 'retry')) {
    const echo = fault?.echo;
    const text = String(echo?.text || '');
    const images = Array.isArray(echo?.images) ? echo.images : [];
    const files = Array.isArray(echo?.files) ? echo.files : [];
    const hasEcho = Boolean(text || images.length || files.length);
    const echoed = hasEcho && list.some((item) => item?.role === 'user' && item.text === text);
    if (hasEcho && !echoed) {
      const user = { role: 'user', text };
      if (images.length) user.images = images;
      if (files.length) user.files = files;
      list.push(user);
    }
    list.push({ role: 'retry', text: fault?.message || NETWORK_UNSTABLE });
  }
  // 多条卡住的回合只留最后一行重试，避免每个思考行都变成一颗按钮。
  let keptRetry = false;
  const collapsed = [];
  for (let index = list.length - 1; index >= 0; index -= 1) {
    const item = list[index];
    if (item?.role === 'retry') {
      if (keptRetry) continue;
      keptRetry = true;
    }
    collapsed.push(item);
  }
  collapsed.reverse();
  return collapsed;
}

export function isRecoverableStreamError(text) {
  const value = String(text || '').trim();
  if (!value) return false;
  if (value === NETWORK_UNSTABLE || value === STREAM_INTERRUPTED) return true;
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
    notices: [],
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
  stalledRunIds = null,
} = {}) {
  const focused = focusBotId != null && String(focusBotId) !== '';
  const historyMatches = focused && String(historyBotId ?? '') === String(focusBotId);
  const visibleRuns = historyMatches && Array.isArray(runs) ? runs : NO_RUNS;
  const stalled = new Set((Array.isArray(stalledRunIds) ? stalledRunIds : []).map((id) => Number(id)));
  const scoped = liveForFocus(live, focusBotId);
  const running = visibleRuns.some((run) => {
    if (stalled.has(Number(run?.id))) return false;
    const status = String(run?.status || '');
    return status === 'running' || status === 'queued';
  });
  const liveBusy = Boolean(
    scoped
    && !scoped.done
    && !isHandoffExecution(scoped.execution)
    && !stalled.has(Number(scoped.runId))
    && !liveRunSettled({ live: scoped, runs: visibleRuns }),
  );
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
  if (event?.kind === 'turn_plan') {
    // Plan/task versions are a different cursor from answer SSE sequence IDs.
    // A GET snapshot must never advance/drop the answer token cursor.
    const turnPlan = mergeTurnPlan(base.turnPlan, event.plan, { botId: base.botId, runId: base.runId });
    if (turnPlan === base.turnPlan) return base;
    // A paused/waiting transport emits `done`, but the WorkTurn is resumable.
    // Reopen only on a newer authoritative active/queued snapshot, retaining
    // both the answer and its independent cursor across the execution lease.
    const resumed = base.done && ['paused', 'waiting_user'].includes(base.status)
      && ['queued', 'planning', 'running', 'finalizing'].includes(turnPlan.phase);
    return { ...base, turnPlan, ...(resumed ? { done: false, status: 'running' } : {}) };
  }
  if (seq && base.lastSeq && seq <= base.lastSeq) return base;
  const next = {
    ...base,
    steps: Array.isArray(base.steps) ? base.steps.slice() : [],
    taskApprovals: Array.isArray(base.taskApprovals) ? base.taskApprovals.slice() : [],
    notices: Array.isArray(base.notices) ? base.notices.slice() : [],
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
      if (next.turnPlan) return next;
      event.items.forEach((item) => {
        const text = String(item || '').trim();
        if (text) next.steps.push({ step: 'plan', text, partial: false, status: '' });
      });
      return next;
    }
    const raw = String(event.text || '');
    const text = raw.trim();
    if (!text) return next;
    if (event.step === 'notice') {
      if (!next.notices.includes(text)) next.notices.push(text);
      return next;
    }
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
  list_delivery_channels: '查看发送渠道',
  get_user_investment_context: '读取自选与投资偏好',
  list_skills: '查找技能',
  read_skill: '读取技能',
  read_skill_resource: '读取技能资料',
  list_bot_skill_drafts: '查看技能草稿',
  create_skill_draft: '创建技能草稿',
  update_skill_draft: '更新技能草稿',
  submit_skill_review: '提交技能审查',
  send_im_message: '正在发送 IM 消息',
  send_email: '正在发送邮件',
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
  if (!live || !live.runId || isHandoffExecution(live.execution)) return items;
  const run = (Array.isArray(runs) ? runs : []).find(
    (item) => Number(item?.id) === Number(live.runId),
  );
  if (historyHoldsLiveAnswer(run)) return items;
  const list = Array.isArray(items) ? items.slice() : [];
  if (list.length && list[list.length - 1]?.role === 'status') list.pop();
  const shownNotices = new Set(list.filter((item) => item?.role === 'notice').map((item) => item.text));
  (Array.isArray(live.notices) ? live.notices : []).forEach((text) => {
    if (!shownNotices.has(text)) list.push({ role: 'notice', text });
  });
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
    if (live.turnPlan) status.runId = Number(live.runId);
    if (closesFollowUp) status.closesFollowUp = true;
    list.push(status);
  }
  if (live.answer || cards.length) {
    let text = live.answer || '';
    let reader = null;
    let followUp = '';
    if (live.done && text) {
      const split = splitStructured(text, { execution: 'local' });
      text = split.text;
      reader = split.reader;
      followUp = split.followUp || '';
    }
    const bubble = {
      role: 'bot',
      text,
      streaming: Boolean(live.answer) && !live.done,
      ask: null,
      proposal: null,
      reader,
    };
    if (live.turnPlan) bubble.runId = Number(live.runId);
    if (followUp) bubble.followUp = followUp;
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
