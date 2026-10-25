const SCHEDULE_TYPES = new Set(['cron', 'interval', 'daily']);
const CONFIRM_REPLIES = new Set(['确认', '批准', '同意', '好的', '开始']);
const CANCEL_REPLIES = new Set(['取消', '拒绝', '忽略', '不要']);

export function extractJsonObject(text, start) {
  if (start < 0 || text[start] !== '{') return '';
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

function stripJsonBlock(text, start, blob) {
  let before = text.slice(0, start);
  let after = text.slice(start + blob.length);
  before = before.replace(/```(?:json)?[ \t]*\r?\n?$/i, '');
  after = after.replace(/^[ \t]*\r?\n?```(?:\w*)?[ \t]*/i, '');
  return `${before}${after}`.replace(/[ \t]+$/gm, '').replace(/\n{3,}/g, '\n\n').trim();
}

function lastMarkedObject(text, marker) {
  const raw = String(text || '');
  const idx = raw.lastIndexOf(marker);
  if (idx < 0) return null;
  const start = raw.lastIndexOf('{', idx);
  if (start < 0) return null;
  const blob = extractJsonObject(raw, start);
  if (!blob) return null;
  try {
    return { start, blob, parsed: JSON.parse(blob) };
  } catch {
    return null;
  }
}

export function splitAskUser(raw) {
  const text = String(raw || '');
  const found = lastMarkedObject(text, '"ask_user"');
  if (!found) return { text: text.trim(), ask: null };
  const payload = found.parsed && found.parsed.ask_user;
  if (!payload || !payload.question) return { text: text.trim(), ask: null };
  const choices = Array.isArray(payload.choices)
    ? payload.choices.map((item) => String(item))
    : [];
  return {
    text: stripJsonBlock(text, found.start, found.blob),
    ask: { question: String(payload.question), choices },
  };
}

export function extractProposal(raw) {
  const found = lastMarkedObject(String(raw || ''), '"proposal"');
  if (!found) return null;
  const payload = found.parsed && found.parsed.proposal;
  return normalizeProposal(payload, null, '');
}

export function normalizeProposal(payload, proposalId, status) {
  if (!payload || typeof payload !== 'object') return null;
  const name = String(payload.name || '').trim();
  const taskType = String(payload.task_type || '').trim();
  const scheduleType = String(payload.schedule_type || '').trim();
  const scheduleValue = String(payload.schedule_value || '').trim();
  if (!name || !taskType || !SCHEDULE_TYPES.has(scheduleType) || !scheduleValue) {
    return null;
  }
  const symbols = Array.isArray(payload.symbols)
    ? payload.symbols.map((item) => String(item).trim()).filter(Boolean)
    : [];
  const id = proposalId ?? payload.id ?? payload.proposal_id ?? null;
  return {
    id: id == null || id === '' ? null : id,
    name: name.slice(0, 128),
    task_type: taskType.slice(0, 64),
    schedule_type: scheduleType,
    schedule_value: scheduleValue.slice(0, 256),
    description: String(payload.description || '').trim().slice(0, 2000),
    symbols: symbols.slice(0, 200),
    timezone: String(payload.timezone || 'Asia/Shanghai').trim() || 'Asia/Shanghai',
    status: String(status || payload.status || 'pending_approval'),
    rejected_reason: String(payload.rejected_reason || '').trim(),
  };
}

export function proposalStatusHint({ status, selected, rejectedReason } = {}) {
  const value = String(status || '').toLowerCase();
  if (selected === '取消' || value === 'rejected' || value === 'ignored') {
    return '已取消';
  }
  if (value === 'failed') {
    const reason = String(rejectedReason || '').trim();
    const short = reason ? `：${reason.slice(0, 80)}` : '';
    return `创建失败${short}。可稍后重试确认，或在自动化列表重新构建`;
  }
  if (value === 'active') return '任务已创建并启动';
  return '已确认，任务开始创建';
}

export function buildingProposalIds(state) {
  return Object.values(state || {})
    .filter((item) => item?.id != null && String(item.status || '').toLowerCase() === 'building')
    .map((item) => Number(item.id))
    .filter((id) => Number.isFinite(id));
}

export function splitStructured(raw, run = null) {
  const askSplit = splitAskUser(raw);
  const fromRun = normalizeProposal(run?.proposal, run?.proposal_id, run?.proposal_status);
  const found = lastMarkedObject(askSplit.text, '"proposal"');
  const fromText = found ? normalizeProposal(found.parsed && found.parsed.proposal) : null;
  const proposal = fromRun || fromText;
  const text = fromText && found
    ? stripJsonBlock(askSplit.text, found.start, found.blob)
    : askSplit.text;
  return { text, ask: askSplit.ask, proposal };
}

export function formatScheduleLabel(proposal = {}) {
  const type = String(proposal.schedule_type || '').trim();
  const value = String(proposal.schedule_value || '').trim();
  const tz = proposal.timezone || 'Asia/Shanghai';
  if (!type || !value) return '';
  if (type === 'interval') return `每 ${value} · ${tz}`;
  if (type === 'daily' || (type === 'cron' && /^\d{1,2}:\d{2}$/.test(value))) {
    return `每天 ${value} · ${tz}`;
  }
  return `${type} ${value} · ${tz}`;
}

export function proposalReply(text) {
  const value = String(text || '').trim();
  if (CONFIRM_REPLIES.has(value)) return 'confirm';
  if (CANCEL_REPLIES.has(value)) return 'cancel';
  return '';
}

export function proposalCreatePayload(proposal) {
  return {
    name: proposal.name,
    description: proposal.description || '',
    task_type: proposal.task_type,
    schedule_type: proposal.schedule_type,
    schedule_value: proposal.schedule_value,
    symbols: Array.isArray(proposal.symbols) ? proposal.symbols : [],
    timezone: proposal.timezone || 'Asia/Shanghai',
    enabled: false,
    status: 'pending_approval',
    proposal: {
      name: proposal.name,
      task_type: proposal.task_type,
      schedule_type: proposal.schedule_type,
      schedule_value: proposal.schedule_value,
      description: proposal.description || '',
      symbols: Array.isArray(proposal.symbols) ? proposal.symbols : [],
      timezone: proposal.timezone || 'Asia/Shanghai',
    },
  };
}

function proposalResolved(status) {
  const value = String(status || '').toLowerCase();
  if (!value || value === 'pending_approval') return '';
  if (value === 'rejected' || value === 'ignored') return 'cancel';
  return 'confirm';
}

export function itemsForRun(run) {
  const user = { role: 'user', text: String(run?.user_message || '') };
  const status = String(run?.status || '');
  if (status === 'running' || status === 'queued') {
    return [user, { role: 'status', text: '正在思考' }];
  }
  const answer = String(run?.answer || '').trim();
  if (answer) {
    const split = splitStructured(answer, run);
    return [user, {
      role: 'bot',
      text: split.text,
      ask: split.ask,
      proposal: split.proposal,
    }];
  }
  if (status === 'failed') {
    return [user, {
      role: 'bot',
      text: String(run?.error || '这次没有完成。'),
      ask: null,
      proposal: null,
    }];
  }
  return [user];
}

function markBlock(item, laterUser, laterUserText) {
  const next = { ...item };
  if (item.ask) {
    next.askAnswered = laterUser;
    next.askChoice = laterUser ? laterUserText : '';
  }
  if (item.proposal) {
    const fromStatus = proposalResolved(item.proposal.status);
    const fromReply = laterUser ? proposalReply(laterUserText) : '';
    const resolved = fromStatus || fromReply;
    next.proposalAnswered = Boolean(resolved);
    next.proposalChoice = resolved === 'cancel' ? '取消' : resolved === 'confirm' ? '确认' : '';
  }
  return next;
}

export function threadItems(runs) {
  const items = (Array.isArray(runs) ? runs : []).flatMap(itemsForRun);
  let laterUser = false;
  let laterUserText = '';
  for (let i = items.length - 1; i >= 0; i -= 1) {
    const item = items[i];
    if (item.role === 'user') {
      laterUser = true;
      laterUserText = item.text;
    } else if (item.role === 'bot' && (item.ask || item.proposal)) {
      items[i] = markBlock(item, laterUser, laterUserText);
    }
  }
  return items;
}

export function applyPendingChoice(items, pendingText) {
  const choice = String(pendingText || '').trim();
  if (!choice || !Array.isArray(items)) return items;
  const reply = proposalReply(choice);
  const next = items.slice();
  for (let i = next.length - 1; i >= 0; i -= 1) {
    const item = next[i];
    if (item.role !== 'bot') continue;
    if (item.proposal && !item.proposalAnswered && (reply || !item.ask)) {
      next[i] = {
        ...item,
        proposalAnswered: true,
        proposalChoice: reply === 'cancel' ? '取消' : '确认',
      };
      if (!item.ask) break;
    }
    if (item.ask && !item.askAnswered) {
      next[i] = { ...next[i], askAnswered: true, askChoice: choice };
      break;
    }
    if (item.proposal && !item.proposalAnswered) break;
  }
  return next;
}

export function lastOpenProposal(items) {
  const list = Array.isArray(items) ? items : [];
  for (let i = list.length - 1; i >= 0; i -= 1) {
    const item = list[i];
    if (item?.role === 'bot' && item.proposal && !item.proposalAnswered) return item;
  }
  return null;
}
