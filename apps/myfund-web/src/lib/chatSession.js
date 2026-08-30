/** 澄清卡回传优先用卡片绑定的 session，避免全局 state 与 URL 不同步时开新会话。 */
export function resolveSendSessionId(stateSessionId, forceSessionId) {
  for (const raw of [forceSessionId, stateSessionId]) {
    if (raw == null || raw === '') continue;
    const n = Number(raw);
    if (Number.isFinite(n) && n > 0) return n;
  }
  return undefined;
}

/** URL / API / state 中的 session id 统一成 number；无效值归 null。 */
export function normalizeSessionId(raw) {
  if (raw == null || raw === '') return null;
  const n = Number(raw);
  if (!Number.isFinite(n) || n <= 0) return null;
  return n;
}

/**
 * URL 上的 session 是否构成一次「外部会话切换」。
 * 仅当规范化后的 URL session 与当前 session 不同才切换，
 * 避免 handleSend 写入 sessionId 后、URL 尚未回写时被当成切走。
 */
export function shouldApplyUrlSession(urlSessionId, currentSessionId) {
  return normalizeSessionId(urlSessionId) !== normalizeSessionId(currentSessionId);
}
