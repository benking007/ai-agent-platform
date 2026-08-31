/** 澄清卡回传优先用卡片绑定的 session，避免全局 state 与 URL 不同步时开新会话。 */
const UUID_RE = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

export function resolveSendSessionId(stateSessionId, forceSessionId) {
  for (const raw of [forceSessionId, stateSessionId]) {
    const sid = normalizeSessionId(raw);
    if (sid != null) return sid;
  }
  return undefined;
}

/**
 * URL / API / state 中的 session id：uuid 原样返回，旧数字 id 仍规范化为 number。
 * 无效值归 null。
 */
export function normalizeSessionId(raw) {
  if (raw == null || raw === '') return null;
  const s = String(raw).trim();
  if (UUID_RE.test(s)) return s.toLowerCase();
  const n = Number(s);
  if (Number.isFinite(n) && n > 0 && Number.isInteger(n) && String(n) === s) return n;
  if (Number.isFinite(n) && n > 0 && Number.isInteger(raw)) return n;
  return null;
}

/**
 * URL 上的 session 是否构成一次「外部会话切换」。
 * 仅当规范化后的 URL session 与当前 session 不同才切换，
 * 避免 handleSend 写入 sessionId 后、URL 尚未回写时被当成切走。
 */
export function shouldApplyUrlSession(urlSessionId, currentSessionId) {
  return normalizeSessionId(urlSessionId) !== normalizeSessionId(currentSessionId);
}
