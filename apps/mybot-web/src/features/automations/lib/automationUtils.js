/** 自动化页：计划映射 / prompt 展示 / 状态与时间格式（纯函数，供页面与 node:test）。 */

import { formatUserTime } from './time.js';

export const PLAN_OPTIONS = [
  { value: 'repeat', label: '重复执行', labelKey: 'automations.repeat' },
  { value: 'once', label: '单次执行', labelKey: 'automations.once' },
  { value: 'manual', label: '不自动执行', labelKey: 'automations.manual' },
];

export const FREQ_OPTIONS = [
  { value: 'daily', label: '每天', labelKey: 'automations.daily' },
  { value: 'weekly', label: '每周', labelKey: 'automations.weekly' },
  { value: '30m', label: '每 30 分钟', labelKey: 'automations.every30m' },
  { value: 'hourly', label: '每小时', labelKey: 'automations.hourly' },
  { value: 'custom', label: '自定义', labelKey: 'automations.custom' },
];

export const WEEKDAYS = [
  { value: '1', label: '周一', labelKey: 'automations.mon' },
  { value: '2', label: '周二', labelKey: 'automations.tue' },
  { value: '3', label: '周三', labelKey: 'automations.wed' },
  { value: '4', label: '周四', labelKey: 'automations.thu' },
  { value: '5', label: '周五', labelKey: 'automations.fri' },
  { value: '6', label: '周六', labelKey: 'automations.sat' },
  { value: '0', label: '周日', labelKey: 'automations.sun' },
];

export const PROMPT_SECTIONS = [
  { key: 'goal', title: '目标' },
  { key: 'content', title: '任务内容' },
  { key: 'check', title: '自检方式' },
  { key: 'output', title: '输出约束' },
];

export const RUNS_PAGE_SIZE = 20;
export const DEFAULT_TZ = 'Asia/Shanghai';

/** 立即执行成功后轮询执行结果：3s 起每 5s，最多 10 次 */
export const MANUAL_RUN_POLL = {
  initialDelayMs: 3000,
  intervalMs: 5000,
  maxTimes: 60, // 60×5s≈5 分钟，覆盖长执行（agent 多轮取数可达 100s+，超时兜底 180s）
};

/** 列表存在 building 任务时的刷新间隔 */
export const BUILDING_POLL_INTERVAL_MS = 5000;

export function isBuilding(row) {
  return String(row?.status || '').toLowerCase() === 'building';
}

export function isBuildFailed(row) {
  return String(row?.status || '').toLowerCase() === 'failed';
}

export function canOpenAutomationDetail(row) {
  return !isBuilding(row);
}

export function canMutateAutomation(row) {
  return !isBuilding(row);
}

export function canRunAutomation(row) {
  // 构建中/构建失败/正在执行中均不可手动触发
  return !isBuilding(row) && !isBuildFailed(row) && !row?.executing;
}

export function canRebuildAutomation(row) {
  return isBuildFailed(row);
}

export function hasBuildingTasks(rows) {
  return (Array.isArray(rows) ? rows : []).some(isBuilding);
}

export function hasExecutingTasks(rows) {
  return (Array.isArray(rows) ? rows : []).some((row) => row?.executing);
}

export function hasNotifyChannel(row) {
  if (typeof row?.notify_configured === 'boolean') return row.notify_configured;
  return Boolean(String(row?.notify_channel || '').trim());
}

export function creatorInferredSymbols(row) {
  const direct = row?.creator_inferred_symbols;
  const raw = direct && typeof direct === 'object'
    ? direct
    : row?.definition?.creator_inferred_symbols;
  if (!raw || typeof raw !== 'object') return null;
  const symbols = Array.isArray(raw.symbols)
    ? raw.symbols.map((item) => String(item).trim()).filter(Boolean)
    : [];
  if (!symbols.length) return null;
  const pending = Array.isArray(raw.pending_symbols)
    ? raw.pending_symbols.map((item) => String(item).trim()).filter(Boolean)
    : (raw.status === 'confirmed' ? [] : symbols);
  return {
    symbols,
    pendingSymbols: pending,
    confidence: Number(raw.confidence) || 0,
    status: pending.length ? 'pending_confirmation' : 'confirmed',
  };
}

const HEADING_TO_KEY = {
  目标: 'goal',
  任务内容: 'content',
  内容: 'content',
  自检方式: 'check',
  自检: 'check',
  输出约束: 'output',
  输出: 'output',
  约束: 'output',
};

