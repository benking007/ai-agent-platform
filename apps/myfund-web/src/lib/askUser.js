/** 从单条助理消息提取 ask_user / clarification（每条消息各自独立）。 */

function fromField(src) {
  if (!src || !src.question) return null;
  return {
    question: src.question,
    choices: Array.isArray(src.choices) ? src.choices : [],
    allow_custom: src.allow_custom !== false,
    answered: !!src.answered,
  };
}

export function extractAskUserFromEvents(message) {
  const events = Array.isArray(message?.events) ? message.events : [];
  for (let i = events.length - 1; i >= 0; i -= 1) {
    const ev = events[i];
    if (!ev) continue;
    if (ev.kind !== 'clarification' && ev.kind !== 'ask_user' && !ev.question) continue;
    const question = ev.question || ev.text;
    if (!question) continue;
    return {
      question,
      choices: Array.isArray(ev.choices) ? ev.choices : [],
      allow_custom: ev.allow_custom !== false,
      answered: !!ev.answered,
    };
  }
  return null;
}

export function extractAskUser(message) {
  const local = extractAskUserFromEvents(message);
  const field = fromField(message?.ask_user || message?.clarification);
  if (local && field && field.question !== local.question) {
    return local;
  }
  if (local) return local;
  return field;
}

/**
 * answered 只认「本条消息 events」或「后面已有 user 回复」。
 * 会话级 status.ask_user.answered 不得跨消息泄漏。
 */
export function isAskUserAnswered(message, following = []) {
  if ((following || []).some((x) => x && x.role === 'user')) return true;
  const local = extractAskUserFromEvents(message);
  if (local) return !!local.answered;
  return false;
}

/** 把 status 会话级 ask_user 贴到某条消息时，禁止用不同问题/已答标记覆盖本条。 */
export function mergeAskUser(statusAsk, message) {
  const incoming = fromField(statusAsk);
  if (!incoming) return message?.ask_user || message?.clarification;
  const local = extractAskUserFromEvents(message) || fromField(message?.ask_user || message?.clarification);
  if (local && local.question && local.question !== incoming.question) {
    return local;
  }
  return {
    ...incoming,
    answered: local ? !!local.answered : false,
  };
}
