export const SHARE_SUMMARY_MAX = 60;

export function summarizeTurn(text, maxLen = SHARE_SUMMARY_MAX) {
  const raw = String(text ?? '').replace(/\s+/g, ' ').trim();
  if (!raw) return '';
  const chars = Array.from(raw);
  if (chars.length <= maxLen) return raw;
  return chars.slice(0, maxLen).join('');
}

export function messageIdOf(message) {
  if (!message || typeof message !== 'object') return '';
  const id = message.id ?? message.message_id;
  return id == null || id === '' ? '' : String(id);
}

export function messageTimeOf(message) {
  if (!message || typeof message !== 'object') return null;
  return message.created_at || message.timestamp || message.time || message.createdAt || null;
}

function emptyTurn(index) {
  return {
    index,
    user: null,
    messages: [],
    summary: '',
    createdAt: null,
    messageIds: [],
    messageCount: 0,
  };
}

function pushMessage(turn, message) {
  if (!message) return;
  turn.messages.push(message);
  const id = messageIdOf(message);
  if (id && !turn.messageIds.includes(id)) turn.messageIds.push(id);
  if (!turn.createdAt) turn.createdAt = messageTimeOf(message);
  turn.messageCount = turn.messages.length;
}

/**
 * 一条用户消息视为一轮；其后连续的 assistant 消息并入同一轮。
 * 开头孤立的 assistant 消息单独成一轮（摘要为空）。
 */
export function groupMessagesIntoTurns(messages) {
  if (!Array.isArray(messages) || messages.length === 0) return [];
  const turns = [];
  let current = null;

  messages.forEach((message) => {
    if (!message || typeof message !== 'object') return;
    if (message.role === 'user') {
      current = emptyTurn(turns.length + 1);
      current.user = message;
      current.summary = summarizeTurn(message.content);
      current.createdAt = messageTimeOf(message);
      pushMessage(current, message);
      turns.push(current);
      return;
    }
    if (!current) {
      current = emptyTurn(turns.length + 1);
      turns.push(current);
    }
    pushMessage(current, message);
  });

  return turns;
}

export function collectMessageIds(turns, selectedIndexes) {
  const selected = new Set(
    (Array.isArray(selectedIndexes) ? selectedIndexes : []).map((value) => Number(value)),
  );
  const ids = [];
  (Array.isArray(turns) ? turns : []).forEach((turn) => {
    if (!selected.has(Number(turn?.index))) return;
    (turn?.messageIds || []).forEach((id) => {
      if (id && !ids.includes(id)) ids.push(id);
    });
  });
  return ids;
}

/** GET /chat/sessions/:id 的 messages；失败方应回退本地列表。 */
export function sessionMessagesOf(payload) {
  if (Array.isArray(payload)) {
    return payload.filter((message) => message && typeof message === 'object');
  }
  if (!payload || typeof payload !== 'object') return [];
  const list = payload.messages;
  return Array.isArray(list) ? list.filter((message) => message && typeof message === 'object') : [];
}

/**
 * 将本地已选轮次（index 从 1 起）按序号对齐到服务端轮次：freshTurns[index - 1]。
 * 服务端轮数不足时 missing=true；对齐轮无 id 时 messageIds 为空。
 */
export function alignTurnsToServer(freshTurns, selectedIndexes) {
  const seen = new Set();
  const selected = [];
  (Array.isArray(selectedIndexes) ? selectedIndexes : []).forEach((value) => {
    const index = Number(value);
    if (!Number.isInteger(index) || index < 1 || seen.has(index)) return;
    seen.add(index);
    selected.push(index);
  });
  const turns = Array.isArray(freshTurns) ? freshTurns : [];
  const aligned = [];
  let missing = false;
  selected.forEach((index) => {
    const turn = turns[index - 1];
    if (!turn) {
      missing = true;
      return;
    }
    aligned.push(turn);
  });
  const messageIds = [];
  aligned.forEach((turn) => {
    (turn?.messageIds || []).forEach((id) => {
      if (id && !messageIds.includes(id)) messageIds.push(id);
    });
  });
  return { aligned, missing, messageIds };
}

export function buildShareUrl(token, origin = '') {
  const value = String(token || '').trim();
  if (!value) return '';
  const base = String(origin || '').replace(/\/$/, '');
  return `${base}/share/${encodeURIComponent(value)}`;
}

export function shareUrlFromCreateResult(result, origin = '') {
  const path = String(result?.url_path || '').trim();
  if (/^https?:\/\//i.test(path)) return path;
  if (path) {
    const base = String(origin || '').replace(/\/$/, '');
    return `${base}${path.startsWith('/') ? path : `/${path}`}`;
  }
  return buildShareUrl(result?.token, origin);
}

export function normalizeShareList(data) {
  const rows = Array.isArray(data)
    ? data
    : (Array.isArray(data?.items) ? data.items : (Array.isArray(data?.shares) ? data.shares : []));
  return rows.filter((row) => row && typeof row === 'object').map((row) => ({
    token: String(row.token || ''),
    title: String(row.title || ''),
    status: String(row.status || ''),
    created_at: row.created_at || row.createdAt || null,
    message_count: Number(row.message_count ?? row.messageCount ?? 0) || 0,
  }));
}

export function isShareActive(status) {
  const value = String(status || '').toLowerCase();
  return value === 'active' || value === 'open';
}

export async function copyTextToClipboard(text, options = {}) {
  const value = String(text ?? '');
  const clipboard = options.clipboard
    || (typeof navigator !== 'undefined' ? navigator.clipboard : null);
  if (clipboard?.writeText) {
    try {
      await clipboard.writeText(value);
      return true;
    } catch {
      // fallback below
    }
  }
  const doc = options.document || (typeof document !== 'undefined' ? document : null);
  if (!doc?.body) return false;
  const area = doc.createElement('textarea');
  area.value = value;
  area.setAttribute('readonly', '');
  area.style.position = 'fixed';
  area.style.left = '-9999px';
  doc.body.appendChild(area);
  area.select();
  try {
    const ok = typeof doc.execCommand === 'function' ? doc.execCommand('copy') : false;
    return !!ok;
  } catch {
    return false;
  } finally {
    area.remove();
  }
}