export function splitTime(time) {
  const parts = String(time || '08:30').split(':');
  const hh = String(Math.min(23, Math.max(0, Number(parts[0]) || 0))).padStart(2, '0');
  const mm = String(Math.min(59, Math.max(0, Number(parts[1]) || 0))).padStart(2, '0');
  return { hh, mm };
}

export function toSchedule(planType, freq, time, weekdays, cronExpr) {
  if (planType === 'manual') {
    return { schedule_type: 'none', schedule_value: '', plan_type: 'manual' };
  }
  const { hh, mm } = splitTime(time);
  if (planType === 'once') {
    return { schedule_type: 'daily', schedule_value: `${hh}:${mm}`, plan_type: 'once' };
  }
  if (freq === '30m') return { schedule_type: 'interval', schedule_value: '30m' };
  if (freq === 'hourly') return { schedule_type: 'interval', schedule_value: '1h' };
  if (freq === 'weekly') {
    const days = weekdays && weekdays.length ? weekdays : ['1'];
    return { schedule_type: 'cron', schedule_value: `${Number(mm)} ${Number(hh)} * * ${days.join(',')}` };
  }
  if (freq === 'custom') {
    const expr = String(cronExpr || '').trim() || '0 8 * * *';
    return { schedule_type: 'cron', schedule_value: expr };
  }
  return { schedule_type: 'daily', schedule_value: `${hh}:${mm}` };
}

export function fromSchedule(scheduleType, scheduleValue) {
  const type = String(scheduleType || 'daily');
  const value = String(scheduleValue || '18:00');
  const base = {
    planType: 'repeat',
    freq: 'daily',
    time: '18:00',
    weekdays: ['1'],
    cronExpr: '0 8 * * *',
  };
  if (type === 'none') return { ...base, planType: 'manual' };
  if (type === 'interval') {
    if (value === '30m') return { ...base, freq: '30m' };
    if (value === '1h') return { ...base, freq: 'hourly' };
    return { ...base, freq: 'custom', cronExpr: value };
  }
  if (type === 'cron') {
    const m = value.trim().match(/^(\d{1,2})\s+(\d{1,2})\s+\*\s+\*\s+([0-6](?:,[0-6])*)$/);
    if (m) {
      const mm = String(m[1]).padStart(2, '0');
      const hh = String(m[2]).padStart(2, '0');
      return {
        ...base,
        freq: 'weekly',
        time: `${hh}:${mm}`,
        weekdays: m[3].split(','),
        cronExpr: value,
      };
    }
    return { ...base, freq: 'custom', cronExpr: value };
  }
  const { hh, mm } = splitTime(value);
  return { ...base, freq: 'daily', time: `${hh}:${mm}` };
}

export function scheduleText(row = {}, translateLabel) {
  const tr = translateLabel || ((key, values) => {
    if (key === 'automations.manualSchedule') return '不自动执行';
    if (key === 'automations.every30mSchedule') return `每 30 分钟 · ${values.timezone}`;
    if (key === 'automations.everyHourSchedule') return `每小时 · ${values.timezone}`;
    if (key === 'automations.everySchedule') return `每 ${values.value || '—'} · ${values.timezone}`;
    if (key === 'automations.dailySchedule') return `每天 ${values.value || '—'} · ${values.timezone}`;
    return `cron ${values.value || '—'} · ${values.timezone}`;
  });
  const tz = row.timezone || DEFAULT_TZ;
  const type = row.schedule_type;
  const value = row.schedule_value;
  if (type === 'none') return tr('automations.manualSchedule');
  if (type === 'interval') {
    if (value === '30m') return tr('automations.every30mSchedule', { timezone: tz });
    if (value === '1h') return tr('automations.everyHourSchedule', { timezone: tz });
    return tr('automations.everySchedule', { value, timezone: tz });
  }
  if (type === 'daily') return tr('automations.dailySchedule', { value, timezone: tz });
  if (type === 'cron') return tr('automations.cronSchedule', { value, timezone: tz });
  if (!type && !value) return `— · ${tz}`;
  return `${type || ''} ${value || ''} · ${tz}`.trim();
}

export function parsePromptSections(prompt) {
  const raw = String(prompt || '');
  const empty = { goal: '', content: '', check: '', output: '', raw, hasSections: false };
  const text = raw.trim();
  if (!text) return empty;

  const headingRe = /(?:^|\n)\s*(?:#{1,3}\s*|【|\[|\*\*)?(目标|任务内容|自检方式|输出约束|内容|自检|输出|约束)(?:】|\]|\*\*)?\s*[:：]?\s*/g;
  const matches = [];
  let m;
  while ((m = headingRe.exec(text))) {
    matches.push({ title: m[1], start: m.index, end: m.index + m[0].length });
  }
  if (matches.length < 2) return { ...empty, content: text, raw: text };

  const result = { goal: '', content: '', check: '', output: '', raw: text, hasSections: true };
  for (let i = 0; i < matches.length; i += 1) {
    const key = HEADING_TO_KEY[matches[i].title];
    const from = matches[i].end;
    const to = i + 1 < matches.length ? matches[i + 1].start : text.length;
    if (key) result[key] = text.slice(from, to).trim();
  }
  return result;
}

export function joinPromptSections(sections = {}) {
  return [
    `【目标】\n${sections.goal || ''}`.trimEnd(),
    `【任务内容】\n${sections.content || ''}`.trimEnd(),
    `【自检方式】\n${sections.check || ''}`.trimEnd(),
    `【输出约束】\n${sections.output || ''}`.trimEnd(),
  ].join('\n\n').trim();
}

/** 查看态用：整段 prompt，不按标题拆字段。prompt 空则回退 description。 */
export function displayPromptText(prompt, description) {
  const text = String(prompt || '').trim();
  if (text) return text;
  return String(description || '').trim();
}

export function promptBlocks(prompt, description) {
  const text = displayPromptText(prompt, description);
  return text ? [{ key: 'prompt', title: '任务提示词', text }] : [];
}

export function emptyPromptSections() {
  return { goal: '', content: '', check: '', output: '' };
}

export function formatRunTime(iso, timezone = 'Asia/Shanghai') {
  return formatUserTime(iso, { timezone, style: 'runtime' }) || '—';
}

export function isPaused(row) {
  if (!row) return true;
  if (row.status === 'paused' || row.status === 'rejected' || row.status === 'completed') return true;
  if (row.enabled === false) return true;
  return false;
}

export function isInsufficientPointsTask(row) {
  return String(row?.latest_run_status || '').toLowerCase() === 'insufficient_points';
}

/** 进行中、构建态、暂停、待批准仍保留原徽章；其余活跃任务改标积分不足。 */
export function showsInsufficientPointsBadge(row) {
  if (!isInsufficientPointsTask(row)) return false;
  if (isBuilding(row) || isBuildFailed(row) || row?.executing) return false;
  if (row?.status === 'pending_approval') return false;
  if (isPaused(row)) return false;
  return true;
}

export function insufficientPointsCardCopy(row, translateLabel) {
  const error = String(row?.latest_run_error || '').trim();
  const label = translateLabel
    ? translateLabel('automations.insufficientPoints')
    : '积分不足';
  const hint = translateLabel
    ? translateLabel('automations.insufficientPointsHint')
    : '本次没有执行，也没有扣费。请充值后再试。';
  const detail = error || hint;
  if (showsInsufficientPointsBadge(row) || detail.startsWith(label)) return detail;
  return `${label}：${detail}`;
}

export function taskStatusLabel(row, translateLabel) {
  const labels = translateLabel ? {
    paused: translateLabel('automations.paused'), building: translateLabel('chat.statusBuilding'), failed: translateLabel('automations.failed'),
    executing: translateLabel('automations.executing'), pending: translateLabel('chat.statusPending'), checking: translateLabel('automations.checking'),
    insufficientPoints: translateLabel('automations.insufficientPoints'),
  } : {
    paused: '已暂停', building: '创建中', failed: '构建失败', executing: '执行中', pending: '待批准', checking: '检测中',
    insufficientPoints: '积分不足',
  };
  if (!row) return labels.paused;
  if (isBuilding(row)) return labels.building;
  if (isBuildFailed(row)) return labels.failed;
  if (row.executing) return labels.executing;
  if (showsInsufficientPointsBadge(row)) return labels.insufficientPoints;
  if (row.status === 'pending_approval') return labels.pending;
  if (row.status === 'running') return labels.checking;
  if (isPaused(row)) return labels.paused;
  return labels.checking;
}

/** running | paused | pending | building | failed | warning */
export function taskStatusTone(row) {
  if (isBuilding(row)) return 'building';
  if (isBuildFailed(row)) return 'failed';
  if (row?.executing) return 'running';
  if (showsInsufficientPointsBadge(row)) return 'warning';
  if (row?.status === 'pending_approval') return 'pending';
  if (row?.status === 'running') return 'running';
  if (isPaused(row)) return 'paused';
  return 'running';
}

export function isFinishedRunStatus(status) {
  const tone = runStatusTone(status);
  return (
    tone === 'success'
    || tone === 'failed'
    || tone === 'waiting'
    || tone === 'confirmed'
    || tone === 'silent'
    || tone === 'warning'
  );
}

export function hasNewFinishedRun(runs, taskId, knownIds) {
  const known = knownIds instanceof Set ? knownIds : new Set(knownIds || []);
  return (Array.isArray(runs) ? runs : []).some((r) => {
    if (Number(r?.task_id) !== Number(taskId)) return false;
    if (known.has(r.id)) return false;
    return isFinishedRunStatus(r.status);
  });
}

export function shouldStopManualRunPoll({
  runs,
  taskId,
  knownIds,
  count,
  maxTimes = MANUAL_RUN_POLL.maxTimes,
} = {}) {
  if (Number(count) >= Number(maxTimes)) return true;
  return hasNewFinishedRun(runs, taskId, knownIds);
}

export function withExecutingFlag(row, executingIds) {
  if (!row) return row;
  const hit = executingIds && (typeof executingIds.has === 'function'
    ? executingIds.has(row.id)
    : Array.isArray(executingIds) && executingIds.includes(row.id));
  return hit ? { ...row, executing: true } : row;
}

/** Prefer additive outcome semantics for completed reports; legacy rows fall back. */
export function runEffectiveStatus(run) {
  if (!run || typeof run !== 'object') return run;
  return run.outcome_status || run.status;
}

/** success | warning | failed | running | waiting | confirmed | silent | muted */
export function runStatusTone(status) {
  const s = String(status || '').toLowerCase();
  if (s === 'success' || s === 'succeeded' || s === 'ok' || s === 'partial') return 'success';
  if (s === 'emergency') return 'failed';
  if (s === 'failed' || s === 'error' || s === 'fail') return 'failed';
  if (s === 'waiting_user' || s === 'waiting_proposal') return 'waiting';
  if (s === 'confirmed') return 'confirmed';
  if (s === 'silent' || s === 'no_hit' || s === 'nohit') return 'silent';
  if (s === 'insufficient_points') return 'warning';
  if (s === 'running' || s === 'pending') return 'running';
  return 'muted';
}

export function runStatusLabel(status, translateLabel) {
  const s = String(status || '').toLowerCase();
  if (translateLabel) {
    if (s === 'waiting_user') return translateLabel('automations.waitingConfirm');
    if (s === 'waiting_proposal') return translateLabel('chat.statusPending');
    if (s === 'confirmed') return translateLabel('automations.confirmed');
    if (s === 'silent' || s === 'no_hit' || s === 'nohit') {
      return translateLabel('automations.noHit') || translateLabel('automations.silent');
    }
    if (s === 'partial') return translateLabel('automations.partial');
    if (s === 'emergency') return translateLabel('automations.emergency');
    if (s === 'insufficient_points') return translateLabel('automations.insufficientPoints');
    const tone = runStatusTone(status);
    if (tone === 'success') return translateLabel('automations.success');
    if (tone === 'failed') return translateLabel('automations.failure');
    if (tone === 'running') return translateLabel('automations.running');
    return status || '—';
  }
  if (s === 'waiting_user') return '待确认';
  if (s === 'waiting_proposal') return '待批准';
  if (s === 'confirmed') return '已确认';
  if (s === 'silent' || s === 'no_hit' || s === 'nohit') return '未命中';
  if (s === 'partial') return '完成';
  if (s === 'emergency') return '紧急成稿';
  if (s === 'insufficient_points') return '积分不足';
  const tone = runStatusTone(status);
  if (tone === 'success') return '成功';
  if (tone === 'failed') return '失败';
  if (tone === 'running') return '运行中';
  return status || '—';
}

export function isWaitingUser(runOrStatus) {
  const s = typeof runOrStatus === 'object' && runOrStatus != null
    ? runOrStatus.status
    : runOrStatus;
  return String(s || '').toLowerCase() === 'waiting_user';
}

export function isWaitingProposal(runOrStatus) {
  const s = typeof runOrStatus === 'object' && runOrStatus != null
    ? runOrStatus.status
    : runOrStatus;
  return String(s || '').toLowerCase() === 'waiting_proposal';
}

/** GET /runs 行上的 proposal：null 或任务配置摘要 */
export function normalizeRunProposal(run) {
  const proposal = run?.proposal;
  if (!proposal || typeof proposal !== 'object') return null;
  const symbols = Array.isArray(proposal.symbols)
    ? proposal.symbols.map((s) => String(s).trim()).filter(Boolean)
    : [];
  return {
    name: String(proposal.name || '').trim(),
    task_type: String(proposal.task_type || '').trim(),
    schedule_type: String(proposal.schedule_type || '').trim(),
    schedule_value: String(proposal.schedule_value || '').trim(),
    description: String(proposal.description || '').trim(),
    symbols,
    timezone: String(proposal.timezone || DEFAULT_TZ).trim() || DEFAULT_TZ,
  };
}

export function buildProposalPayload(action) {
  return { action: action === 'ignore' ? 'ignore' : 'apply' };
}

export function proposalSuccessToast(action, applied, translateLabel) {
  if (translateLabel) {
    if (action === 'ignore') return translateLabel('automationProposal.ignored');
    if (applied === 'created') return translateLabel('automationProposal.appliedCreated');
    return translateLabel('automationProposal.appliedUpdated');
  }
  if (action === 'ignore') return '已忽略';
  if (applied === 'created') return '已采纳，任务已按提案创建';
  return '已采纳，任务已按提案更新';
}

export function truncateProposalDesc(text, maxChars = 220) {
  const raw = String(text || '').trim();
  if (!raw) return '';
  const lines = raw.split(/\r?\n/).filter((line) => line.trim()).slice(0, 4);
  const clipped = lines.join('\n');
  if (clipped.length <= maxChars) return clipped;
  return `${clipped.slice(0, maxChars).trimEnd()}…`;
}

/** GET /runs 行上的 pending：null 或 {question, choices, allow_custom} */
export function normalizeRunPending(run) {
  const pending = run?.pending;
  if (!pending || typeof pending !== 'object') return null;
  const question = String(pending.question || '').trim();
  const choices = Array.isArray(pending.choices)
    ? pending.choices.map((c) => String(c)).filter(Boolean)
    : [];
  return {
    question,
    choices,
    allow_custom: Boolean(pending.allow_custom),
  };
}

export function buildConfirmPayload(answer, rerun) {
  return {
    answer: String(answer || '').trim(),
    rerun: Boolean(rerun),
  };
}

export function confirmSuccessToast(rerun, skipReason, translateLabel) {
  if (translateLabel) {
    if (rerun) {
      return skipReason
        ? translateLabel('automationConfirm.confirmedWithoutRerun', { reason: skipReason })
        : translateLabel('automationConfirm.confirmedAndRerunning');
    }
    return translateLabel('automationConfirm.confirmed');
  }
  if (rerun) {
    const extra = skipReason ? `（${skipReason}）` : '。新执行结果将出现在列表';
    return `已确认，任务重新运行中${extra}`;
  }
  return '已确认';
}

/**
 * 移除产物正文中的 ask_user JSON（裸块或 ``` / ```json 围栏）。
 * 只删匹配块，其它 JSON / 围栏原样保留。
 */
export function stripAskUserBlock(content) {
  const raw = String(content ?? '');
  if (!raw) return raw;
  const fencedRe = /```[\w]*[ \t]*\r?\n[\s\S]*?```/g;
  let next = raw.replace(fencedRe, (block) => (
    /["']ask_user["']/.test(block) ? '' : block
  ));
  next = next.replace(/\{\s*"ask_user"\s*:\s*\{[\s\S]*?\}\s*\}/g, '');
  return next.replace(/[ \t]+$/gm, '').replace(/\n{3,}/g, '\n\n').replace(/\s+$/, '');
}

/** 移除产物正文中的 proposal JSON（裸块或围栏），与 stripAskUserBlock 同规则。 */
export function stripProposalBlock(content) {
  const raw = String(content ?? '');
  if (!raw) return raw;
  const fencedRe = /```[\w]*[ \t]*\r?\n[\s\S]*?```/g;
  let next = raw.replace(fencedRe, (block) => (
    /["']proposal["']/.test(block) ? '' : block
  ));
  next = next.replace(/\{\s*"proposal"\s*:\s*\{[\s\S]*?\}\s*\}/g, '');
  return next.replace(/[ \t]+$/gm, '').replace(/\n{3,}/g, '\n\n').replace(/\s+$/, '');
}

/** 产物路径 basename，用作 lookup 的 output_name。 */
export function artifactOutputName(path) {
  const parts = String(path || '').split(/[/\\]/).filter(Boolean);
  return parts[parts.length - 1] || '';
}

export const SUPPLEMENT_MAX_LEN = 1000;

export function buildSupplementPayload(content, rerun) {
  return {
    content: String(content || '').trim().slice(0, SUPPLEMENT_MAX_LEN),
    rerun: Boolean(rerun),
  };
}

export function supplementSuccessToast(rerun, skipReason, translateLabel) {
  if (translateLabel) {
    if (rerun) {
      return skipReason
        ? translateLabel('automationSupplement.running')
        : translateLabel('automationSupplement.supplementedAndRerunning');
    }
    return translateLabel('automationSupplement.supplemented');
  }
  if (rerun) {
    if (skipReason) return '任务运行中，稍后可查看';
    return '已补充，任务重新运行中。新执行结果将出现在列表';
  }
  return '已补充';
}

export function templateBadge(taskType) {
  const m = String(taskType || '').match(/^(W\d+)/i);
  if (m) return m[1].toUpperCase();
  return '';
}

export function taskTypeLabel(taskType, translateLabel) {
  const type = String(taskType || '').trim();
  if (!type) return '—';
  if (type.toUpperCase() === 'CUSTOM') {
    return translateLabel ? translateLabel('automations.taskTypeCustom') : '自定义';
  }
  return type;
}

export function runsPageOffset(page, pageSize = RUNS_PAGE_SIZE) {
  const p = Math.max(0, Number(page) || 0);
  const size = Math.max(1, Number(pageSize) || RUNS_PAGE_SIZE);
  return { limit: size, offset: p * size };
}

export function normalizeAutomationList(data) {
  if (Array.isArray(data)) return data;
  if (data && Array.isArray(data.items)) return data.items;
  return [];
}

export function normalizeRunsPayload(data) {
  const runs = Array.isArray(data?.runs) ? data.runs : Array.isArray(data) ? data : [];
  const total = Number.isFinite(Number(data?.total)) ? Number(data.total) : runs.length;
  return { runs, total };
}

/** 优先快照 task_name，兼容旧字段 name；都空则视为任务已删。 */
export function runTaskDisplayName(run, translateLabel) {
  const name = String(run?.task_name ?? run?.name ?? '').trim();
  return name || (translateLabel ? translateLabel('automations.deletedTask') : '已删除任务');
}

export function isConflictError(err) {
  return Number(err?.status) === 409;
}

const BUILD_ERROR_FALLBACK = {
  'automations.buildErrorModelNotConfigured': '模型尚未配置，暂时无法生成任务。请稍后重试。',
  'automations.buildErrorModelUnavailable': '模型服务暂时不可用，请稍后重试。',
  'automations.buildErrorTimeout': '构建超时，请稍后重试。',
  'automations.buildErrorDataSource': '行情数据暂时不可用，请稍后重试。',
  'automations.buildErrorPlan': '任务方案未能生成，可点「重建」再试。',
  'automations.buildErrorGeneric': '任务构建失败，请稍后重试。',
};

/** 构建失败原因：异常栈/状态码转成人话；无法识别则原文返回。 */
export function humanizeRejectedReason(reason, translateLabel) {
  const raw = String(reason || '').trim();
  if (!raw) return '';
  const lower = raw.toLowerCase();
  const label = (key) => (
    translateLabel ? translateLabel(key) : BUILD_ERROR_FALLBACK[key]
  );
  if (/api[_ ]?key|未配置/.test(lower)) {
    return label('automations.buildErrorModelNotConfigured');
  }
  if (/llmerror|模型/.test(lower) && /503|unavailable|timeout|超时/.test(lower)) {
    return label('automations.buildErrorModelUnavailable');
  }
  if (/^[A-Za-z]*Error\b/.test(raw) && /llm|model|flash|gpt|deepseek/.test(lower)) {
    return label('automations.buildErrorModelUnavailable');
  }
  if (/timeout|超时/.test(lower)) {
    return label('automations.buildErrorTimeout');
  }
  if (/connection refused|econnrefused|数据源不可用|fetch_quote/.test(lower)) {
    return label('automations.buildErrorDataSource');
  }
  if (/任务包规划失败/.test(raw)) {
    return label('automations.buildErrorPlan');
  }
  if (/^[A-Za-z]+Error\b/.test(raw) || /traceback|exception/.test(lower)) {
    return label('automations.buildErrorGeneric');
  }
  return raw;
}
